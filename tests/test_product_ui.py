"""Product navigation, real operation wiring and honest unimplemented sections."""

from copy import deepcopy
from pathlib import Path

import pytest

st = pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

from src.presentation import operations, product_ui


APP = Path(__file__).resolve().parents[1] / "current_app.py"


@pytest.fixture
def product(monkeypatch, tmp_path):
    st.cache_data.clear()
    monkeypatch.setenv("TOURISM_PRODUCT_STORE", str(tmp_path))
    area = {"area_id": "area", "name": "Тестовый город, область",
            "request_geometry": {"type": "Polygon", "coordinates": [
                [[30, 59], [30.01, 59], [30.01, 59.01], [30, 59.01], [30, 59]]]},
            "analysis_geometry": None}
    run = {"run_id": "source-run", "area_id": "area", "status": "partial",
           "started_at": "2026-10-24T12:00:00+00:00", "limitations": []}
    view = {"run": run, "collection": {"study_area": area, "surrounding_m": 5000,
             "statistics_discovery": {"status": "excluded", "reason": "tls_error"}},
            "poi": {"type": "FeatureCollection", "features": [{"type": "Feature", "id": "node/1",
                    "geometry": {"type": "Point", "coordinates": [30.005, 59.005]},
                    "properties": {"tags": {"name": "Музей"}, "categories": ["tourism"]}}]},
            "network": {"type": "FeatureCollection", "features": []}, "enrichment": None,
            "matching": None, "sources": []}
    catalog = {"runs": [{**run, "name": area["name"], "query": "Тестовый город",
                         "stage": "territory_collection"}], "errors": []}
    monkeypatch.setattr(product_ui, "list_runs", lambda _: deepcopy(catalog))
    monkeypatch.setattr(product_ui, "load_run_view", lambda *args: deepcopy(view))
    yield view, catalog
    st.cache_data.clear()


def button(app, label):
    return next(item for item in app.button if item.label == label)


def open_project(app):
    button(app, "Открыть проект").click().run(timeout=20)
    assert not app.exception
    return app


def test_start_is_product_workflow_not_development_report(product):
    app = AppTest.from_file(str(APP)).run(timeout=20)
    assert not app.exception
    assert app.title[0].value == "Территория"
    assert button(app, "Только собрать данные")
    assert button(app, "Открыть проект")
    assert not app.metric


def test_open_and_switch_to_implemented_framework(product):
    app = open_project(AppTest.from_file(str(APP)).run(timeout=20))
    assert app.session_state.product_run_id == "source-run"
    assert app.metric[0].value == "1"
    app.switch_page("app_pages/framework.py").run(timeout=20)
    assert not app.exception
    assert app.title[0].value == "Каркас территории"
    app.text_input(key="product_poi_query").set_value("Не найдено").run(timeout=20)
    assert not app.exception
    assert any("Показано 0" in element.value for element in app.caption)


@pytest.mark.parametrize("page", ["restrictions", "services", "trips", "interventions", "scenarios"])
def test_scenario_pages_require_project_without_fabricating_results(product, page):
    app = AppTest.from_file(str(APP)).run(timeout=20)
    app.switch_page(f"app_pages/{page}.py").run(timeout=20)
    assert not app.exception
    assert "Сначала выберите территорию" in app.info[0].value
    assert not app.metric and not app.dataframe


def test_data_pages_require_project_without_fabricating_results(product):
    app = AppTest.from_file(str(APP)).run(timeout=20)
    app.switch_page("app_pages/framework.py").run(timeout=20)
    assert not app.exception
    assert "Сначала выберите территорию" in app.info[0].value


def test_collection_button_calls_backend_and_activates_verified_run(product, monkeypatch):
    calls = []

    def collect(query, store, **kwargs):
        calls.append((query, store, kwargs))
        return {"ok": True, "result": {"run_manifest_id": "new-run", "status": "partial"}, "error": None}

    monkeypatch.setattr(operations, "collect_territory", collect)
    app = AppTest.from_file(str(APP)).run(timeout=20)
    app.text_input(key="product_query").set_value("Гатчина, Россия")
    app.checkbox(key="product_offline").check()
    button(app, "Только собрать данные").click().run(timeout=20)
    assert not app.exception
    assert len(calls) == 1 and calls[0][0] == "Гатчина, Россия" and calls[0][2] == {"offline": True}
    assert app.session_state.product_run_id == "new-run"
    assert any("собраны" in element.value for element in app.success)


