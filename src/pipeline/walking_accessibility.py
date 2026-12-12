"""Build and audit a pedestrian network from an existing, verified E03/E04 run."""

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import time

import networkx
import osmium
import pyproj
from shapely.geometry import shape

from src.analysis import walking_network as walking
from src.etl.heritage_validation import strict_json
from src.presentation.results import load_run_view
from src.storage import SnapshotStore


_NODE_KEYS = ("access", "foot", "barrier", "locked", "ford",
              "access:conditional", "foot:conditional", "locked:conditional")
_MAX_SCAN_SECONDS = 180
_LIMITATIONS = [
    "OSM observations do not verify public access, entrances or opening hours.",
    "Conditional attachments do not establish an approach; offsets are excluded from route time.",
    "No path means no path in this model and source coverage, not absence in the city.",
    "The collection halo is not a validated catchment; road segments outside the city are retained.",
    "Pedestrian model only: no schedule, slope, universal-access, or field verification.",
]


def _canonical(document):
    return json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _node_tags(pbf, coordinates):
    """E03 already resolved way refs from this PBF; read only its relevant node tags."""
    tags = {}
    deadline = time.monotonic() + _MAX_SCAN_SECONDS
    nodes = osmium.FileProcessor(osmium.io.File(str(pbf), "pbf"), osmium.osm.NODE)
    for node in nodes.with_filter(osmium.filter.KeyFilter(*_NODE_KEYS)):
        if time.monotonic() > deadline:
            raise ValueError("Walking node tag scan exceeded its time limit")
        if node.id not in coordinates:
            continue
        if (node.location.lon, node.location.lat) != coordinates[node.id] or node.id in tags:
            raise ValueError("PBF node does not agree with the archived road topology")
        tags[node.id] = {key: value for key, value in node.tags if key in _NODE_KEYS}
    if time.monotonic() > deadline:
        raise ValueError("Walking node tag scan exceeded its time limit")
    return tags


def _snapshot_by_id(view, sid, source):
    items = [item for item in view["sources"] if item["snapshot_id"] == sid
             and item["area_id"] == view["run"]["area_id"] and item["source_id"] == source]
    if len(items) != 1:
        raise ValueError(f"Invalid walking input snapshot: {source}")
    return items[0]


def _source_inputs(view):
    layers = {}
    raw_ids = set()
    for role in ("network", "poi"):
        provenance = view[role].get("provenance")
        export = view["collection"]["exports"][role]
        snapshot = _snapshot_by_id(view, export["snapshot_id"], f"geofabrik_{role}")
        if (not isinstance(provenance, dict) or provenance.get("geometry_crs") != "EPSG:4326"
                or export.get("sha256") != snapshot["content_hash"]):
            raise ValueError(f"Invalid archived {role} provenance")
        raw = _snapshot_by_id(view, provenance.get("source_snapshot_id"), "geofabrik_extract")
        if raw["content_hash"] != provenance.get("source_sha256"):
            raise ValueError("OSM source hash mismatch")
        raw_ids.add(raw["snapshot_id"])
        layers[role] = {"snapshot_id": snapshot["snapshot_id"], "sha256": snapshot["content_hash"]}
    if len(raw_ids) != 1:
        raise ValueError("Roads and POI must use the same archived PBF")
    return layers, raw


def _role(feature):
    tags = feature["properties"].get("tags", {})
    if not tags.get("name"):
        return None
    if tags.get("railway") == "station" or tags.get("amenity") == "bus_station":
        return "arrival"
    if (tags.get("tourism") in {"museum", "attraction", "gallery", "viewpoint", "zoo"}
            or tags.get("leisure") in {"park", "garden"}
            or tags.get("historic") in {"castle", "memorial", "monument", "fort", "manor"}):
        return "visit"
    return None


def _automatic_pairs(features, city_geometry, graph, network_node_ids):
    """Three illustrative pairs with a fixed, transparent selection rule."""
    city = shape(city_geometry)
    choices = {"arrival": [], "visit": []}
    for feature in features.values():
        role, geom = _role(feature), feature.get("geometry")
        if role and geom and geom.get("type") == "Point" and city.covers(shape(geom)):
            choices[role].append(feature)
    arrivals = sorted(choices["arrival"], key=lambda f: (
        f["properties"]["tags"].get("railway") != "station", f["id"]
    ))
    if not arrivals or not choices["visit"]:
        return []
    origin = next((f for f in arrivals if walking.attach(graph, f, network_node_ids)["node_id"] is not None),
                  arrivals[0])
    x, y = origin["geometry"]["coordinates"]
    closest = sorted(choices["visit"], key=lambda f: (
        walking.geodesic_distance_m((x, y), f["geometry"]["coordinates"]), f["id"]
    ))
    return [(origin["id"], target["id"]) for target in closest if target is not origin][:3]


