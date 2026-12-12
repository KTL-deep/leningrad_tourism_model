"""Generate and validate the first full city scenario report from a checked collection."""

from datetime import date, datetime
import hashlib
from pathlib import Path
from importlib.metadata import version
from zoneinfo import ZoneInfo

import networkx
import pyproj
from shapely.geometry import Point, shape

from src.analysis import city_scenario_model as model, walking_network as walking
from src.etl.adapters import scenario_sources
from src.etl.heritage_validation import strict_json
from src.pipeline.walking_accessibility import _canonical, _node_tags, _source_inputs
from src.presentation.results import load_run_view
from src.storage import SnapshotStore


METHOD = "city-scenario-pilot-v1"
_ZONE = ZoneInfo("Europe/Moscow")
_PROFILE = Path(__file__).resolve().parents[2] / "configs" / "scenarios" / "gatchina.json"
_SOURCE_ID = "city_scenario_report"
_OTHER_SERVICES = {
    "food": {"cafe", "restaurant", "fast_food", "food_court"},
    "toilets": {"toilets"},
    "water": {"drinking_water"},
    "accommodation": {"hotel", "hostel", "guest_house", "motel", "apartment"},
}


def _verified(sources, *keys):
    return all(sources.get(key, {}).get("status") == "verified_for_profile" for key in keys)


def _profile(store, view):
    # Match the checked city object rather than a mutable area hash or a substring of its name.
    leaves = [item for item in view["sources"] if item["source_id"] == "osm_nominatim"]
    if len(leaves) != 1 or leaves[0]["byte_length"] > 4 * 1024 * 1024:
        raise ValueError("No unique verified city boundary source")
    doc = strict_json(store.read_content(leaves[0]["snapshot_id"]))
    config = strict_json(_PROFILE.read_bytes())
    city = view["collection"]["study_area"]["name"]
    candidates = [b for b in doc if isinstance(b, dict) and b.get("display_name") == city]
    if (view["collection"]["study_area"].get("jurisdictions") != ["Ленинградская область"] or
            not any(b.get("osm_type") == "relation" and b.get("osm_id") == config["osm_relation"] for b in candidates)):
        raise ValueError("Этот город ещё не настроен для сценарного расчёта. Первый пилот — Гатчина.")
    return config, leaves[0]


def _bound_point(features, item, graph, nodes, *, is_wc=False, mapped=True):
    feature = features.get(item["id"]) if mapped else None
    tags = feature["properties"].get("tags", {}) if feature else {}
    if is_wc:
        # Match an OSM toilet cross-referenced to a numbered official schematic.
        # The schematic is not an authoritative coordinate/entrance survey.
        valid = tags.get("amenity") == "toilets"
    else:
        valid = tags.get("name") == item["osm_name"]
    if feature and feature.get("geometry") and feature["geometry"].get("type") == "Point" and valid:
        point = feature["geometry"]["coordinates"]
        attachment = walking.attach(graph, feature, nodes)
        binding = "official_schematic_to_osm_approximate" if is_wc else "osm_feature"
    else:
        point = None
        attachment = {"status": "unknown", "node_id": None, "offset_m": None, "reason": "no_verified_binding"}
        binding = "unlocated"
    return {**item, "point": point, "attachment": attachment, "binding": binding}


def _closure(view, config, sources):
    rule = config["closed_bridge"]
    match = next((f for f in view["network"]["features"] if f["id"] == f"way/{rule['way']}"
                  and f["properties"]["tags"].get("name") == rule["name"]
                  and f["properties"]["tags"].get("wikidata") == rule["wikidata"]), None)
    if _verified(sources, "park") and match:
        return {"id": "GAT-PARK-BRIDGE", "status": "blocked", "type": "published_operating_restriction",
                "action": "Провести посетителей через Большой Каменный мост",
                "rule": "Официальное сообщение о закрытии перехода; правила музея, п. 5.5 — закрытые зоны.",
                "rules_status": "operator_rules_verified" if _verified(sources, "rules") else "operator_page_only",
                "source": sources["park"], "geometry": match["geometry"], "way": rule["way"],
                "scope": "Один переход; геометрия привязана по ID, имени и Wikidata из OSM."}
    return {"id": "GAT-PARK-BRIDGE", "status": "unknown", "type": "published_operating_restriction",
            "source": sources["park"], "action": "Провести посетителей через Большой Каменный мост",
            "way": None, "geometry": None, "scope": "Нет актуального источника или однозначной связи с дорогой."}


