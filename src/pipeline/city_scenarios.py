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
from src.pipeline import scenario_design
from src.pipeline.walking_accessibility import _canonical, _node_tags, _source_inputs
from src.presentation.results import load_run_view
from src.storage import SnapshotStore


METHOD = "city-scenario-automatic-v2"
_ZONE = ZoneInfo("Europe/Moscow")
_PROFILE = Path(__file__).resolve().parents[2] / "configs" / "scenarios" / "evaluation_policy.json"
_SOURCE_ID = "city_scenario_report"
_OTHER_SERVICES = {
    "food": {"cafe", "restaurant", "fast_food", "food_court"},
    "toilets": {"toilets"},
    "water": {"drinking_water"},
    "accommodation": {"hotel", "hostel", "guest_house", "motel", "apartment"},
}


def _policy(view):
    leaves = [item for item in view["sources"] if item["source_id"] == "osm_nominatim"]
    if len(leaves) != 1 or leaves[0]["byte_length"] > 4 * 1024 * 1024:
        raise ValueError("No unique verified city boundary source")
    if "Ленинградская область" not in view["collection"]["study_area"].get("jurisdictions", []):
        raise ValueError("Сценарный расчёт ограничен Ленинградской областью")
    return strict_json(_PROFILE.read_bytes()), leaves[0]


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
               Path(scenario_sources.__file__), Path(scenario_design.__file__),
               Path(__file__).with_name("walking_accessibility.py"))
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
    policy, boundary = _policy(view)
    area_id = view["run"]["area_id"]
    layers, raw = _source_inputs(view)
    timestamp = view["network"]["provenance"].get("osm_base_timestamp") or raw["retrieved_at"]
    observed_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if observed_at.tzinfo is None or today < observed_at.astimezone(_ZONE).date():
        raise ValueError("Reference date precedes the available OSM observations")
    features = {f["id"]: f for f in view["poi"]["features"]}
    area = view["collection"]["study_area"]
    city = shape(area["request_geometry"])
    city_features = {k: f for k, f in features.items() if f.get("geometry")
                     and f["geometry"].get("type") == "Point" and city.covers(Point(f["geometry"]["coordinates"]))}
    evidence = scenario_sources.collect_profile_sources(store, area_id, city_features, today, offline=offline)
    sources = evidence["sources"]["pages"]
    pbf = store.root / "blobs" / (raw["content_hash"] + ".bin")
    coords, all_ways = walking.way_records(view["network"])
    checks_on_crossings = scenario_design.discover_crossings(view["network"], evidence, area["request_geometry"])
    closed_ways = {check["way"] for check in checks_on_crossings if check["status"] == "blocked"}
    ways = {key: value for key, value in all_ways.items() if key not in closed_ways}
    node_tags = _node_tags(pbf, coords) if coords else {}
    graph, quality = walking.build_graph(coords, ways, node_tags)
    design = scenario_design.create_design(view, features, graph, coords, evidence, policy, today)
    places, base_windows, visiting = design["places"], design["base"], design["visiting"]
    travel = model.Travel(graph, places)
    actions = model.candidate_actions(design, places, base_windows, today)
    comparison = model.compare_packages(travel, design, base_windows, actions, visiting)
    cutoff = design["service_sample"]["primary_limit_minutes"]
    anchors = [key for key, place in places.items() if place["role"] != "service"]
    observed = _observed_services(graph, coords, view, travel, anchors, cutoff)
    cfg = store.save_snapshot("city_scenario_policy", area_id, "urn:tourism:city-scenario:evaluation-policy:v2",
                              _canonical(policy), METHOD, "application/json", "complete")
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
    for closure in checks_on_crossings:
        if closure["geometry"] is not None:
            marker_map.append({"type": "Feature", "geometry": closure["geometry"],
                               "properties": {"id": closure["id"], "role": "closed_link",
                                              "name": closure["name"]}})
    checks = [
        {"trip": step["id"], "name": places[step["at"]]["name"], "point": places[step["at"]]["point"],
         "measure": "Проверить фактический подход и связность на месте вместе с оператором; не добавлять короткий путь без подтверждения.",
         "phase": 0, "effect_status": "not_modelled"}
        for step in comparison["scenarios"][0]["trips"]
        if step["reason"] == "unverified_network_connection" and step["at"] in anchors
    ]
    report = {
        "schema_version": 2, "stage": "city_scenarios", "status": (
            "research_pilot" if any(r["status"] == "conditional_experiment" for r in comparison["scenarios"])
            else "diagnostic_only"
        ),
        "area_id": area_id, "area_name": view["collection"]["study_area"]["name"], "node_role": design["city_role"],
        "source_run_id": run_id, "identity": identity, "sources": sources, "heritage_advisory": matching_summary,
        "operator_discovery": evidence["sources"]["operator"],
        "operating_restrictions": checks_on_crossings,
        "legal": {"status": "partial" if closed_ways else "unknown",
                  "checked": ["published_operating_restriction"] if closed_ways else [],
                  "unknown": ["границы и актуальный режим применительно к каждой площадке", "ПЗЗ/ВРИ",
                              "иные ЗОУИТ и разрешительность проектных работ"],
                  "note": "Программа учитывает только найденные и однозначно привязанные сообщения о закрытии. "
                          "Градостроительная пригодность площадок автоматически не подтверждается."},
        "graph_quality": quality,
        "osm_base_timestamp": view["network"]["provenance"].get("osm_base_timestamp"),
        "service_sample": design["service_sample"], "published_schedule_period": design["period"],
        "published_toilet_windows": base_windows, "published_visit_windows": visiting,
        "parsed_toilet_orders": evidence["periods"], "parsed_operator_visiting": evidence["visiting"],
        "points": places, "city_service_diagnosis": observed, "actions": actions, "priority_checks": checks,
        "map": {"type": "FeatureCollection", "features": marker_map},
        "limitations": [
            "Проверяются автоматически найденные точки и время из исследовательской политики; это не выборка всех поездок.",
            "Ближайшее OSM-наблюдение к именованному ориентиру — условное сопоставление, а не проверенный вход.",
            "Расчётное время пешком по OSM при 1,25 м/с; подход до привязки и очереди не включены.",
            "Ресурс — добавленные часы работы точки в сутки, не стоимость и не фактические человеко-часы.",
            "Дни внеплановых закрытий и фактическое движение транспорта не моделируются.",
            "Нет прогноза роста турпотока, стоимостной оценки в рублях и оценки неудовлетворённого спроса.",
        ],
        "attribution": "© OpenStreetMap contributors (ODbL); Geofabrik; официальные источники по ссылкам в отчёте",
        **comparison,
    }
    artifact = store.save_snapshot(_SOURCE_ID, area_id, "urn:tourism:derived:city-scenario-report:v2",
                                   _canonical(report), METHOD, "application/json", "partial")
    return {"snapshot_id": artifact.snapshot_id, **report}


def read_city_report(store_path, snapshot_id, run_id):
    """Verify the saved report; do not activate a report for another run."""
    store = SnapshotStore(store_path)
    artifact = store.get_snapshot(snapshot_id)
    if artifact.source_id != _SOURCE_ID or artifact.byte_length > 16 * 1024 * 1024:
        raise ValueError("Invalid city scenario report")
    report = strict_json(store.read_content(snapshot_id))
    if (not isinstance(report, dict) or report.get("stage") != "city_scenarios" or report.get("schema_version") != 2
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