def _route(graph, coords, origin, destination):
    endpoints = []
    for item in (origin, destination):
        endpoints.append({"poi_id": item["id"], "name": item["properties"]["tags"].get("name") or item["id"],
                          **walking.attach(graph, item, coords)})
    start, end = (item["node_id"] for item in endpoints)
    if start is not None and start == end:
        return {"endpoints": endpoints, "status": "unknown", "reason": "same_attachment_for_distinct_poi"}
    result = walking.shortest_walk(graph, start, end)
    if result["status"] == "estimated" and any(item["status"] == "conditional_nearby_node" for item in endpoints):
        result["status"] = "conditional_estimate"
    if result["status"] == "unreachable_in_model" and any(
            item["status"] == "conditional_nearby_node" for item in endpoints):
        result["status"] = "unknown"
        result["reason"] = "no_path_between_conditional_attachments"
    return {"endpoints": endpoints, **result}


def analyze_walking(store_path, run_id, pairs=()):
    """Recompute offline and save an immutable report for the exact input versions."""
    store = SnapshotStore(store_path)
    view = load_run_view(store.root, run_id)
    if view["run"]["status"] not in ("partial", "succeeded"):
        raise ValueError("Walking calculation requires a completed spatial collection")
    features = {item["id"]: item for item in view["poi"]["features"]}
    if len(pairs) > 20 or any(len(pair) != 2 or pair[0] == pair[1] or
                              any(poi_id not in features for poi_id in pair) for pair in pairs):
        raise ValueError("Expected up to 20 pairs of distinct POI IDs from this run")
    sources, raw = _source_inputs(view)
    algorithm_hash = hashlib.sha256(Path(walking.__file__).read_bytes() + b"\0" +
                                    Path(__file__).read_bytes()).hexdigest()
    identity = {
        "method": walking.METHOD, "algorithm_sha256": algorithm_hash,
        "mode": "walking", "speed_m_s": walking.SPEED_M_S, "snap_limit_m": walking.SNAP_LIMIT_M,
        "libraries": {"networkx": networkx.__version__, "pyproj": pyproj.__version__,
                      "proj": pyproj.proj_version_str, "osmium": version("osmium")},
        "road_input": sources["network"], "pbf_sha256": raw["content_hash"],
    }
    coords, ways = walking.way_records(view["network"])
    # load_run_view verified the raw snapshot bytes along with all derived data.
    pbf = store.root / "blobs" / (raw["content_hash"] + ".bin")
    graph, quality = walking.build_graph(coords, ways, _node_tags(pbf, coords) if coords else {})
    auto = not pairs
    if auto:
        pairs = _automatic_pairs(features, view["collection"]["study_area"]["request_geometry"], graph, coords)
    report = {
        "schema_version": 1, "stage": "walking_accessibility", "status": "partial" if graph else "unknown",
        "source_run_id": run_id, "area_id": view["run"]["area_id"],
        "area_name": view["collection"]["study_area"]["name"],
        "collection_scope": {"halo_m": view["collection"].get("surrounding_m"), "adequacy": "not_validated"},
        "graph_sha256": hashlib.sha256(_canonical(identity)).hexdigest(), "profile": identity,
        "sources": {**sources, "pbf": {key: raw[key] for key in ("snapshot_id", "content_hash", "url", "retrieved_at")}},
        "osm_base_timestamp": view["network"]["provenance"].get("osm_base_timestamp"),
        "quality": quality, "example_policy": "nearest_named_visits_from_arrival_by_geodesic" if auto else "selected_pairs",
        "example_status": "available" if pairs else "no_named_arrival_or_visit_in_city",
        "routes": [_route(graph, coords, features[start], features[end]) for start, end in pairs],
        "limitations": _LIMITATIONS, "attribution": "© OpenStreetMap contributors (ODbL); Geofabrik",
    }
    snapshot = store.save_snapshot("walking_accessibility", view["run"]["area_id"],
                                   "urn:tourism:derived:walking-accessibility:v1", _canonical(report),
                                   walking.METHOD, "application/json", "partial")
    return {"snapshot_id": snapshot.snapshot_id, **report}


def read_walking_report(store_path, snapshot_id, run_id):
    """Read an immutable result for the currently selected run only."""
    store = SnapshotStore(store_path)
    snapshot = store.get_snapshot(snapshot_id)
    if snapshot.source_id != "walking_accessibility" or snapshot.byte_length > 64 * 1024 * 1024:
        raise ValueError("Invalid walking result snapshot")
    report = strict_json(store.read_content(snapshot_id))
    if (not isinstance(report, dict) or report.get("stage") != "walking_accessibility" or report.get("schema_version") != 1
            or report.get("source_run_id") != run_id or report.get("area_id") != snapshot.area_id):
        raise ValueError("Walking result does not belong to this run")
    return {"snapshot_id": snapshot_id, **report}
