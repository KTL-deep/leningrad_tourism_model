"""Autonomous front-door tests; fixture worker and local files only."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

import pytest
from streamlit.testing.v1 import AppTest

if (Path(__file__).resolve().parents[1] / "autonomous/autonomous_app.py").is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "autonomous"))
import autonomous_app as app


def artifact():
    line = {"type": "LineString", "coordinates": [[30.001, 60.001], [30.009, 60.005]]}
    other = {"type": "LineString", "coordinates": [[30.001, 60.001], [30.010, 60.008], [30.009, 60.005]]}
    polygon = {"type": "Polygon", "coordinates": [[[30, 60], [30.02, 60], [30.02, 60.02], [30, 60.02], [30, 60]]]}
    f = lambda role, geometry, name: {"type": "Feature", "geometry": geometry, "properties": {"role": role, "name": name}}
    fc = lambda *features: {"type": "FeatureCollection", "features": list(features)}
    date = "2026-12-19T13:00:00Z"
    return {
        "schema_version": 3, "stage": "spatial_city_assessment", "status": "partial",
        "city": "Тестоград", "area_id": "a" * 64, "cache_identity": "b" * 64, "source_run_id": "b" * 32,
        "as_of": date, "freshness": {"status": "fresh", "osm_timestamp": date},
        "sources": {**{k: {"sha256": "c" * 64} for k in ("network", "boundary", "poi")},
                    "pbf": {"sha256": "d" * 64, "size": 1, "osm_timestamp": date}},
        "input_kind": "direct_osm_pbf", "methodology": {"ai_runtime": False},
        "boundary": f("boundary", polygon, "Тестоград"),
        "city_development": {
            "status": "proposals_available", "limitations": ["Нет наблюдений пробок."],
            "diagnostics": [{"title": "Сеть", "metrics": [{"label": "Рейсы", "status": "unknown", "value": None}]}],
            "map": fc(f("arrival", {"type": "Point", "coordinates": [30.001, 60.001]}, "Станция")),
            "hotspots": [{"label": "Проверка ребра", "category": "structural_bottleneck", "observed": False}],
            "scenarios": [
                {"id": "S0", "title": "Исходная сеть", "status": "baseline", "map": fc()},
                {"id": "S1", "title": "Навигация", "status": "proposal",
                 "actions": {"add": ["Новый маршрут"], "retain": [], "exclude": []},
                 "metrics": [{"id": "len", "label": "Длина", "before": 120, "after": 140,
                              "delta": 20, "unit": "м", "status": "network_calculated"}],
                 "map": fc(f("corridor", line, "Исходный маршрут"), f("alternative", other, "Обход"))},
            ],
        },
    }


def ready(path, report=None):
    raw = json.dumps(report or artifact(), ensure_ascii=False).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def prep_repo(path):
    for name in ("src/presentation/results.py", "src/analysis/walking_network.py"):
        file = path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("# Fixture\n")
    return path


def test_wrong_city_or_digest_or_report_format_is_not_a_valid_result(tmp_path):
    path = tmp_path / "report.json"
    digest = ready(path)
    assert app.verify_report(path, "ТЕСТОГРАД", digest)[0]["city"] == "Тестоград"
    with pytest.raises(app.AppInputError, match="другому городу"):
        app.verify_report(path, "Петропавловск", digest)
    with pytest.raises(app.AppInputError, match="изменился"):
        app.verify_report(path, expected_hash="e" * 64)
    legacy = artifact() | {"schema_version": 2}
    digest = ready(path, legacy)
    with pytest.raises(app.AppInputError, match="проверку"):
        app.verify_report(path, expected_hash=digest)
    with pytest.raises(app.AppInputError):
        app.city_query("--region")


def test_worker_one_job_per_process_atomic_verified_result_and_cmd_options(tmp_path, monkeypatch):
    cfg = app.Config(prep_repo(tmp_path / "repo"), tmp_path / "cache", tmp_path / "reports",
                     tmp_path / "clip.osm.pbf", 10, None, None)
    cfg.pbf.write_bytes(b"fixture")
    out = tmp_path / "never-created.json"
    cmd = app.cli_command(cfg, "Тестоград", out)
    assert cmd[-2:] == ["--pbf", str(cfg.pbf)] and "--out" in cmd and cmd[3] == "Тестоград"
    fixtures = json.dumps(artifact(), ensure_ascii=True)
    monkeypatch.setattr(app, "cli_command", lambda cfg, city, path: [
        sys.executable, "-B", "-c",
        "from pathlib import Path; import sys,time; time.sleep(0.5); Path(sys.argv[1]).write_text(sys.argv[2])",
        str(path), fixtures,
    ])
    jobs = app.Jobs()
    ident = jobs.start(cfg, "Тестоград")
    assert jobs.start(cfg, "тестоград") == ident
    with pytest.raises(app.AppInputError, match="другого города"):
        jobs.start(cfg, "Иноград")
    for _ in range(80):
        result = jobs.snapshot(ident)
        if result["status"] != "running":
            break
        time.sleep(0.05)
    assert result["status"] == "finished", result
    assert result["hash"] == app.verify_report(result["path"], "Тестоград")[1]
    sealed = json.loads(result["path"].with_suffix(".verified.json").read_bytes())
    assert sealed["sha256"] == result["hash"]


def test_subprocess_timeout_leaves_no_verified_report(tmp_path, monkeypatch):
    cfg = app.Config(prep_repo(tmp_path / "repo"), tmp_path / "cache", tmp_path / "out", None, 1, None, None)
    monkeypatch.setattr(app, "cli_command", lambda *_: [sys.executable, "-B", "-c", "import time; time.sleep(30)"])
    jobs = app.Jobs()
    ident = jobs.start(cfg, "Тестоград")
    for _ in range(80):
        result = jobs.snapshot(ident)
        if result["status"] != "running":
            break
        time.sleep(0.05)
    assert result["status"] == "failed" and "лимиту времени" in result["error"]
    assert not list(cfg.output.rglob("*.verified.json"))


def test_app_test_input_only_then_real_panel_and_map_using_local_fixture(tmp_path, monkeypatch):
    monkeypatch.delenv("TOURISM_AUTONOMOUS_REPORT", raising=False)
    monkeypatch.delenv("TOURISM_AUTONOMOUS_REPORT_SHA256", raising=False)
    script = str(app.ROOT / "autonomous_app.py")
    initial = AppTest.from_file(script).run(timeout=20)
    assert not initial.exception and [f.label for f in initial.text_input] == ["Город"]
    assert [button.label for button in initial.button] == ["Рассчитать"]
    assert not initial.dataframe and not initial.get("deck_gl_json_chart")
    fixture = tmp_path / "v3.json"
    digest = ready(fixture)
    monkeypatch.setenv("TOURISM_AUTONOMOUS_REPORT", str(fixture))
    monkeypatch.setenv("TOURISM_AUTONOMOUS_REPORT_SHA256", digest)
    ui = AppTest.from_file(script).run(timeout=20)
    assert not ui.exception and ui.header[0].value == "Тестоград"
    assert [item.value for item in ui.subheader] == ["Карта", "До", "Что работает и где проблемы", "Сценарий", "Эффект", "Условные меры: до и после"]
    def map_json():
        return json.loads(ui.get("deck_gl_json_chart")[0].proto.json)

    spec = map_json()
    assert spec["mapStyle"] == "__MAP_STYLE__" and "mapProvider" not in spec
    by_role = {layer["id"]: layer for layer in spec["layers"]}
    assert "corridor" in by_role and "alternative" in by_role
    assert by_role["arrival"]["pointRadiusUnits"] == "meters"
    assert by_role["arrival"]["pointRadiusMinPixels"] < by_role["arrival"]["pointRadiusMaxPixels"]
    ui.radio[0].set_value("after").run(timeout=20)
    assert not ui.exception
    assert "corridor" not in {layer["id"] for layer in map_json()["layers"]}
    next(b for b in ui.button if b.label == "К маршрутам").click().run(timeout=20)
    assert map_json()["initialViewState"]["zoom"] != spec["initialViewState"]["zoom"]
    next(b for b in ui.button if b.label == "Весь город").click().run(timeout=20)
    assert map_json()["initialViewState"] == spec["initialViewState"]
    assert any("Нет данных" in d.value.to_string() for d in ui.dataframe)
    assert any("+20" in d.value.to_string() for d in ui.dataframe)



def test_app_submit_progress_and_completion_without_duplicate_job(tmp_path, monkeypatch):
    fixture = tmp_path / "v3.json"
    digest = ready(fixture)
    monkeypatch.delenv("TOURISM_AUTONOMOUS_REPORT", raising=False)
    monkeypatch.delenv("TOURISM_AUTONOMOUS_REPORT_SHA256", raising=False)
    class Fake:
        record = None
        calls = 0

        def start(self, config, city):
            self.calls += 1
            self.record = {"city": city, "status": "running", "started": time.monotonic(),
                           "step": "resolve_city"}
            return "fixture-run"

        def snapshot(self, ident):
            return self.record if ident == "fixture-run" else None

    manager = Fake()
    monkeypatch.setattr(app, "managed_jobs", lambda: manager)
    ui = AppTest.from_string("import autonomous_app; autonomous_app.main()").run(timeout=20)
    ui.text_input[0].set_value("Тестоград")
    ui.button[0].click().run(timeout=20)
    assert not ui.exception and ui.button[0].disabled and manager.calls == 1
    assert "Определяем границу" in ui.info[0].value
    ui.run(timeout=20)
    assert manager.calls == 1
    manager.record.update(status="finished", path=fixture, hash=digest)
    ui.run(timeout=20)
    assert not ui.exception and ui.header[0].value == "Тестоград" and manager.calls == 1


def test_portable_installed_env_default_and_no_implicit_pbf_or_report(tmp_path, monkeypatch):
    for key in ("REPO", "PBF", "REPORT", "REPORT_SHA256", "TIMEOUT_SECONDS"):
        monkeypatch.delenv("TOURISM_AUTONOMOUS_" + key, raising=False)
    monkeypatch.setattr(app, "WORKSPACE", tmp_path)
    monkeypatch.setattr(app, "INSTALLED", True)
    conf = app.Config.from_env()
    assert conf.repo == tmp_path
    assert conf.pbf is None and conf.saved is None and conf.timeout == 2400

@pytest.mark.skipif(not os.environ.get("TOURISM_TEST_ARCHIVED_REPORT"),reason="No real pinned archive supplied")
def test_real_archive_reuses_exact_layers_for_portfolio(monkeypatch):
    archived=Path(os.environ["TOURISM_TEST_ARCHIVED_REPORT"])
    digest=sha256(archived.read_bytes()).hexdigest()
    with pytest.raises(app.AppInputError):
        app.verify_report(archived,expected_hash=digest)
    report,_=app.verify_report(archived,expected_hash=digest,allow_archived=True)
    assert report["city"]=="Лодейное Поле"
    monkeypatch.setenv("TOURISM_AUTONOMOUS_REPORT",str(archived))
    monkeypatch.setenv("TOURISM_AUTONOMOUS_REPORT_SHA256",digest)
    ui=AppTest.from_file(str(app.ROOT/"autonomous_app.py"), default_timeout=75).run()
    assert not ui.exception and not ui.error
    assert ui.get("deck_gl_json_chart")
    next(b for b in ui.button if b.label=="Рассчитать условные меры").click().run(timeout=75)
    assert not ui.exception and not ui.warning
    assert any("Лодейнопольский историко-краеведческий музей" in x.value for x in ui.text)
    assert any("До внедрения независимо подтвердить" in x.value for x in ui.text)
    assert any("17 ориентиров, 15 узлов сети" in x.value for x in ui.caption)
    assert any("Критерий подтверждения:" in x.value for x in ui.text)
    assert any(x.label=="Что проверить, если мера ещё не сформирована" for x in ui.expander)
    table=next(t.value for t in ui.table if "66" in str(t.value))
    row=table[table["Показатель"]=="Оба пути в пороге"].iloc[0]
    assert (row["До"],row["После"],row["Изменение"])==("49","66","17")
