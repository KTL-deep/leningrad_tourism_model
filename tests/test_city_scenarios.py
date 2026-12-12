"""Model boundaries, fair comparisons, and no fabricated official inputs."""

from datetime import date
import json
from pathlib import Path

import networkx as nx
import pytest

from src.analysis import city_scenario_model as model
from src.etl.adapters import scenario_sources as sources
from src.pipeline import scenario_design as design
from src.pipeline.city_scenarios import latest_city_report, read_city_report
from src.storage import SnapshotStore


POLICY = json.loads((Path(__file__).parents[1] / "configs" / "scenarios" / "evaluation_policy.json").read_bytes())


@pytest.fixture
def toy():
    # A and B have similarly close WC neighbours by plan distance; walking via
    # a real edge sometimes gives a different result.
    graph = nx.DiGraph()
    graph.add_edge(1, 3, travel_time_s=420)
    graph.add_edge(1, 4, travel_time_s=60)
    graph.add_edge(2, 3, travel_time_s=950)
    graph.add_edge(2, 4, travel_time_s=120)
    graph.add_edge(3, 2, travel_time_s=120)
    graph.add_edge(4, 2, travel_time_s=120)
    graph.add_edge(1, 5, travel_time_s=300)
    graph.add_edge(5, 2, travel_time_s=300)
    points = {}
    for ref, key in enumerate(("a", "b", "wc_a", "wc_b", "wc_c"), 1):
        lonlat = [30 + ref / 100000, 59]
        graph.add_node(ref, coordinate=lonlat)
        points[key] = {"point": lonlat, "attachment": {"node_id": ref}, "binding": "fixture"}
    config = {"actions": [
        {"id": "M1", "group": "existing", "facility": "wc_a", "desired_window": [660, 1140]},
        {"id": "M2", "group": "existing", "facility": "wc_b", "desired_window": [660, 1140]},
        {"id": "M3", "group": "restore_service", "facility": "wc_c", "desired_window": [660, 1020]},
    ], "service_sample": {"anchors": ["a", "b"], "minutes": [720, 1050],
                          "primary_limit_minutes": 15, "sensitivity_limit_minutes": [10, 15, 20], "visit_minutes": 5},
        "budget_staffed_hours": [2, 6, 8],
        "walking_trips": [{"id": "T", "name": "a → service → b", "start_minute": 1050,
                           "budget_minute": 30, "stops": [["a", 0], ["$wc", 5], ["b", 0]]}]}
    return model.Travel(graph, points), config, {"wc_a": [660, 1020], "wc_b": [660, 1020], "wc_c": []}


def test_same_resource_comparison_and_exact_event_replay(toy):
    travel, config, base = toy
    actions = model.candidate_actions(config, travel.points, base, date(2026, 12, 12))
    result = model.compare_packages(travel, config, base, actions, {})
    assert base["wc_b"] == [660, 1020]  # baseline not edited
    assert result["package_count"] == 8
    s0, s1, s2, s3 = result["scenarios"]
    assert s0["conditionally_covered"] == 2 and s0["trip_count"] == 0
    assert s1["conditionally_covered"] == 4 and s1["trip_count"] == 1
    assert s1["actions"] == ["M2"] and s1["added_staffed_hours_per_day"] == 2
    assert s2["actions"] == ["M3"] and s2["conditionally_covered"] == 2
    assert s3["conditionally_covered"] == 4 and s3["added_staffed_hours_per_day"] == 8
    at_two = result["budget_comparison"][0]
    assert at_two["network"]["actions"] == ["M2"]
    assert at_two["straight_line_baseline_evaluated_on_network"]["actions"] == ["M1"]
    assert at_two["straight_line_baseline_evaluated_on_network"]["conditionally_covered"] == 3
    event = result["controlled_event"]
    assert event["outage"] == "wc_b" and event["status"] == "synthetic"
    assert event["frozen"]["conditionally_covered"] == 1
    assert event["recalculated"]["actions"] == ["M1"]
    assert event["recalculated"]["conditionally_covered"] == 2


