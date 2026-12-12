"""E07 acceptance: hand-calculated network, source integrity, and offline replay."""

from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace

import osmium
import pytest

from scripts.collect_territory import main as collect
from src.analysis import walking_network as walking
from src.etl.adapters.nominatim_boundary import ADAPTER_VERSION, _select
from src.etl.adapters.official_statistics import DiscoveryResult
from src.pipeline.walking_accessibility import analyze_walking, read_walking_report
from src.storage import SnapshotStore


def way(way_id, refs, coordinates, **tags):
    return {"type": "Feature", "id": f"way/{way_id}",
            "geometry": {"type": "LineString", "coordinates": coordinates},
            "properties": {"osm_type": "way", "osm_id": way_id, "node_ids": refs, "tags": tags}}


def network(*ways):
    return {"type": "FeatureCollection", "features": list(ways)}


def test_pedestrian_direction_parallel_ways_and_grade_separation():
    coords, ways = walking.way_records(network(
        way(11, [1, 2, 3], [[0, 0], [.001, 0], [.002, 0]], highway="residential", oneway="yes"),
        way(12, [3, 4], [[.002, 0], [.003, 0]], highway="footway", **{"oneway:foot": "-1"}),
        way(13, [5, 6, 7], [[.001, -.001], [.001, 0], [.001, .001]], highway="footway", bridge="yes"),
        way(14, [1, 2], [[0, 0], [.001, 0]], highway="footway"),
        way(15, [1, 4], [[0, 0], [.003, 0]], highway="footway", access="private"),
    ))
    graph, quality = walking.build_graph(coords, ways, {})
    result = walking.shortest_walk(graph, 4, 1)
    assert result["node_ids"] == [4, 3, 2, 1]
    assert result["way_ids"] == [12, 11, 11]
    # At the equator, 1 degree of longitude = 6378137 * pi / 180 metres.
    assert result["length_m"] == pytest.approx(333.958, abs=.001)
    assert result["time_s"] == pytest.approx(267.167, abs=.001)
    assert walking.shortest_walk(graph, 1, 4)["status"] == "unreachable_in_model"
    assert walking.shortest_walk(graph, 2, 6)["status"] == "unreachable_in_model"
    assert quality["weak_components"] == 2


def test_reject_conflicting_node_and_invalid_dijkstra_weight():
    first = way(10, [1, 2], [[30, 60], [30.001, 60]], highway="footway")
    conflict = way(11, [2, 3], [[30.009, 60], [30.01, 60]], highway="footway")
    with pytest.raises(ValueError, match="Conflicting OSM"):
        walking.way_records(network(first, conflict))
    graph, _ = walking.build_graph(*walking.way_records(network(first)), {})
    del graph[1][2][(10, 0, 1)]["travel_time_s"]
    with pytest.raises(ValueError, match="invalid walking edge weight"):
        walking.shortest_walk(graph, 1, 2)


def test_pedestrian_specific_permission_and_conditional_gate():
    coords, ways = walking.way_records(network(
        way(11, [1, 2, 3], [[0, 0], [.001, 0], [.002, 0]], highway="service", access="private", foot="yes"),
        way(12, [3, 4], [[.002, 0], [.003, 0]], highway="path", **{"foot:conditional": "no @ (sunset-sunrise)"}),
    ))
    graph, quality = walking.build_graph(coords, ways, {2: {"barrier": "gate"}})
    assert walking.shortest_walk(graph, 1, 3)["status"] == "unknown"
    assert quality["excluded_nodes"] == {"unverified_barrier": 1}
    assert quality["excluded_way_segments"] == {"conditional_access": 1, "node_access_or_barrier": 2}
    graph, _ = walking.build_graph(coords, ways, {2: {"barrier": "gate", "foot": "yes"}})
    assert walking.shortest_walk(graph, 1, 3)["status"] == "estimated"
    assert walking.shortest_walk(graph, 3, 4)["status"] == "unknown"