def _published_windows(config, sources, as_of):
    for period in config["published_windows"]:
        if (_verified(sources, "park", "wc_order") and
                date.fromisoformat(period["start"]) <= as_of <= date.fromisoformat(period["end"])):
            return period["toilets"], [period["start"], period["end"]]
    return dict.fromkeys(config["toilets"]), None


def _visiting(config, sources, as_of):
    hours = {}
    for key, anchor in config["anchors"].items():
        if anchor["role"] == "museum":
            spec = config["museums"][key]
            regular_window = [] if as_of.weekday() in spec["regular_closed_weekdays"] else spec["window"]
            hours[key] = (regular_window if _verified(sources, "hours") else None, spec["last_admission"])
        elif anchor["role"].startswith("park_"):
            hours[key] = (config["park_window"] if _verified(sources, "park") else None, None)
    return hours


def _observed_services(graph, coords, view, travel, anchors, cutoff):
    """Report observed candidates, not businesses, capacity or guaranteed open service."""
    city = shape(view["collection"]["study_area"]["request_geometry"])
    inputs = {key: [] for key in _OTHER_SERVICES}
    for feature in view["poi"]["features"]:
        if not feature.get("geometry") or feature["geometry"]["type"] != "Point":
            continue
        tags = feature["properties"].get("tags", {})
        categories = [key for key, values in _OTHER_SERVICES.items()
                      if (tags.get("tourism") if key == "accommodation" else tags.get("amenity")) in values]
        if not categories:
            continue
        if tags.get("access") in {"no", "private"} or tags.get("disused") == "yes" or tags.get("abandoned") == "yes":
            continue
        point = feature["geometry"]["coordinates"]
        item = {"id": feature["id"], "name": tags.get("name") or feature["id"],
                "in_city": city.covers(Point(point)), "point": point,
                "attachment": walking.attach(graph, feature, coords), "hours_status": "not_verified"}
        for role in categories:
            inputs[role].append(item)
    rows = []
    for key in anchors:
        start = travel.points[key]["attachment"]["node_id"]
        distances = travel.table(start)
        for role, choices in inputs.items():
            nearby = [(distances[item["attachment"]["node_id"]], item["id"], item) for item in choices
                      if item["attachment"]["node_id"] != start and item["attachment"]["node_id"] in distances
                      and distances[item["attachment"]["node_id"]] <= cutoff * 60]
            closest = min(nearby, default=None)
            rows.append({"anchor": key, "category": role, "mapped_candidates": len(nearby) if start else None,
                         "status": "osm_candidates_only" if closest else ("no_candidate_in_checked_network" if start else "unknown"),
                         "nearest_seconds": round(closest[0], 3) if closest else None,
                         "nearest": closest[2] if closest else None})
    return rows


def _algorithm_hash():
    modules = (Path(__file__), Path(model.__file__), Path(walking.__file__),
               Path(scenario_sources.__file__), Path(__file__).with_name("walking_accessibility.py"))
    return hashlib.sha256(b"\x00".join(p.read_bytes() for p in modules)).hexdigest()