def test_blocked_action_is_excluded_before_packages_and_unknown_confers_no_credit(toy):
    travel, config, base = toy
    actions = model.candidate_actions(config, travel.points, base, date(2026, 12, 12))
    actions[1]["legal_status"] = "blocked"
    result = model.compare_packages(travel, config, base, actions, {})
    assert result["package_count"] == 4
    assert all("M2" not in p["actions"] for p in result["pareto"])
    unknown = dict.fromkeys(base)
    actions = model.candidate_actions(config, travel.points, unknown, date(2026, 12, 12))
    report = model.compare_packages(travel, config, unknown, actions, {})
    assert report["package_count"] == 1
    assert report["scenarios"][0]["coverage_unknown"] == 4
    assert all(s["status"] == "not_formed" for s in report["scenarios"][1:])


def test_service_counts_only_if_it_stays_open_during_the_visit(toy):
    travel, config, _ = toy
    sample = config["service_sample"] | {"anchors": ["a"], "minutes": [1018]}
    rows = model.coverage(travel, sample, {"wc_a": [], "wc_b": [660, 1020], "wc_c": []}, 15)
    assert rows[0]["status"] == "not_covered_in_model"
    rows = model.coverage(travel, sample, {"wc_a": [], "wc_b": [660, 1025], "wc_c": []}, 15)
    assert rows[0]["status"] == "conditional_covered"


ORDER = """О режиме работы туалетов тестового парка
1. Организовать работу следующих туалетов на территории парка:
- Туалет у Башни
- Туалет у Беседки
2. Установить следующий режим работы туалетов с 9 ноября 2026 года
до 21 апреля 2027 года:
- Туалет у Башни 1 1:00 - 17:00
- Туалет у Беседки - закрыт для посетителей
"""


def test_reads_changed_schedule_and_derives_different_proposal():
    today = date(2026, 12, 12)
    cases = {}
    point = {"evidence": {"official_landmark_name": "Башни"}}
    for cutoff, expected in (("17:00", [660, 1140]), ("17:25", [660, 1165])):
        report = sources.parse_toilet_order(ORDER.replace("17:00", cutoff))
        periods = [{**p, "source_url": "https://example.test/other.pdf"} for p in report["periods"]]
        windows, period, urls = design._scheduled_state(periods, today)
        assert period == ["2026-11-09", "2027-04-21"] and windows["Беседки"] == []
        assert urls == ["https://example.test/other.pdf"]
        proposals = design._actions(POLICY, periods, {"a": windows["Башни"]}, today, [360, 1320], {"a": point})
        assert proposals[0]["desired_window"] == expected
        cases[cutoff] = windows
    assert cases["17:00"]["Башни"] != cases["17:25"]["Башни"]
    assert design._scheduled_state(periods, date(2027, 4, 22))[0] == {}


def test_ambiguous_schedule_does_not_replace_unknown_with_closed():
    period = sources.parse_toilet_order(ORDER.replace("закрыт для посетителей", "уточнить на месте"))["periods"][0]
    assert period["toilets"]["Беседки"] is None
    with pytest.raises(ValueError, match="inventory_not_recognized"):
        sources.parse_toilet_order(ORDER.replace("Организовать работу следующих", "список поврежден"))
    disputed = sources.parse_toilet_order(ORDER.replace("17:00", "18:00"))["periods"][0]
    state, _, _ = design._scheduled_state([dict(period, source_url="a"), dict(disputed, source_url="b")],
                                         date(2026, 12, 12))
    assert state == {"Башни": None, "Беседки": None}


def _osm(id_, tags, x=30.001, y=59.001):
    return {"id": id_, "geometry": {"type": "Point", "coordinates": [x, y]}, "properties": {"tags": tags}}