@pytest.fixture
def archived_run(tmp_path, capsys):
    store = SnapshotStore(tmp_path / "store")
    query = "Тестовый город, Ленинградская область, Россия"
    polygon = {"type": "Polygon", "coordinates": [[
        [30, 60], [30.01, 60], [30.01, 60.01], [30, 60.01], [30, 60]
    ]]}
    boundary = json.dumps([{"category": "boundary", "type": "administrative", "osm_type": "relation",
                            "osm_id": 123, "display_name": query, "geojson": polygon}]).encode()
    area = _select(boundary, query)
    boundary_snapshot = store.save_snapshot("osm_nominatim", area.area_id,
        "https://nominatim.openstreetmap.org/search", boundary, ADAPTER_VERSION, "application/json", "complete")
    geocoder = SimpleNamespace(collect=lambda _: SimpleNamespace(
        study_area=area, snapshot=boundary_snapshot, from_cache=True,
        observed_at=datetime.now(timezone.utc), attribution="OSM"))
    pbf = tmp_path / "sample.osm.pbf"
    with osmium.SimpleWriter(str(pbf)) as writer:
        for i, lon, tags in [
            (1, 30.001, {"railway": "station", "name": "Вокзал"}),
            (2, 30.002, {}),
            (3, 30.003, {"tourism": "museum", "name": "Музей"}),
            (4, 30.004, {"barrier": "gate"}),
            (5, 30.005, {"tourism": "museum", "name": "За воротами"}),
            (6, 30.0031, {"tourism": "attraction", "name": "Площадка"}),
        ]:
            latitude = 60.012 if i == 2 else 60.001  # This route must leave the city polygon.
            writer.add_node(osmium.osm.mutable.Node(id=i, location=osmium.osm.Location(lon, latitude), tags=tags))
        for way_id, refs in [(10, [1, 2, 3, 4, 5]), (11, [5, 2])]:
            tags = {"highway": "footway"} if way_id == 10 else {"highway": "footway", "foot": "private"}
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))
    url = "https://download.geofabrik.de/russia/northwestern-fed-district-latest.osm.pbf"
    record = {"url": url, "resolved_url": url, "sha256": hashlib.sha256(pbf.read_bytes()).hexdigest(),
              "size": pbf.stat().st_size, "received_at": "2026-01-01T00:00:00+00:00"}
    extract = SimpleNamespace(collect=lambda _: (pbf, record, True, (59, 29, 61, 31), {"sha256": "a" * 64}))
    stats = SimpleNamespace(discover=lambda _: DiscoveryResult("excluded", "cache_missing", (), (), ()))
    assert collect([query, "--offline", "--store", str(store.root)], boundary_adapter=geocoder,
                   extract_adapter=extract, statistics_adapter=stats) == 0
    return store, json.loads(capsys.readouterr().out)


def test_e07_replays_from_verified_pbf_without_exports_or_demand(archived_run):
    store, e03 = archived_run
    run = e03["run_manifest_id"]
    for exported in (store.root / "exports").iterdir():
        exported.unlink()
    report = analyze_walking(store.root, run)
    assert report == analyze_walking(store.root, run)
    assert report == read_walking_report(store.root, report["snapshot_id"], run)
    assert report["quality"]["excluded_nodes"] == {"unverified_barrier": 1}
    assert report["osm_base_timestamp"] is None
    routes = {route["endpoints"][1]["poi_id"]: route for route in report["routes"]}
    assert routes["node/3"]["status"] == "estimated"
    assert routes["node/3"]["node_ids"] == [1, 2, 3]
    assert routes["node/3"]["coordinates"][1][1] == 60.012
    assert routes["node/5"]["status"] == "unknown"
    assert routes["node/6"]["status"] == "conditional_estimate"
    assert routes["node/6"]["endpoints"][1]["offset_m"] > 0
    assert routes["node/6"]["time_s"] == routes["node/3"]["time_s"]
    same_node = analyze_walking(store.root, run, [("node/3", "node/6")])["routes"][0]
    assert same_node["reason"] == "same_attachment_for_distinct_poi" and "time_s" not in same_node
    with pytest.raises(ValueError, match="does not belong"):
        read_walking_report(store.root, report["snapshot_id"], "other-run")
    with pytest.raises(ValueError, match="pairs of distinct POI"):
        analyze_walking(store.root, run, [("node/1", "node/1")])


def test_reject_corrupt_source_even_if_an_export_exists(archived_run):
    store, e03 = archived_run
    pbf = store.get_snapshot(e03["source_snapshot_id"])
    path = store.root / "blobs" / (pbf.content_hash + ".bin")
    path.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="Corrupt snapshot content"):
        analyze_walking(store.root, e03["run_manifest_id"])