def analyze_city(store_path, run_id, *, as_of=None, offline=False):
    """A closed pilot cycle: observations → diagnosis → conditional, comparable packages."""
    today = as_of if as_of is not None else datetime.now(_ZONE).date()
    if type(today) is not date or type(offline) is not bool:
        raise ValueError("Invalid scenario date or mode")
    store = SnapshotStore(store_path)
    view = load_run_view(store.root, run_id)
    if view["run"]["status"] not in ("partial", "succeeded"):
        raise ValueError("Scenario analysis requires a completed spatial collection")
    config, boundary = _profile(store, view)
    area_id = view["run"]["area_id"]
    layers, raw = _source_inputs(view)
    timestamp = view["network"]["provenance"].get("osm_base_timestamp") or raw["retrieved_at"]
    observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if observed.tzinfo is None or today < observed.astimezone(_ZONE).date():
        raise ValueError("Reference date precedes the available OSM observations")
    sources = scenario_sources.collect_profile_sources(store, area_id, config, today, offline=offline)
    pbf = store.root / "blobs" / (raw["content_hash"] + ".bin")
    coords, all_ways = walking.way_records(view["network"])
    closure = _closure(view, config, sources)
    ways = {key: value for key, value in all_ways.items() if key != closure["way"]}
    node_tags = _node_tags(pbf, coords) if coords else {}
    graph, quality = walking.build_graph(coords, ways, node_tags)
    features = {f["id"]: f for f in view["poi"]["features"]}
    places = {key: _bound_point(features, item, graph, coords) for key, item in config["anchors"].items()}
    places.update({key: _bound_point(features, item, graph, coords, is_wc=True, mapped=_verified(sources, "wc_map"))
                   for key, item in config["toilets"].items()})
    travel = model.Travel(graph, places)
    base_windows, period = _published_windows(config, sources, today)
    visiting = _visiting(config, sources, today)
    actions = model.candidate_actions(config, places, base_windows, today)
    comparison = model.compare_packages(travel, config, base_windows, actions, visiting)
    cutoff = config["service_sample"]["primary_limit_minutes"]
    observed = _observed_services(graph, coords, view, travel, config["anchors"], cutoff)
    cfg = store.save_snapshot("city_scenario_profile", area_id, "urn:tourism:city-scenario:gatchina:v1",
                              _canonical(config), METHOD, "application/json", "complete")
    identity = {"profile_sha256": cfg.content_hash, "profile_snapshot_id": cfg.snapshot_id,
                "algorithm_sha256": _algorithm_hash(), "method": METHOD, "osm_sources": layers,
                "pbf": {"snapshot_id": raw["snapshot_id"], "sha256": raw["content_hash"]},
                "boundary_snapshot_id": boundary["snapshot_id"], "reference_date": today.isoformat(),
                "libraries": {"networkx": networkx.__version__, "pyproj": pyproj.__version__,
                              "proj": pyproj.proj_version_str, "osmium": version("osmium")}}
    matching = view["matching"]
    if matching:
        matching_summary = {"identifier_links": matching["summary"]["identifier_link_count"],
                            "review_candidates": matching["summary"]["review_candidate_count"],
                            "status": "advisory_registry_matching_not_legal_geometry"}
    else:
        matching_summary = {"status": "no_e04_matching"}
    marker_map = [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": item["point"]},
         "properties": {"id": key, "name": item["name"], "role": item.get("role", "service"),
                        "source_id": item["id"], "precision": item["binding"]}}
        for key, item in places.items() if item["point"] is not None
    ]
    if closure["geometry"] is not None:
        marker_map.append({"type": "Feature", "geometry": closure["geometry"],
                           "properties": {"id": closure["id"], "role": "closed_link",
                                          "name": "Закрытый Большой Каменный мост"}})
    checks = [
        {"trip": step["id"], "name": places[step["at"]]["name"], "point": places[step["at"]]["point"],
         "measure": "Проверить фактический подход и связность на месте вместе с оператором; не добавлять короткий путь без подтверждения.",
         "phase": 0, "effect_status": "not_modelled"}
        for step in comparison["scenarios"][0]["trips"]
        if step["reason"] == "unverified_network_connection" and step["at"] in config["anchors"]
    ]
    report = {
        "schema_version": 1, "stage": "city_scenarios", "status": (
            "research_pilot" if any(r["status"] == "conditional_experiment" for r in comparison["scenarios"])
            else "diagnostic_only"
        ),
        "area_id": area_id, "area_name": view["collection"]["study_area"]["name"], "node_role": config["node_role"],
        "source_run_id": run_id, "identity": identity, "sources": sources, "heritage_advisory": matching_summary,
        "operating_restriction": closure,
        "legal": {"status": "partial", "checked": ["published_operating_restriction"] if closure["way"] else [],
                  "heritage_act": config["heritage"],
                  "unknown": ["границы и актуальный режим применительно к каждой площадке", "ПЗЗ/ВРИ",
                              "иные ЗОУИТ и разрешительность проектных работ"],
                  "note": "Пространственная маршрутизация исключает проверенный закрытый переход. "
                          "Градостроительная пригодность площадок автоматически не подтверждается."},
        "graph_quality": quality,
        "osm_base_timestamp": view["network"]["provenance"].get("osm_base_timestamp"),
        "service_sample": config["service_sample"], "published_schedule_period": period,
        "published_toilet_windows": base_windows, "published_visit_windows": visiting,
        "points": places, "city_service_diagnosis": observed, "actions": actions, "priority_checks": checks,
        "map": {"type": "FeatureCollection", "features": marker_map},
        "limitations": [
            "Условия эксперимента: режимы четырёх туалетов музея и девять заданных сочетаний точки и времени.",
            "Привязки существующих объектов к сети приблизительны; входы, качество троп и проход через территорию требуют проверки.",
            "Расчётное время пешком по OSM при 1,25 м/с; подход до привязки и очереди не включены.",
            "Ресурс — добавленные часы работы точки в сутки, не стоимость и не фактические человеко-часы.",
            "Дни внеплановых закрытий и фактическое движение транспорта не моделируются.",
            "Нет прогноза роста турпотока, стоимостной оценки в рублях и оценки неудовлетворённого спроса.",
        ],
        "attribution": "© OpenStreetMap contributors (ODbL); Geofabrik; СПб ГБУК «ГМЗ «Гатчина»",
        **comparison,
    }
    artifact = store.save_snapshot(_SOURCE_ID, area_id, "urn:tourism:derived:city-scenario-report:v1",
                                   _canonical(report), METHOD, "application/json", "partial")
    return {"snapshot_id": artifact.snapshot_id, **report}