def test_failed_collection_preserves_open_project(product, monkeypatch):
    monkeypatch.setattr(operations, "collect_territory", lambda *args, **kwargs:
                        {"ok": False, "error": "cache_expired", "result": None})
    app = open_project(AppTest.from_file(str(APP)).run(timeout=20))
    app.text_input(key="product_query").set_value("Другая территория")
    button(app, "Только собрать данные").click().run(timeout=20)
    assert not app.exception
    assert app.session_state.product_run_id == "source-run"
    assert any("cache_expired" in element.value for element in app.text)


def test_enrichment_uses_collection_parent_not_child(product, monkeypatch):
    view, _ = product
    view["enrichment"] = {"source_run_id": "collection-parent", "sources": {}}
    calls = []

    def enrich(rid, store, **kwargs):
        calls.append(rid)
        return {"ok": True, "result": {"run_manifest_id": "enriched-run"}, "error": None}

    monkeypatch.setattr(operations, "enrich_territory", enrich)
    app = open_project(AppTest.from_file(str(APP)).run(timeout=20))
    app.switch_page("app_pages/sources.py").run(timeout=20)
    button(app, "Подключить / обновить каталоги").click().run(timeout=20)
    assert not app.exception
    assert calls == ["collection-parent"]
    assert app.session_state.product_run_id == "enriched-run"


def test_changed_store_clears_active_project(product):
    app = open_project(AppTest.from_file(str(APP)).run(timeout=20))
    app.text_input(key="product_store").set_value("different-store").run(timeout=20)
    assert not app.exception
    assert app.session_state.product_run_id is None


def test_walking_page_runs_on_selected_snapshot_and_keeps_project(product, monkeypatch):
    from src.pipeline import walking_accessibility

    report = {"snapshot_id": "walking-result", "quality": {"graph_nodes": 11,
              "graph_directed_edges": 15, "weak_components": 2}, "profile": {"speed_m_s": 1.25},
              "routes": [{"status": "conditional_estimate", "length_m": 112, "time_s": 89.6,
                          "coordinates": [[30, 59], [30.001, 59]],
                          "endpoints": [{"name": "Вокзал"}, {"name": "Музей"}]}],
              "osm_base_timestamp": "2026-12-11T00:00:00+00:00",
              "sources": {}, "graph_sha256": "hash", "attribution": "OSM"}
    calls = []

    def analyze(store, run_id):
        calls.append((store, run_id))
        return report

    monkeypatch.setattr(walking_accessibility, "analyze_walking", analyze)
    monkeypatch.setattr(walking_accessibility, "read_walking_report", lambda *args: report)
    app = open_project(AppTest.from_file(str(APP)).run(timeout=20))
    app.switch_page("app_pages/accessibility.py").run(timeout=20)
    assert not app.exception and not calls and not app.metric
    button(app, "Рассчитать пешие маршруты").click().run(timeout=20)
    assert not app.exception and len(calls) == 1 and calls[0][1] == "source-run"
    assert app.metric[0].value == "11" and app.dataframe
    assert app.session_state.product_run_id == "source-run"



def test_one_button_uses_the_collected_project_for_automatic_scenarios(product, monkeypatch):
    import src.pipeline.city_scenarios as city_scenarios

    calls = []
    def collect(query, store, **kw):
        calls.append(("collect", query, kw["offline"]))
        return {"ok": True, "result": {"run_manifest_id": "auto-run"}}

    def calculate(store, run_id, **kw):
        calls.append(("scenario", run_id, kw["offline"]))
        return {"snapshot_id": "auto-report"}

    def load_report(store, snap, run_id):
        assert (snap, run_id) == ("auto-report", "auto-run")
        raise ValueError("renderer intentionally not exercised by this wiring test")

    monkeypatch.setattr(operations, "collect_territory", collect)
    monkeypatch.setattr(city_scenarios, "analyze_city", calculate)
    monkeypatch.setattr(city_scenarios, "read_city_report", load_report)
    app = AppTest.from_file(str(APP)).run(timeout=20)
    app.text_input(key="product_query").set_value("Гатчина")
    app.checkbox(key="product_offline").check()
    button(app, "Собрать и рассчитать сценарии").click().run(timeout=20)
    assert not app.exception
    assert calls == [("collect", "Гатчина", True), ("scenario", "auto-run", True)]
    assert app.session_state.product_city_scenario[1:] == ("auto-run", "auto-report")
