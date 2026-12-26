"""Report-only adapters. Run: python -m autonomous.development.node_context --help."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .cohort_registry import assess_selected, build_case_registry
from .poi_quality import ROLES, coverage_metrics, quality_rows, straight_m


def _check_inputs(city, portfolio, trip):
    name = city.get("city")
    if not name or portfolio.get("city") != name or trip.get("passport", {}).get("city") != name:
        raise ValueError("City mismatch in context inputs")
    pbf = city.get("sources", {}).get("pbf", {}).get("sha256")
    if (not pbf or pbf != portfolio.get("pbf_sha256") or pbf != trip.get("source_pbf_sha256")
        or not city.get("source_run_id")
        or any(x.get("source_run_id") != city["source_run_id"] for x in (portfolio, trip))
        or not portfolio.get("source_report_sha256")
        or portfolio["source_report_sha256"] != trip.get("source_report_sha256")
        or not city.get("as_of") or city["as_of"] != portfolio.get("as_of")
        or city["as_of"] != trip.get("osm_as_of")):
        raise ValueError("City, portfolio and trip provenance mismatch")
    return name, pbf


def _links(name, pbf, city_date, source_report, trip_passport, origin, regional):
    context = trip_passport.get("proposed_link_context") or {}
    gate = context.get("gateway_proxy")
    when = context.get("source")
    pairs = context.get("outbound_modeled_pairs") or []
    if regional is not None:
        source = regional.get("sources", {})
        if source.get("pbf_sha256") != pbf or regional.get("as_of") != city_date:
            raise ValueError("Regional road report uses a different/unknown snapshot")
        net = regional.get("regional_road_network", {})
        matches = [g for g in net.get("gateways", []) if g.get("city_name") == name]
        if len(matches) != 1:
            raise ValueError("Regional gateway must resolve one exact city, not district/name guess")
        gate = matches[0]
        if source.get("city_input_sha256", {}).get(gate["city"]) != source_report:
            raise ValueError("Regional road report not bound to this city report")
        when = regional["as_of"]
        pairs = [p for p in net.get("pairs", []) if gate["city"] in (p.get("origin"), p.get("destination"))]
    slug = (gate or {}).get("city")
    hub = (gate or {}).get("source_hub") or {}
    if hub.get("id") and origin:
        identity = "same_mapped_object" if hub["id"] == origin["id"] else "different_mapped_objects"
    else:
        identity = "not_supplied"
    transfer = {"city_arrival_id": origin.get("id") if origin else None,
                "road_gateway_id": (gate or {}).get("id"), "road_source_hub_id": hub.get("id"),
                "hub_to_arrival_identity": identity,
                "hub_to_arrival_straight_m": straight_m(hub.get("coords"), (origin or {}).get("xy")),
                "walking_transfer": "not_verified", "return_transfer": "not_verified"}
    links = []
    for p in pairs:
        src, dest = p.get("origin", slug), p.get("destination")
        if not src or not dest or src == dest:
            raise ValueError("Regional road pair missing distinct directed endpoints")
        direction = "outbound" if src == slug else "inbound"
        links.append({"kind": "road_model", "origin": src, "destination": dest, "direction": direction,
                      "mode": "physical_car_graph", "period": when, "source": "OSM road model",
                      "status": p.get("status", "not_supplied"), "distance_m": p.get("distance_m"),
                      "origin_gateway_id": p.get("origin_gateway_id", (gate or {}).get("id") if src==slug else None),
                      "destination_gateway_id": p.get("destination_gateway_id"), "confidence": "model_only"})
    evidence = {k: "not_supplied" for k in ("road_model","published_access","scheduled_service",
                                             "observed_service","tourist_flow")}
    if links:
        evidence["road_model"] = "model_records_supplied"
    return {"evidence_by_kind": evidence, "records": sorted(links, key=lambda x:(x["origin"],x["destination"])),
            "transfer": transfer, "gtfs": "not_supplied_to_this_adapter",
            "limits": "A road, a matching name or even a matching hub ID does not establish a passenger transfer or service."}


def build_node_context(city_report: dict, portfolio: dict, trip: dict, regional: dict | None = None, *,
                       poi_layer: Path | None = None) -> dict:
    name, pbf = _check_inputs(city_report, portfolio, trip)
    old = trip["passport"]
    anchors = old.get("preset_anchors") or []
    quality = quality_rows(city_report, anchors, poi_layer=poi_layer)
    rows = quality["rows"]
    metrics = coverage_metrics(rows, portfolio.get("fixed_landmark_ids"))
    if portfolio.get("fixed_landmark_count") != len(metrics["all_ids"]):
        raise ValueError("Fixed landmark count inconsistent with IDs")
    baseline = portfolio.get("baseline", {})
    for key, axis in (("both_within","both_within"),("arrival_within","from_arrival"),("food_within","to_food")):
        val = baseline.get(key)
        if val is not None and val != metrics["coverage"][axis]["n_within"]:
            raise ValueError("Baseline and POI-level coverage disagree: " + key)
    metrics["threshold_minutes"] = city_report["city_development"]["thresholds"]["minutes"]
    metrics["resources_and_services"] = {
        role: {"unit":"OSM_records_by_role","ids":[r["id"] for r in rows if r["role"]==role],
               "attached_ids":[r["id"] for r in rows if r["role"]==role and r["attached"]],
               "hours_tag_ids":[r["id"] for r in rows if r["role"]==role and r["hours_tag"]],
               "opening_window_verified":"not_supplied"} for role in ROLES}
    cases = build_case_registry(rows, anchors)
    # Historical route diagnostics are graph-vertex observations; attach only to the same
    # directed vertices, not to names, opening windows or purported observed trips.
    prior = city_report["city_development"].get("network_diagnostics", {}).get("routes", [])
    routes = {(r["origin"],r["destination"]): (r["status"], (r.get("baseline") or {}).get("travel_time_s"))
              for r in prior}
    cases = assess_selected(cases, route_lookup=lambda a,b: routes.get((a,b), ("not_computed", None)))
    for values in metrics["resources_and_services"].values():
        values.update(n_all=len(values["ids"]), n_attached=len(values["attached_ids"]),
                      n_known_hours_tag=len(values["hours_tag_ids"]), missing_hours_reason="tag_not_supplied")
    role = old.get("role_evidence", {})
    passport = {"city": name, "boundary_id": city_report.get("boundary", {}).get("id"),
                "as_of": city_report["as_of"], "pbf_sha256": pbf, "source_run_id": city_report["source_run_id"],
                "planned_function": {"status": "not_supplied"}, "observed_activity": {"status": "not_supplied"},
                "tag_based_role": {"status": "hypothesis_only", "hypothesis": role.get("predominance_hypothesis"),
                                   "composition": role.get("composition"), "legacy_hypothesis": old.get("function_hypothesis")},
                "legacy_anchors": list(anchors), "validated_tourist_flow": "not_supplied"}
    origin = next((a for a in anchors if a.get("role")=="arrival"), None)
    links = _links(name, pbf, city_report["as_of"], portfolio["source_report_sha256"], old, origin, regional)
    return {"schema": "tourism-node-context-v1", "passport": passport, "connections": links, "poi_quality": quality,
            "case_registry": cases, "metrics": metrics}


def write_context(doc, output):
    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as temp:
        dest = Path(temp)/"bundle"
        dest.mkdir()
        for key, filename in (("passport","node-passport"), ("connections","connections"),
                              ("case_registry","case-registry"), ("metrics","metrics"), ("poi_quality","poi-quality")):
            (dest/(filename+".json")).write_text(json.dumps(doc[key], ensure_ascii=False, allow_nan=False,
                indent=2, sort_keys=True)+"\n", encoding="utf-8", newline="\n")
        for filename, records, cols in (
            ("connections", doc["connections"]["records"], ("kind","origin","destination","direction","mode","period",
            "source","status","distance_m","origin_gateway_id","destination_gateway_id","confidence")),
            ("poi-quality", doc["poi_quality"]["rows"], ("role","id","name","kind","graph_node_id","attachment",
            "offset_m","attached","attachment_reason","entrance","approach_barriers","source_scope","hours_tag"))):
            with (dest/(filename+".csv")).open("w",encoding="utf-8-sig",newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=cols, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(records)
        dest.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("city","portfolio","trip","regional"):
        parser.add_argument("--"+name, type=Path, required=name!="regional")
    parser.add_argument("--poi-layer", type=Path, help="Optional original poi.features; size and SHA256 required")
    parser.add_argument("--out",type=Path,required=True)
    opt = parser.parse_args()
    read = lambda p: json.loads(p.read_bytes()) if p else None
    write_context(build_node_context(read(opt.city), read(opt.portfolio), read(opt.trip), read(opt.regional), poi_layer=opt.poi_layer), opt.out)


if __name__ == "__main__":
    main()