def read_city_report(store_path, snapshot_id, run_id):
    """Verify the saved report; do not activate a report for another run."""
    store = SnapshotStore(store_path)
    artifact = store.get_snapshot(snapshot_id)
    if artifact.source_id != _SOURCE_ID or artifact.byte_length > 16 * 1024 * 1024:
        raise ValueError("Invalid city scenario report")
    report = strict_json(store.read_content(snapshot_id))
    if (not isinstance(report, dict) or report.get("stage") != "city_scenarios" or report.get("schema_version") != 1
            or report.get("source_run_id") != run_id or report.get("area_id") != artifact.area_id):
        raise ValueError("Scenario report does not belong to this project")
    return {"snapshot_id": snapshot_id, **report}



def latest_city_report(store_path, run_id, area_id):
    """Find a saved result for this exact project without contacting any source."""
    store = SnapshotStore(store_path)
    candidates = []
    for path in (store.root / "snapshots").glob("*.json"):
        try:
            item = store.get_snapshot(path.stem)
        except (OSError, ValueError, TypeError):
            continue
        if item.source_id == _SOURCE_ID and item.area_id == area_id:
            candidates.append(item)
    for artifact in sorted(candidates, key=lambda a: (a.retrieved_at, a.snapshot_id), reverse=True):
        try:
            return read_city_report(store.root, artifact.snapshot_id, run_id)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None
