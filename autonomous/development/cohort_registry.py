"""An outcome-blind, reproducible A × B cohort, separate from fixed landmark D."""
from __future__ import annotations

from collections import defaultdict
from itertools import product


def build_case_registry(rows, legacy_anchors=(), limit=24):
    """Round robin over sorted type strata, lexicographic typed OSM IDs within strata."""
    if type(limit) is not int or limit < 1:
        raise ValueError("Invalid pair limit")
    groups = {r: defaultdict(list) for r in ("arrival", "attraction")}
    unnamed = {r: [] for r in groups}
    points = {}
    for p in rows:
        role = p["role"]
        if role not in groups:
            continue
        key = (role, p["id"])
        if key in points:
            raise ValueError("Duplicate role identity")
        points[key] = p
        if p["named"]:
            groups[role][p["kind"]].append(p["id"])
        else:
            unnamed[role].append(p["id"])
    strata, cursors = [], []
    for (ak, aa), (bk, bb) in product(sorted(groups["arrival"].items()),
                                        sorted(groups["attraction"].items())):
        aa, bb = sorted(aa), sorted(bb)
        both = sorted(set(aa)&set(bb))
        strata.append({"arrival_kind": ak, "resource_kind": bk, "arrival_ids": aa,
                       "resource_ids": bb, "same_object_excluded_ids": both,
                       "eligible_count": len(aa)*len(bb)-len(both), "selected_count": 0})
        cursors.append(((a, b) for a,b in product(aa,bb) if a != b))
    selected = []
    while len(selected) < limit:
        advanced = False
        for s, cursor in zip(strata, cursors):
            pair = next(cursor, None)
            if pair is None:
                continue
            a, b = pair
            ra, rb = points[("arrival", a)], points[("attraction", b)]
            selected.append({"id": a + ">" + b, "origin_id": a, "destination_id": b,
                             "origin_node": ra["graph_node_id"], "destination_node": rb["graph_node_id"],
                             "arrival_kind": s["arrival_kind"], "resource_kind": s["resource_kind"],
                             "routing_status": "not_computed" if ra["attached"] and rb["attached"]
                                               else "unknown_attachment"})
            advanced = True
            s["selected_count"] += 1
            if len(selected) == limit:
                break
        if not advanced:
            break
    total = sum(s["eligible_count"] for s in strata)
    old = {}
    for a in legacy_anchors:
        role, oid = a.get("role"), a.get("id")
        if role not in groups:
            continue
        if (role, oid) not in points or role in old:
            raise ValueError("Legacy anchor must match one exact role/OSM ID in the city")
        old[role] = oid
    return {"unit": "directed_named_arrival_resource_pair", "rule": "type_strata_round_robin_then_osm_id_v1",
            "selection_uses_routing_results": False, "limit": limit,
            "eligible_count": total, "selected_count": len(selected), "excluded_by_limit": total-len(selected),
            "excluded_unnamed_ids": {k: sorted(v) for k,v in unnamed.items()}, "strata": strata,
            "empty_named_roles": [k for k in groups if not groups[k]], "selected": selected,
            "legacy_pair": {"origin_id": old.get("arrival"), "destination_id": old.get("attraction")},
            "note": "Unknown attachment and untested/unreachable pairs are not selection filters."}



def assess_selected(registry, *, route_lookup=None):
    """Apply directed A→B evidence after selection, never drop or reorder a case.

    route_lookup(u,v) returns (status, seconds); caller binds it to the city snapshot.
    An untested pair, no path and a zero-length model leg are different outcomes.
    """
    import math
    selected = []
    for case in registry["selected"]:
        row = dict(case)
        row["model_leg_seconds"] = None
        if row["routing_status"] != "unknown_attachment" and route_lookup is not None:
            status, seconds = route_lookup(row["origin_node"], row["destination_node"])
            if status not in {"modeled_on_snapshot","unreachable_on_snapshot","not_computed","endpoint_not_attached"}:
                raise ValueError("Invalid directed route status")
            if status == "modeled_on_snapshot":
                if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds < 0:
                    raise ValueError("Invalid model leg seconds")
                row["model_leg_seconds"] = seconds
            elif seconds is not None:
                raise ValueError("Non-routed case cannot have a duration")
            row["routing_status"] = status
        selected.append(row)
    return dict(registry, selected=selected)


def assess_on_graph(registry, graph):
    """Use the directed graph already verified by output_city, never substitute straight lines.

    The caller owns graph/POI provenance. Do not pass an unverified external graph.
    Caches single-source costs across selected targets; does not change the cohort.
    """
    import networkx as nx
    if not graph.is_directed():
        raise ValueError("A directed verified pedestrian graph is required")
    cache = {}

    def lookup(origin, destination):
        if origin not in graph or destination not in graph:
            return "endpoint_not_attached", None
        if origin not in cache:
            def weight(u, v, data):
                # NetworkX otherwise defaults a missing travel_time_s to one second.
                import math
                choices = data.values() if graph.is_multigraph() else (data,)
                times = [d.get("travel_time_s") for d in choices]
                if not times or any(type(t) not in (int,float) or not math.isfinite(t) or t<0 for t in times):
                    raise ValueError("Missing or invalid walking time")
                return min(times)
            cache[origin] = nx.single_source_dijkstra_path_length(graph, origin, weight=weight)
        if destination not in cache[origin]:
            return "unreachable_on_snapshot", None
        return "modeled_on_snapshot", cache[origin][destination]

    return assess_selected(registry, route_lookup=lookup)
