"""Model boundaries, fair comparisons, and no fabricated official inputs."""

from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path

import networkx as nx
import pytest

from src.analysis import city_scenario_model as model
from src.etl.adapters.scenario_sources import _interpret, collect_profile_sources
from src.pipeline.city_scenarios import _closure, _published_windows, latest_city_report, read_city_report
from src.storage import SnapshotStore


CONFIG = json.loads((Path(__file__).parents[1] / "configs" / "scenarios" / "gatchina.json").read_bytes())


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


def test_current_park_order_fails_closed_outside_date_or_for_changed_bytes(tmp_path):
    payload = b"%PDF-checked"
    config = deepcopy(CONFIG)
    config["evidence_digests"]["wc_order"] = hashlib.sha256(payload).hexdigest()
    assert _interpret("wc_order", payload, config)
    assert not _interpret("wc_order", payload + b"\n", config)
    sources = {"park": {"status": "verified_for_profile"}, "wc_order": {"status": "verified_for_profile"}}
    base, period = _published_windows(config, sources, date(2026, 12, 12))
    assert base["admiralty_wc"] == [660, 1020] and base["amphitheatre_wc"] == []
    assert period == ["2026-11-09", "2027-04-21"]
    assert set(_published_windows(config, sources, date(2027, 4, 22))[0].values()) == {None}
    assert set(_published_windows(config, {}, date(2026, 12, 12))[0].values()) == {None}
    empty = collect_profile_sources(SnapshotStore(tmp_path), "city", config, date(2026, 12, 12), offline=True)
    assert all(item["status"] == "unknown" for item in empty.values())
    assert not (tmp_path / "logs").exists()


def test_operating_restriction_requires_an_identified_link_and_official_evidence():
    bridge = CONFIG["closed_bridge"]
    geom = {"type": "LineString", "coordinates": [[30, 59], [30.1, 59.1]]}
    link = {"id": f"way/{bridge['way']}", "geometry": geom,
            "properties": {"tags": {"name": bridge["name"], "wikidata": bridge["wikidata"]}}}
    view = {"network": {"features": [link]}}
    sources = {"park": {"status": "verified_for_profile"}}
    assert _closure(view, CONFIG, sources)["geometry"] == geom
    assert _closure(view, CONFIG, sources)["status"] == "blocked"
    link["properties"]["tags"]["wikidata"] = "not-bridge"
    assert _closure(view, CONFIG, sources)["status"] == "unknown"


def test_safe_reopening_of_saved_result_on_same_project_only(tmp_path):
    store = SnapshotStore(tmp_path)
    document = {"stage": "city_scenarios", "schema_version": 1, "source_run_id": "first-run", "area_id": "city"}
    raw = json.dumps(document).encode()
    snapshot = store.save_snapshot("city_scenario_report", "city", "urn:test", raw, "test", "application/json")
    assert latest_city_report(tmp_path, "first-run", "city")["snapshot_id"] == snapshot.snapshot_id
    assert latest_city_report(tmp_path, "other-run", "city") is None
    with pytest.raises(ValueError, match="does not belong"):
        read_city_report(tmp_path, snapshot.snapshot_id, "other-run")
