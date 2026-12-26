"""Run a fixed A→B→C→A cohort with the production itinerary engine."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from .itinerary import RouteCache, best_trip

MODES = ("S0", "S2", "conditional_site_only_check")
ABLATIONS = ("unavailable_activity", "no_outbound_connection", "no_eligible_food", "no_return_path")
WINDOW_RELAXATIONS = ("ignore_activity_hours", "ignore_food_hours", "ignore_all_hours", "transport_only")
DURATION_FIELDS = ("walk_seconds", "without_wait_seconds", "structural_min_seconds",
                   "total_seconds", "waiting_seconds")


def _compact(trip):
    return {"status": trip["status"], "reason": trip.get("reason"),
            **{k: trip.get(k) for k in DURATION_FIELDS},
            "meal_id": (trip.get("meal") or {}).get("id"),
            "uses_hypothetical_service": trip.get("uses_hypothetical_service"),
            "attraction_window": trip.get("attraction_window"),
            "meal_window": trip.get("meal_window"),
            "leg_seconds": [leg["walk_seconds"] for leg in trip.get("legs", [])],
            "operating_window_unknown": trip.get("operating_window_unknown")}


def _missing(reason, status="not_computed"):
    return _compact({"status":status,"reason":reason})


def _place(row):
    return {"id":row["id"], "name":row.get("name") or row["id"], "node":row["graph_node_id"],
            "xy":row["xy"], "role":row["role"], "hours":row.get("hours_tag"),
            "attachment":row["attachment"], "conditional":False}


def _site(portfolio, graph):
    plan = next((p for p in portfolio.get("packages", [])
                 if p.get("kind") == "hypothetical_food_service" and len(p.get("site_ids", [])) == 1), None)
    if plan is None:
        return None
    ids = plan["site_ids"]
    sites = [s for s in portfolio.get("candidate_sites", []) if s["id"] == ids[0]]
    if len(sites) != 1:
        raise ValueError("Selected conditional site must resolve to one portfolio record")
    s = sites[0]
    if s.get("node_id") not in graph:
        return None
    return {"id":s["id"], "name":s.get("name") or s["id"], "node":s["node_id"], "xy":s["mapped_point"],
            "role":"hypothetical_food", "hours":None, "attachment":s.get("attachment_status"),
            "conditional":True}


class _MaskedDistances:
    """One counterfactual leg dependency, not an asserted network closure.

    The affected query alone is masked. All other distances/paths are original,
    shared across comparisons. The itinerary engine tests the resulting chain.
    """
    def __init__(self, base, origin, target, kind):
        self.base, self.origin, self.target, self.kind = base, origin, target, kind

    def distances(self, node, closed, reverse=False):
        if self.kind == "no_return_path" and node == self.origin and reverse:
            return {}
        original = self.base.distances(node, closed, reverse)
        if self.kind == "no_outbound_connection" and node == self.origin and not reverse:
            return {k:v for k,v in original.items() if k != self.target}
        return original

    def leg(self,u,v,closed):
        return self.base.leg(u,v,closed)


def _ablate(graph, start, stop, meals, profile, router, base):
    # A missing baseline chain cannot demonstrate a dependency. Do not select a
    # replacement successful pair. Unknown operating evidence remains unknown.
    if len(base.get("legs", [])) != 3:
        return {key:_missing("no_complete_baseline_structural_chain", "not_applicable") for key in ABLATIONS}
    def closed(p):
        return dict(p, hours="Mo-Su off")
    return {
        "unavailable_activity": _compact(best_trip(graph,start,closed(stop),meals,profile,router=router)),
        "no_eligible_food": _compact(best_trip(graph,start,stop,[closed(p) for p in meals],profile,router=router)),
        "no_outbound_connection": _compact(best_trip(graph,start,stop,meals,profile,
            router=_MaskedDistances(router,start["node"],stop["node"],"no_outbound_connection"))),
        "no_return_path": _compact(best_trip(graph,start,stop,meals,profile,
            router=_MaskedDistances(router,start["node"],stop["node"],"no_return_path"))),
    }


def _relax_windows(graph, start, stop, meals, profile, router, base):
    """Conditional upper-availability comparisons; never evidence of opening."""
    def assume_open(place):
        return dict(place, hours="24/7")
    output = {}
    for mode, b, cc in (
        ("ignore_activity_hours", assume_open(stop), meals),
        ("ignore_food_hours", stop, [assume_open(c) for c in meals]),
        ("ignore_all_hours", assume_open(stop), [assume_open(c) for c in meals])):
        r = _compact(best_trip(graph,start,b,cc,profile,router=router))
        r["engine_status"] = r["status"]
        if mode in ("ignore_activity_hours", "ignore_all_hours"):
            r["attraction_window"] = "assumed_open_for_contrast"
        if mode in ("ignore_food_hours", "ignore_all_hours"):
            r["meal_window"] = "assumed_open_for_contrast"
        if r["status"] in ("fits_reported_osm_hours","fits_dated_source_with_other_reported_hours"):
            r["status"] = "fits_assumed_relaxed_window"
        output[mode] = r
    # best_trip already found the minimum full cycle regardless of hours, adding
    # precisely the common B and C dwell. Subtract them; do not model a visit.
    structural = base.get("structural_min_seconds")
    if structural is None:
        output["transport_only"] = _missing("no_complete_structural_chain", "not_applicable")
    else:
        walking = round(structural - (profile.visit_min+profile.meal_min)*60,3)
        output["transport_only"] = _compact({"status":"structural_lower_bound",
            "walk_seconds": walking, "structural_min_seconds":walking,
            "reason":"all_windows_and_dwell_omitted; not_a_complete_visit"})
    return output


def evaluate_fixed_sample(context, graph, portfolio, profile):
    """Compare old and hypothetical food pools on outcome-blind immutable IDs.

    Caller must provide the graph previously verified against the same source
    snapshot. No graph means explicit not_computed for every case and model.
    The hours are source tags from the context (not independently verified visits).
    """
    rows = context["poi_quality"]["rows"]
    registry = context["case_registry"]
    passport = context["passport"]
    for k in ("city", "source_run_id", "pbf_sha256"):
        if passport.get(k) != portfolio.get(k):
            raise ValueError("Portfolio does not match the fixed cohort: " + k)
    index = {(p["role"],p["id"]):p for p in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate POI role identity")
    selected = registry["selected"]
    if len(selected) != registry["selected_count"] or len({c["id"] for c in selected}) != len(selected):
        raise ValueError("Invalid selected cohort")
    if graph is not None and not graph.is_directed():
        raise ValueError("Directed walking graph required")
    router = RouteCache(graph) if graph is not None else None
    def bound(r):
        return bool(r["attached"] and r["graph_node_id"] in graph)
    meals = [_place(p) for p in rows if p["role"]=="food" and graph is not None and bound(p)]
    meals.sort(key=lambda p:p["id"])
    new = _site(portfolio, graph) if graph is not None else None
    results = []; map_cases=[]
    def mapped(r):
        return {"status":r["status"],"seconds":r.get("total_seconds"),"uses_site":r.get("uses_hypothetical_service"),
            "legs":[l["line"] for l in r.get("legs",[])],"meal":({k:r["meal"].get(k) for k in ("id","name","xy")}|{"role":"meal"}) if r.get("meal") else None}
    for case in selected:
        a, b = index.get(("arrival",case["origin_id"])), index.get(("attraction",case["destination_id"]))
        if (a is None or b is None or a["graph_node_id"] != case["origin_node"] or
            b["graph_node_id"] != case["destination_node"]):
            raise ValueError("Case identity does not match frozen POI rows")
        result = {k:case[k] for k in ("id","origin_id","destination_id","origin_node","destination_node")}
        display={"id":case["id"],"points":[{k:point[k] for k in ("id","role","name","xy")} for point in (a,b)],"cases":{}}
        if graph is None:
            result["models"] = {m:_missing("verified_graph_not_supplied") for m in MODES}
            result["ablations"] = {m:_missing("verified_graph_not_supplied") for m in ABLATIONS}
            result["window_relaxations"] = {m:_missing("verified_graph_not_supplied") for m in WINDOW_RELAXATIONS}
        elif not bound(a) or not bound(b):
            result["models"] = {m:_missing("unbound_case_endpoint", "insufficient_inputs") for m in MODES}
            result["ablations"] = {m:_missing("unbound_case_endpoint", "not_applicable") for m in ABLATIONS}
            result["window_relaxations"] = {m:_missing("unbound_case_endpoint", "not_applicable") for m in WINDOW_RELAXATIONS}
        else:
            start, stop = _place(a), _place(b)
            base = best_trip(graph,start,stop,meals,profile,router=router)
            result["models"] = {"S0": _compact(base)}
            display["cases"]["S0"]=mapped(base)
            for mode, available in (("S2", [*meals,new]), ("conditional_site_only_check",[new])):
                value=(best_trip(graph,start,stop,available,profile,router=router) if new else
                       _missing("no_bound_single_hypothetical_site", "not_applicable"))
                result["models"][mode]=_compact(value)
                if mode=="S2":display["cases"]["S2"]=mapped(value)
            result["ablations"] = _ablate(graph,start,stop,meals,profile,router,base)
            result["window_relaxations"] = _relax_windows(graph,start,stop,meals,profile,router,base)
        for key in ("S0","S2"):
            if key not in display["cases"]:display["cases"][key]=mapped(result["models"][key])
        map_cases.append(display)
        results.append(result)
    summary = {}
    groups = {"models": MODES, "ablations": ABLATIONS, "window_relaxations": WINDOW_RELAXATIONS}
    for group, modes in groups.items():
        summary[group] = {}
        for mode in modes:
            vals = [r[group][mode] for r in results]
            summary[group][mode] = {"n_selected":len(results),
                "n_total_seconds_reported":sum(v["total_seconds"] is not None for v in vals),
                "status_counts":dict(sorted(Counter(v["status"] for v in vals).items()))}
    return {"schema":"fixed-itinerary-sample-v1","city":passport["city"],"source_run_id":passport["source_run_id"],
            "profile":asdict(profile),"pbf_sha256":passport["pbf_sha256"],"eligible_count":registry["eligible_count"],
            "selected_ids":[c["id"] for c in selected], "results":results, "summary":summary,
            "map_cases":map_cases,"graph_supplied":graph is not None, "additional_site_id":new["id"] if new else None,
            "food_pool_ids":[p["id"] for p in meals] if graph is not None else None,
            "ablation_basis":"S0; modeled leg or reported window artificially disabled, not observed restrictions",
            "window_relaxation_basis":"S0; assume specified windows open only in contrast; transport lower bound omits dwell and all windows",
            "limits":"Model only; exact POI tags where supplied, not verified entrance, real trip, demand or booking."}
