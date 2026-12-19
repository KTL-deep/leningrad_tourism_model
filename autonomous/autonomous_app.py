"""City-only front door for the deterministic, OSM-only V3 runner."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from math import asinh, isfinite, log2, radians, tan
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from threading import Lock, Thread
from time import monotonic
import unicodedata
from uuid import uuid4

import pydeck as pdk
from shapely.errors import ShapelyError
from shapely.geometry import shape
import streamlit as st

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
INSTALLED = (WORKSPACE / "scripts/collect_territory.py").is_file()
PANEL_ROOT = WORKSPACE if INSTALLED else ROOT
if str(PANEL_ROOT) not in sys.path:
    sys.path.insert(0, str(PANEL_ROOT))
from src.presentation.city_assessment_panel import has_city_assessment, render_city_assessment
MAX_REPORT_BYTES = 48 * 2**20
MAX_STREETS_BYTES = 72 * 2**20
MAX_ERROR_BYTES = 16 * 1024
HEX32 = re.compile(r"[0-9a-f]{32}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
ROLES = {
    "arrival": ("Узлы прибытия", [154, 91, 24], 17),
    "attraction": ("Достопримечательности", [43, 107, 177], 13),
    "food": ("Питание", [157, 85, 107], 10),
    "service": ("Туалеты и питьевая вода в OSM", [43, 126, 128], 10),
    "structural_bottleneck": ("Структурные узкие места", [184, 104, 40], 10),
    "corridor": ("Исходный маршрут", [27, 128, 99], 10),
    "alternative": ("Маршрут сценария", [125, 68, 173], 10),
}
MAJOR = {"motorway", "trunk", "primary", "secondary", "tertiary"}
LOCAL = {"residential", "living_street", "unclassified", "pedestrian"}
STAGES = {
    "download_pbf": "Получаем региональный снимок OSM.",
    "verify_pbf": "Проверяем дату и целостность снимка OSM.",
    "resolve_city": "Определяем границу города в снимке.",
    "extract_or_verify_cached_layers": "Извлекаем или проверяем улицы и объекты города.",
    "analyze_pedestrian_network": "Считаем пешеходную сеть и варианты маршрутов.",
    "report_completed": "Проверяем и сохраняем результат.",
}


class AppInputError(ValueError):
    """Short, displayable failure without a host path or raw command."""


def key_city(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().replace("ё", "е").split())


def city_query(value):
    value = " ".join(unicodedata.normalize("NFC", value).split())
    if not (1 <= len(value) <= 120 and value[0].isalpha()
            and all(c.isalpha() or c.isdigit() or c in " -'’" for c in value)):
        raise AppInputError("Введите только название города, без региона и запятых.")
    return value


def require(condition, message):
    if not condition:
        raise AppInputError(message)


def good_id(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def read_limited(path, limit):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= limit,
            "Сохранённый файл отсутствует или имеет неверный размер.")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, "Сохранённый файл превышает лимит.")
    return raw


def _reject_json_constant(value):
    raise ValueError(f"Nonfinite JSON: {value}")


def verify_report(path, expected_city=None, expected_hash=None, *, allow_archived=False):
    """Read only a complete local direct-PBF result; not a static preview or V2 report."""
    raw = read_limited(path, MAX_REPORT_BYTES)
    digest = sha256(raw).hexdigest()
    require(expected_hash is None or digest == expected_hash,
            "Сохранённый расчёт изменился после проверки.")
    try:
        report = json.loads(raw, parse_constant=_reject_json_constant)
        ident = report["cache_identity"]
        stamp = report["as_of"]
        date = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        city = city_query(report["city"])
        layer = report["city_development"]["map"]
        pbf = report["sources"]["pbf"]
        boundary = report["boundary"]
        archive = report.get("archive_replay") or {}
        freshness = report["freshness"]
        archive_ok = allow_archived and expected_hash is not None and report["input_kind"] == "archived_osm_pbf" and (
            freshness["status"] == "archive_replay" and freshness["live_freshness_checked"] is False
            and archive["network_io"] is False and archive["cache_identity"] == ident
            and archive["expected_pbf_sha256"] == pbf["sha256"]
            and archive["implementation_sha256"] == report["methodology"]["code_sha256"]
            and archive["reference_as_of_utc"] == freshness["reference_as_of_utc"]
        )
        live_ok = report["input_kind"] == "direct_osm_pbf" and freshness["status"] == "fresh" and not archive
        boundary_shape = shape(boundary["geometry"])
        west, south, east, north = boundary_shape.bounds
        require(report["schema_version"] == 3 and report["stage"] == "spatial_city_assessment"
                and (live_ok or archive_ok) and report["status"] in {"partial", "succeeded"}
                and has_city_assessment(report["city_development"])
                and {"diagnostics", "scenarios", "limitations"}.issubset(report["city_development"])
                and all(isinstance(report["city_development"][k], list) for k in ("diagnostics", "scenarios", "limitations"))
                and layer["type"] == "FeatureCollection" and isinstance(layer["features"], list)
                and all(isinstance(item, dict) for item in layer["features"])
                and all(isinstance(item, dict) and isinstance(item.get("title"), str)
                        and isinstance(item.get("status"), str) and isinstance(item.get("map"), dict)
                        for item in report["city_development"]["scenarios"])
                and isinstance(boundary["properties"]["name"], str)
                and key_city(boundary["properties"]["name"]) == key_city(city)
                and boundary_shape.geom_type in ("Polygon", "MultiPolygon") and boundary_shape.is_valid
                and -180 <= west < east <= 180 and -85 < south < north < 85
                and good_id(ident, HEX64) and report["source_run_id"] == ident[:32]
                and good_id(report["area_id"], HEX64) and report["methodology"]["ai_runtime"] is False
                and date.tzinfo is not None
                and pbf["osm_timestamp"] == report["freshness"]["osm_timestamp"] == stamp
                and good_id(pbf["sha256"], HEX64) and type(pbf["size"]) is int and pbf["size"] > 0
                and all(good_id(report["sources"][name]["sha256"], HEX64) for name in ("boundary", "network", "poi")),
                "Результат не прошёл проверку происхождения или формата.")
    except AppInputError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError, ShapelyError) as err:
        raise AppInputError("Сохранённый расчёт повреждён или имеет неподдерживаемый формат.") from err
    require(expected_city is None or key_city(city) == key_city(expected_city),
            "Сохранённый результат относится к другому городу.")
    return report, digest


@dataclass(frozen=True)
class Config:
    repo: Path
    cache: Path
    output: Path
    pbf: Path | None
    timeout: int
    saved: Path | None
    saved_hash: str | None

    @classmethod
    def from_env(cls):
        def path(name, default):
            return Path(os.environ.get("TOURISM_AUTONOMOUS_" + name) or default).expanduser().resolve()

        pbf = path("PBF", ROOT) if os.environ.get("TOURISM_AUTONOMOUS_PBF") else None
        saved = path("REPORT", ROOT) if os.environ.get("TOURISM_AUTONOMOUS_REPORT") else None
        saved_hash = os.environ.get("TOURISM_AUTONOMOUS_REPORT_SHA256")
        raw_timeout = os.environ.get("TOURISM_AUTONOMOUS_TIMEOUT_SECONDS", "2400")
        require(raw_timeout.isdecimal() and len(raw_timeout) < 6 and 10 <= int(raw_timeout) <= 2700,
                "Некорректный лимит времени локального расчёта.")
        return cls(path("REPO", WORKSPACE if INSTALLED else WORKSPACE / "vyborg-public-base"),
                   path("CACHE", ROOT / "cache"),
                   path("OUTPUT", ROOT / "generated/live-runs"), pbf, int(raw_timeout), saved, saved_hash)


def cli_command(config, city, report):
    args = [sys.executable, "-B", str(ROOT / "live_pbf_city.py"), city,
            "--repo", str(config.repo), "--cache", str(config.cache), "--out", str(report), "--progress"]
    if config.pbf is not None:
        args += ["--pbf", str(config.pbf)]
    return args


def _friendly_failure(stderr):
    final = {}
    for line in stderr.decode("utf-8", errors="replace").splitlines()[::-1]:
        try:
            candidate = json.loads(line)
            if isinstance(candidate, dict) and candidate.get("status") == "failed":
                final = candidate
                break
        except ValueError:
            pass
    if final.get("error_kind") == "PlaceResolutionError":
        return "Не удалось однозначно определить границу города в региональном снимке OSM. Уточните точное название."
    message = str(final.get("error", "")).lower()
    if "старше" in message or "датирован будущим" in message or "в pbf нет даты" in message:
        return "Дата OSM-снимка не прошла проверку. Нужен свежий региональный снимок."
    if "уже рассчитываются" in message or "direct-download.lock" in message:
        return "Этот город или снимок уже обрабатывается другим локальным запуском."
    if "пустая сеть" in message or "pedestrian graph is empty" in message:
        return "В проверенной границе нет достаточной сети для расчёта."
    return "Расчёт не завершился. Проверьте доступность и свежесть регионального снимка OSM."


def _stop(process):
    try:
        if os.name == "posix":
            # First give the runner a chance to release its cache lock.
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
    process.wait()


class Jobs:
    """One running job per Streamlit process, shared by reruns and browser sessions."""

    def __init__(self):
        self.lock = Lock()
        self.current = None
        self.jobs = {}

    def snapshot(self, ident):
        with self.lock:
            record = self.jobs.get(ident)
            return dict(record) if record is not None else None

    def start(self, config, city):
        city = city_query(city)
        with self.lock:
            active = self.jobs.get(self.current)
            if active and active["status"] == "running":
                if key_city(active["city"]) == key_city(city):
                    return self.current
                raise AppInputError("Уже идёт расчёт другого города. Дождитесь его окончания.")
            require((config.repo / "src/presentation/results.py").is_file()
                    and (config.repo / "src/analysis/walking_network.py").is_file(),
                    "Не найден совместимый локальный проект. Проверьте настройку пути.")
            require(config.pbf is None or config.pbf.is_file(), "Локальный снимок OSM ещё не готов.")
            ident = uuid4().hex
            self.jobs[ident] = {"city": city, "status": "running", "started": monotonic()}
            self.current = ident
            for prev in list(self.jobs)[:-32]:
                del self.jobs[prev]
        runner = Thread(target=self._run, args=(ident, config, city), daemon=True, name="city-" + ident[:8])
        try:
            runner.start()
        except RuntimeError as err:
            self._finish(ident, status="failed", error="Не удалось запустить локальный расчёт.")
            raise AppInputError("Не удалось запустить локальный расчёт.") from err
        return ident

    def _finish(self, ident, **fields):
        with self.lock:
            self.jobs[ident].update(fields)

    def _run(self, ident, config, city):
        tail = bytearray()

        def drain(pipe):
            with pipe:
                while chunk := pipe.readline(4096):
                    stage = chunk.strip().decode("utf-8", errors="replace")
                    if stage in STAGES:
                        self._finish(ident, step=stage)
                    tail.extend(chunk)
                    if len(tail) > MAX_ERROR_BYTES:
                        del tail[:-MAX_ERROR_BYTES]

        process = None
        try:
            config.output.mkdir(parents=True, exist_ok=True)
            result = Path(tempfile.mkdtemp(prefix="city-", dir=config.output)) / "report.json"
            process = subprocess.Popen(
                cli_command(config, city, result), cwd=ROOT, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=os.name == "posix",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            logs = Thread(target=drain, args=(process.stderr,), daemon=True, name="city-error-log")
            logs.start()
            try:
                status = process.wait(timeout=config.timeout)
            except subprocess.TimeoutExpired as err:
                _stop(process)
                raise AppInputError("Расчёт остановлен по лимиту времени. Повторите после проверки регионального снимка.") from err
            logs.join(timeout=2)
            require(status == 0, _friendly_failure(bytes(tail)))
            report, digest = verify_report(result, city)
            seal = {"city": city, "source_run_id": report["source_run_id"], "sha256": digest}
            with result.with_suffix(".verified.json").open("x", encoding="utf-8") as file:
                file.write(json.dumps(seal, ensure_ascii=False))
            self._finish(ident, status="finished", path=result, hash=digest)
        except (AppInputError, OSError, RuntimeError) as err:
            if process is not None and process.poll() is None:
                _stop(process)
            self._finish(ident, status="failed", error=str(err) if isinstance(err, AppInputError)
                         else "Не удалось запустить или сохранить локальный расчёт.")
        finally:
            # Even an unexpected worker exception must not leave the UI stuck.
            with self.lock:
                if self.jobs[ident]["status"] == "running":
                    self.jobs[ident].update(status="failed", error="Локальный расчёт прерван.")


@st.cache_resource
def managed_jobs():
    return Jobs()


def _feature_list(collection):
    return collection.get("features", []) if isinstance(collection, dict) and collection.get("type") == "FeatureCollection" else []


@lru_cache(maxsize=4)
def _street_context(path, expected_hash, size, mtime):
    """Return vector context only from the same hashed layer; roads are not routes."""
    try:
        raw = read_limited(path, MAX_STREETS_BYTES)
        if sha256(raw).hexdigest() != expected_hash:
            return {}
        roads = {"major": [], "local": []}
        longest = {}
        for line in raw.splitlines():
            item = json.loads(line)
            props = item.get("properties") or {}
            tags = props.get("tags", {})
            highway = tags.get("highway", "")
            root = highway.split("_")[0] if highway.endswith("_link") else highway
            rank = "major" if root in MAJOR else ("local" if root in LOCAL else "")
            if not rank or len(roads[rank]) >= 3500:
                continue
            geom = item.get("geometry") or {}
            if geom.get("type") in ("LineString", "MultiLineString"):
                roads[rank].append(geom)
                title = tags.get("name:ru") or tags.get("name")
                length = props.get("length_m")
                if rank == "major" and isinstance(title, str) and type(length) in (float, int):
                    if title not in longest or length > longest[title][0]:
                        longest[title] = length, geom
        labels = []
        for title, (_, geom) in sorted(longest.items(), key=lambda row: (-row[1][0], row[0])):
            point = shape(geom).interpolate(0.5, normalized=True)
            if point.is_empty or any(((point.x - q["position"][0]) / .05) ** 2
                                     + ((point.y - q["position"][1]) / .013) ** 2 < 1 for q in labels):
                continue
            labels.append({"name": title, "position": [point.x, point.y]})
            if len(labels) >= 14:
                break
        if labels:
            roads["labels"] = labels
        return roads if any(roads.values()) else {}
    except (AppInputError, OSError, ValueError, TypeError, AttributeError, ShapelyError):
        return {}


def streets_for(config, report):
    path = config.cache / "layers" / report["cache_identity"] / "network.features"
    try:
        meta = path.stat()
        return _street_context(path, report["sources"]["network"]["sha256"], meta.st_size, meta.st_mtime_ns)
    except OSError:
        return {}


def _geo_layer(ident, features, color, *, fill=None, width=1.3, marker_m=8, pickable=False):
    return pdk.Layer(
        "GeoJsonLayer", id=ident, data={"type": "FeatureCollection", "features": features},
        stroked=True, filled=fill is not None, get_fill_color=fill if fill is not None else [0, 0, 0, 0],
        get_line_color=color, get_line_width=width, line_width_units=pdk.types.String("pixels"),
        line_width_min_pixels=width, line_width_max_pixels=max(width, 7),
        point_radius_units=pdk.types.String("meters"), get_point_radius=marker_m,
        point_radius_min_pixels=2.3, point_radius_max_pixels=11,
        pickable=pickable, auto_highlight=pickable,
    )


def _bounds(features):
    bounds = []
    for item in features:
        try:
            box = shape(item["geometry"]).bounds
            if len(box) == 4 and all(isfinite(x) for x in box):
                bounds.append(box)
        except (KeyError, TypeError, ValueError):
            continue
    if not bounds:
        return None
    return (min(b[0] for b in bounds), min(b[1] for b in bounds),
            max(b[2] for b in bounds), max(b[3] for b in bounds))


def _position(bounds, highlight):
    west, south, east, north = bounds
    merc = lambda value: asinh(tan(radians(max(-85, min(85, value))))) / (2 * 3.141592653589793)
    extent = max((east - west) / 360 * 512 / 285, (merc(north) - merc(south)) * 512 / 415, 2 ** -15)
    return pdk.ViewState(longitude=(west + east) / 2, latitude=(south + north) / 2,
                         zoom=max(4, min(16 if highlight else 14.5, -log2(extent))),
                         min_zoom=4, max_zoom=19, pitch=0, bearing=0)


def build_map(report, scenario, roads, mode="compare", focus=False, revision=0):
    city = report["city_development"]
    area = [report["boundary"]]
    groups = {role: [] for role in ROLES}
    routes = _feature_list(scenario.get("map")) if scenario is not None else []
    for item in _feature_list(city["map"]):
        role = (item.get("properties") or {}).get("role")
        if role in groups and role not in ("corridor", "alternative"):
            groups[role].append(item)
    for item in routes:
        role = (item.get("properties") or {}).get("role")
        if role in ("corridor", "alternative"):
            groups[role].append(item)
    layers = [_geo_layer("boundary", area, [77, 91, 105], width=1.5, fill=[240, 240, 232, 150])]
    legend = []
    for code, width in (("local", 0.8), ("major", 1.7)):
        if roads.get(code):
            local_features = [{"type": "Feature", "geometry": g, "properties": {}} for g in roads[code]]
            layers.append(_geo_layer("street-" + code, local_features, [162, 150, 128], width=width))
    if roads.get("labels"):
        layers.append(pdk.Layer("TextLayer", id="street-names", data=roads["labels"],
                                get_position="position", get_text="name", get_size=10,
                                character_set=pdk.types.String("auto"), get_color=[55, 55, 46],
                                font_family=pdk.types.String("Arial, sans-serif"), background=True,
                                get_background_color=[248, 247, 235, 220], background_padding=[3, 1]))
    if roads:
        legend.append("Серо-бежевый — улицы OSM, не рассчитанные пути")
    for role, (label, color, marker) in ROLES.items():
        if not groups[role] or (role == "alternative" and mode == "before") or (role == "corridor" and mode == "after"):
            continue
        width = 4.2 if role == "alternative" else 3.4 if role == "corridor" else 2 if role == "structural_bottleneck" else 1
        layers.append(_geo_layer(role, groups[role], color, fill=color + [140], marker_m=marker, width=width, pickable=True))
        legend.append({
            "corridor": "Зелёный — исходный маршрут", "alternative": "Фиолетовый — маршрут сценария",
            "structural_bottleneck": "Оранжевый — структурное узкое место",
        }.get(role, label))
    highlight = _bounds(routes) if focus else None
    bounds = highlight or _bounds(area)
    deck = pdk.Deck(
        layers=layers,
        # Keep the pydeck no-style sentinel. Streamlit 1.68 interprets null
        # differently and silently substitutes a remote CARTO theme.
        map_provider=None, map_style="__MAP_STYLE__", api_keys={},
        views=[pdk.View(type="MapView", id=f"offline-city-{revision}",
                        controller={"dragPan": True, "dragRotate": False, "doubleClickZoom": True,
                                    "scrollZoom": True, "touchZoom": True, "touchRotate": False})],
        initial_view_state=_position(bounds, bool(highlight)),
        tooltip={"text": "{name}"},
    )
    for attr in ("mapbox_key", "carto_key", "google_maps_key", "maplibre_key"):
        setattr(deck, attr, None)
    return deck, legend


def _render_map(report, scenario, config):
    st.subheader("Карта")
    scope = "city-map-" + report["source_run_id"]
    state = scope + "-view"
    focus, revision = st.session_state.get(state, (False, 0))
    mode = "before"
    if scenario is not None:
        mode = st.radio("Маршруты", ("before", "compare", "after"), index=1,
                        format_func={"before": "До", "compare": "Сравнить", "after": "Сценарий"}.get,
                        horizontal=True, key=scope + "-mode")
    cols = st.columns(2) if scenario is not None else [st]
    if cols[0].button("Весь город", key=scope + "-reset", width="stretch"):
        focus, revision = False, revision + 1
    if scenario is not None and cols[1].button("К маршрутам", key=scope + "-focus", width="stretch"):
        focus, revision = True, revision + 1
    st.session_state[state] = focus, revision
    roads = streets_for(config, report)
    deck, legend = build_map(report, scenario, roads, mode, focus, revision)
    st.pydeck_chart(deck, height=510, width="stretch",
                    alt="Офлайн-карта исходных городских объектов и маршрутов выбранного сценария")
    if legend:
        st.caption(" · ".join(legend))
    if not roads:
        st.caption("Привязанная подложка улиц недоступна. На карте остались проверенные объекты и маршруты.")
    st.caption("Перетаскивание двигает карту, колесо и жест двумя пальцами меняют масштаб. © OpenStreetMap contributors (ODbL).")


def _portfolio_paths(config, report):
    script = ROOT / "city_portfolios.py"
    if not script.is_file():
        return None, "Модуль расчёта мер не установлен."
    slot = config.cache / "layers" / report["cache_identity"]
    if not all((slot / name).is_file() for name in ("manifest.json", "network.features", "poi.features")):
        return None, "Нет привязанного к этому расчёту кэша улиц и объектов. Меры нельзя пересчитать."
    source = report["sources"]["pbf"]
    pbf = config.pbf or (config.cache / "provider" / ("northwestern-fed-district.osm.pbf." + source["sha256"]))
    try:
        require(pbf.is_file() and pbf.stat().st_size == source["size"],
                "Нет локального снимка OSM для этого расчёта. Загрузки и повторного извлечения не будет.")
    except (OSError, AppInputError) as err:
        return None, str(err) if isinstance(err, AppInputError) else "Локальный снимок OSM недоступен."
    return (script, pbf), None


@st.cache_resource
def _portfolio_lock():
    return Lock()


def _calculate_portfolio(config, report, path, digest, inputs):
    script, pbf = inputs
    require(_portfolio_lock().acquire(blocking=False), "Другой расчёт мер уже выполняется.")
    try:
        with tempfile.TemporaryDirectory(prefix="city-portfolio-") as directory:
            output = Path(directory)
            args = [sys.executable, "-B", str(script), str(path), "--repo", str(config.repo),
                    "--cache", str(config.cache), "--pbf", str(pbf), "--output-dir", str(output)]
            if report["input_kind"] == "archived_osm_pbf":
                provenance = report["archive_replay"]
                args += ["--archive-reference", provenance["reference_as_of_utc"],
                         "--archive-pbf-sha256", provenance["expected_pbf_sha256"]]
            try:
                result = subprocess.run(args,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,timeout=min(config.timeout, 180),
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
            except subprocess.TimeoutExpired as err:
                raise AppInputError("Расчёт мер не завершился за отведённое время.") from err
            require(result.returncode == 0,
                    "Расчёт мер отклонён. Проверьте происхождение снимка, хеш кэша и версию программы.")
            data = json.loads(read_limited(output / (path.stem + ".portfolios.json"), MAX_REPORT_BYTES),
                              parse_constant=_reject_json_constant)
            require(data["schema_version"] == 1 and data["source_report_sha256"] == digest
                    and data["source_run_id"] == report["source_run_id"] and data["area_id"] == report["area_id"]
                    and data["pbf_sha256"] == report["sources"]["pbf"]["sha256"]
                    and data["network_sha256"] == report["sources"]["network"]["sha256"],
                    "Результат мер относится к другому снимку или расчёту.")
            return data
    finally:
        _portfolio_lock().release()


def _render_portfolios(config, report, path, digest):
    st.subheader("Условные меры: до и после")
    st.caption("Проверка вариантов на том же графе OSM. Охват — число отмеченных ориентиров, не люди и не прогноз спроса.")
    result_key = ("portfolio-result", digest)
    selected = st.session_state.get("portfolio_result")
    data = selected[1] if selected and selected[0] == result_key else None
    if data is None:
        inputs, reason = _portfolio_paths(config, report)
        if reason:
            st.info(reason)
            return
        if not st.button("Рассчитать условные меры", key="portfolio-button-" + digest):
            return
        try:
            with st.spinner("Сравниваем пакеты по сохранённой сети, без загрузки снимка."):
                data = _calculate_portfolio(config, report, path, digest, inputs)
            st.session_state["portfolio_result"] = result_key, data
        except (AppInputError, OSError, ValueError, KeyError, TypeError) as err:
            st.warning(str(err) if isinstance(err, AppInputError) else "Не удалось открыть результаты расчёта мер.")
            return
    packages = data.get("packages") or []
    if not packages:
        st.info("На этом снимке варианты по заданным правилам не сформированы. Это не отсутствие потенциала.")
        return
    st.caption(f"Сравниваем одну и ту же группу: {data.get('fixed_landmark_count', 'нет данных')} ориентиров. "
               f"Порог: {data.get('threshold_minutes', 'нет данных')} мин. "
               "Цена, спрос, часы работы и разрешения не проверены.")
    if data.get("food_portfolio_status") == "no_added_known_coverage_at_tested_premises":
        st.info("У проверенных площадок нет прироста известного охвата по этой модели. Другие места не исключены.")
    diagnoses = {row["id"]: row for row in data.get("diagnostics", [])}
    names = {row["id"]: row for row in data.get("candidate_sites", [])}
    labels = {"navigation":"Навигация по существующей сети"}
    for package in packages:
        id_ = package.get("id")
        ids = package.get("site_ids") or []
        title = labels.get(id_,f"Проверка точек питания: {len(ids)}")
        st.markdown("**" + title + "**")
        st.text("Не рекомендация к строительству или открытию; гипотеза о доступности сервиса."
                if ids else "Маршруты и ориентиры модели; нового сервиса не добавлено.")
        if note := package.get("decision_note"):
            if package.get("decision_status") == "verify_approaches_and_site_before_any_service_rollout":
                st.warning(note)
            else:
                st.text(note)
        if ids and (group := package.get("affected_population")):
            arrival = group.get("arrival_status_distribution") or {}
            attachment = group.get("attachment_status_distribution") or {}
            def count(source, key):
                v=source.get(key)
                return str(v) if type(v) is int and v >= 0 else "неизвестно"
            st.caption("Качество исходной оценки затронутой группы: "
                       f"{count(group, 'landmark_records')} ориентиров, "
                       f"{count(group, 'unique_walking_graph_nodes')} узлов сети. "
                       f"От прибытия: в пороге {count(arrival,'within')}, вне порога {count(arrival,'beyond')}, "
                       f"нет пути в модели {count(arrival,'no_path')}, неизвестно {count(arrival,'unknown')}. "
                       f"Условно привязано к ближайшему узлу: {count(attachment if 'conditional_nearby_node' in attachment or not attachment else dict(attachment, conditional_nearby_node=0),'conditional_nearby_node')}.")
        for name in package.get("addresses_diagnosis_ids", []):
            issue=diagnoses.get(name, {})
            if issue.get("baseline_count") is not None:
                st.text(f"Исходная проблема: {issue.get('label', 'нет описания')} — "
                        f"{issue['baseline_count']} из {issue.get('denominator','неизвестно')}.")
        choices=package.get("routing_scenarios") or []
        if choices:
            with st.expander("Маршруты в навигационной мере"):
                for choice in choices:
                    st.text(choice.get("title","Название маршрута неизвестно"))
        for site_id in ids:
            site = names.get(site_id, {})
            st.text(site.get("name") or "Название места неизвестно")
            if re.fullmatch(r"(?:node|way|relation)/[0-9]+", site_id):
                st.markdown(f"[Открыть объект в OpenStreetMap](https://www.openstreetmap.org/{site_id})")
        coverage = package.get("coverage") or {}
        rows = []
        for field,label in (("arrival_within","До ориентира от прибытия"),
                ("food_within","До питания от ориентира"),("both_within","Оба пути в пороге"),
                ("overall_unknown","Неизвестный результат")):
            metric = coverage.get(field) or {}
            values = [(str(metric[key]) if metric.get(key) is not None else "Неизвестно")
                      for key in ("before", "after", "delta")]
            rows.append(dict(zip(("Показатель","До","После","Изменение"), [label,*values])))
        st.table(rows)

    no_measure = [row for row in diagnoses.values() if not row.get("measure_ids") and row.get("verification")]
    if no_measure:
        with st.expander("Что проверить, если мера ещё не сформирована"):
            for issue in no_measure:
                st.text(issue.get("label") or "Нет названия диагностической группы")
                verification = issue["verification"]
                if verification.get("action"):
                    st.text("Проверить: " + verification["action"])
                if verification.get("completion"):
                    st.text("Критерий подтверждения: " + verification["completion"])


def _results(config, report, path, digest):
    city = report["city_development"]
    st.header(report["city"])
    stamp = datetime.fromisoformat(report["as_of"].replace("Z", "+00:00")).astimezone(timezone.utc)
    st.caption(f"Снимок OSM: {stamp:%d.%m.%Y %H:%M} UTC. Частичная оценка по карте и пешеходной сети.")
    if report["input_kind"] == "archived_osm_pbf":
        st.caption("Архивный локальный повтор; текущая свежесть не проверялась.")
    scope = report["boundary"]["properties"].get("geometry_kind")
    if scope == "osm_settlement_outline":
        st.caption("Территория расчёта — контур населённого пункта из OSM, не юридическая граница.")
    scenarios = [item for item in city["scenarios"]
                 if item.get("status") not in {"baseline", "not_formed", "not_calculated", "not_computed"}]
    scenario = None
    if scenarios:
        position = st.selectbox("Вариант", range(len(scenarios)), format_func=lambda i: scenarios[i]["title"],
                                key="city-scenario-" + report["source_run_id"])
        scenario = scenarios[position]
    else:
        st.info("Сценарии не сформированы по доступным данным. Показано исходное состояние.")
    _render_map(report, scenario, config)
    render_city_assessment(st, city, scenario)
    _render_portfolios(config, report, path, digest)
    with st.expander("Источники и пределы проверки"):
        for note in city["limitations"]:
            if isinstance(note, str):
                st.text(note)
        st.text(f"Запуск: {report['source_run_id']}")
        st.text(f"SHA-256 сохранённого расчёта: {digest}")
    artifact = read_limited(path, MAX_REPORT_BYTES)
    require(sha256(artifact).hexdigest() == digest, "Сохранённый расчёт изменился после проверки.")
    st.download_button("Скачать расчёт JSON", data=artifact,
                       file_name="city-assessment.json", mime="application/json", on_click="ignore")


def main():
    st.set_page_config(page_title="Сценарии развития города", layout="wide")
    st.title("Сценарии развития города")
    try:
        config = Config.from_env()
    except (OSError, AppInputError) as err:
        st.error(str(err) if isinstance(err, AppInputError) else "Не удалось прочитать локальные настройки.")
        return
    jobs = managed_jobs()
    ident = st.session_state.get("autonomous_job")
    job = jobs.snapshot(ident)
    active = job is not None and job["status"] == "running"
    with st.form("city-launch"):
        city = st.text_input("Город", placeholder="Название города", max_chars=120)
        calculate = st.form_submit_button("Рассчитать", type="primary", disabled=active)
    if calculate:
        try:
            ident = jobs.start(config, city)
            st.session_state["autonomous_job"] = ident
            st.rerun()
        except (OSError, AppInputError) as err:
            st.error(str(err) if isinstance(err, AppInputError) else "Не удалось запустить локальный расчёт.")
    if active:
        @st.fragment(run_every=1, key="local-city-progress")
        def progress():
            latest = jobs.snapshot(ident)
            if latest is None or latest["status"] != "running":
                st.rerun()
            seconds = int(monotonic() - latest["started"])
            message = STAGES.get(latest.get("step"), "Готовим локальный расчёт.")
            st.info(f"{latest['city']}: {message} Прошло {seconds} с.")
        progress()
        return
    if job is not None and job["status"] == "failed":
        st.warning(job["error"])
        return
    if job is not None and job["status"] == "finished":
        path, digest, expected = job["path"], job["hash"], job["city"]
    elif config.saved is not None:
        path, digest, expected = config.saved, config.saved_hash, None
        if not good_id(digest, HEX64):
            st.warning("Предзагруженный расчёт требует подтверждённого SHA-256.")
            return
    else:
        return
    try:
        report, digest = verify_report(path, expected, digest, allow_archived=job is None)
        _results(config, report, path, digest)
    except (AppInputError, OSError) as err:
        st.error(str(err) if isinstance(err, AppInputError) else "Не удалось открыть сохранённый результат.")


if __name__ == "__main__":
    main()