def test_discovers_renamed_publication_from_site_and_replays_without_network(monkeypatch, tmp_path):
    host = "gatchinapalace.ru"
    root, park, order = [f"https://{host}{path}" for path in ("/", "/new-park/", "/files/next-2027.pdf")]
    features = {"node/3": _osm("node/3", {"tourism": "museum", "website": root + "name/"}),
                "node/4": _osm("node/4", {"tourism": "museum", "website": "http://127.0.0.1/"})}
    html = {
        root: '<a href="/new-park/">Парки музея</a><a href="https://invalid.test/">Дворцовый парк</a>'.encode(),
        park: ('<a href="http://' + host + '/files/next-2027.pdf">О режиме работы туалетов</a>').encode(),
        order: b"%PDF-checked-by-parser",
    }
    received = []
    def fetch(http, store, area_id, url, day, *, offline):
        if not offline:
            received.append(url)
            store.save_snapshot("city_operator_publication_v2", area_id, url, html[url],
                                sources.VERSION, "test/format")
        else:
            assert http.offline
            snapshots = [store.get_snapshot(p.stem) for p in (store.root / "snapshots").glob("*.json")]
            snap = next(item for item in snapshots if item.url == url)
            assert store.read_content(snap.snapshot_id) == html[url]
        return html[url], {"url": url, "status": "retrieved"}
    monkeypatch.setattr(sources, "_acquire", fetch)
    monkeypatch.setattr(sources, "read_order", lambda payload: sources.parse_toilet_order(ORDER))
    date_ = date(2026, 12, 12)
    store = SnapshotStore(tmp_path)
    live = sources.collect_profile_sources(store, "city", features, date_)
    replay = sources.collect_profile_sources(store, "city", features, date_, offline=True)
    assert live == replay
    assert received == [root, park, order]
    assert live["periods"][0]["source_url"] == order
    assert live["sources"]["operator"]["osm_ids"] == ["node/3"]
    assert live["sources"]["pages"][order]["linked_from"] == park


def test_crossing_exclusion_matches_newly_discovered_name_instead_of_fixed_way_id():
    geom = {"type": "LineString", "coordinates": [[30, 59], [30.1, 59.1]]}
    link = {"id": "way/1000099", "geometry": geom,
            "properties": {"osm_id": 1000099, "tags": {"name": "Новый Каменный мост", "bridge": "yes"}}}
    geometry = {"type": "Polygon", "coordinates": [[[29, 58], [31, 58], [31, 60], [29, 60], [29, 58]]]}
    evidence = {"closed_crossings": [{"name": "Новый Каменный мост", "source_url": "source"}],
                "sources": {"pages": {"source": {"url": "source"}}}}
    restriction = design.discover_crossings({"features": [link]}, evidence, geometry)[0]
    assert restriction["geometry"] == geom and restriction["status"] == "blocked" and restriction["way"] == 1000099
    link["properties"]["tags"]["bridge"] = "no"
    assert design.discover_crossings({"features": [link]}, evidence, geometry)[0]["status"] == "unknown"


def test_toilet_position_uses_nearby_mapped_objects_and_rejects_ties():
    landmark = _osm("node/62", {"name": "Башня"})
    one = _osm("node/5", {"amenity": "toilets"}, x=30.002)
    two = _osm("node/6", {"amenity": "toilets"}, x=30.0021)
    assert design._wc_match([one], landmark, 125, 25)[0]["id"] == "node/5"
    assert design._wc_match([one, two], landmark, 125, 25)[2] == "several_plausible_mapped_toilets"


def test_safe_reopening_of_saved_result_on_same_project_only(tmp_path):
    store = SnapshotStore(tmp_path)
    document = {"stage": "city_scenarios", "schema_version": 2, "source_run_id": "first-run", "area_id": "city"}
    raw = json.dumps(document).encode()
    snapshot = store.save_snapshot("city_scenario_report", "city", "urn:test", raw, "test", "application/json")
    assert latest_city_report(tmp_path, "first-run", "city")["snapshot_id"] == snapshot.snapshot_id
    assert latest_city_report(tmp_path, "other-run", "city") is None
    with pytest.raises(ValueError, match="does not belong"):
        read_city_report(tmp_path, snapshot.snapshot_id, "other-run")
