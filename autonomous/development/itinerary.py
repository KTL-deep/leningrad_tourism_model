"""Directed round trip: identical appointments, windows and incident across packages."""
from __future__ import annotations

import networkx as nx

from development.protocol import Profile, visit
from development.operating_conditions import visit_with_conditions

WEIGHT = "travel_time_s"


def edge_id(edge):
    if not edge:
        return None
    key = edge["key"]
    return edge["source"], edge["target"], tuple(key) if isinstance(key, list) else key


def view_without(graph, closed):
    return nx.subgraph_view(graph, filter_edge=lambda u, v, k: (u, v, k) != closed) if closed else graph


def edge_rows(graph, nodes):
    edges = []
    for u, v in zip(nodes, nodes[1:]):
        key, data = min(graph[u][v].items(), key=lambda item: (item[1][WEIGHT], str(item[0])))
        edges.append({"source": u, "target": v, "key": key, "seconds": data[WEIGHT]})
    return edges


class RouteCache:
    """Reuse exact immutable-weight distances and paths across equal graph probes."""

    def __init__(self, graph):
        self.graph = graph
        self.views = {}
        self.tables = {}
        self.paths = {}

    def view(self, closed):
        if closed not in self.views:
            self.views[closed] = view_without(self.graph,closed)
        return self.views[closed]

    def distances(self, node, closed, reverse=False):
        key = (node,closed,reverse)
        if key not in self.tables:
            g = self.view(closed)
            self.tables[key] = nx.single_source_dijkstra_path_length(
                g.reverse(copy=False) if reverse else g,node,weight=WEIGHT)
        return self.tables[key]

    def leg(self,u,v,closed):
        key = (u,v,closed)
        if key not in self.paths:
            g = self.view(closed)
            nodes = nx.shortest_path(g,u,v,weight=WEIGHT)
            rows = edge_rows(g,nodes)
            self.paths[key] = {"nodes":nodes,"edges":rows,"walk_seconds":round(sum(e["seconds"] for e in rows),3),
                               "line":[list(self.graph.nodes[x]["coordinate"]) for x in nodes]}
        return self.paths[key]


def unknown(reason):
    return {"status": "insufficient_inputs", "reason": reason, "legs": []}


def best_trip(graph, start, stop, meals, profile=Profile(), *, closed=None, router=None):
    """Select an attainable meal without letting an unknown or closed service count as known."""
    if not start or not stop or start["node"] not in graph or stop["node"] not in graph:
        return unknown("missing_named_origin_or_attraction")
    if not meals:
        return unknown("no_bound_meal_points")
    router = router or RouteCache(graph)
    origin, target = start["node"], stop["node"]
    start_time = profile.start_min * 60
    end_time = (profile.start_min + profile.limit_min) * 60
    outward = router.distances(origin,closed).get(target)
    if outward is None:
        return {"status": "no_path", "reason": "origin_to_attraction", "legs": []}
    by_food = router.distances(target,closed)
    back = router.distances(origin,closed,reverse=True)
    arrival = start_time + outward
    vstart, vend, status_stop = visit_with_conditions(arrival, profile.visit_min * 60, profile.weekday, stop, visit)
    geometry_options = []
    schedule_options = []
    for meal in meals:
        n = meal["node"]
        if n not in by_food or n not in back:
            continue
        walking = outward + by_food[n] + back[n]
        optimistic = start_time + walking + (profile.visit_min + profile.meal_min) * 60
        geometry_options.append((optimistic, meal["id"], meal, walking))
        if vstart is None:
            continue
        when = vend + by_food[n]
        fs, fe, status_food = visit_with_conditions(when, profile.meal_min * 60, profile.weekday, meal, visit)
        if fs is None:
            continue
        hours_unknown = status_stop == "unknown" or status_food == "unknown"
        schedule_options.append((fe + back[n], hours_unknown, meal["id"], meal, walking,
                                 [arrival, vstart, vend, when, fs, fe], status_food))
    if not geometry_options:
        return {"status": "no_path", "reason": "attraction_to_food_or_food_to_return", "legs": []}
    fit = [row for row in schedule_options if row[0] <= end_time]
    if fit:
        def operating_risk(option):
            requires_booking = "dated_slot_booking_required" in (status_stop,option[-1])
            return (int(option[1])+int(requires_booking),option[0],option[2])
        finish, hours_unknown, _, meal, walking, timing, food_status = min(fit, key=operating_risk)
        status = ("dated_slot_booking_required" if "dated_slot_booking_required" in (status_stop,food_status)
                  else "structural_only_unknown_hours" if hours_unknown
                  else "fits_dated_source_with_other_reported_hours" if "dated_source_window" in (status_stop,food_status)
                  else "fits_reported_osm_hours")
    else:
        finish, _, meal, walking = min(geometry_options, key=lambda a: (a[0], a[1]))
        timing = None
        food_status = "not_established"
        if finish > end_time:
            status = "exceeds_budget_even_without_waits"
        else:
            status = "does_not_fit_reported_schedule"
    ends = (origin, target, meal["node"], origin)
    legs = [router.leg(u,v,closed) for u,v in zip(ends,ends[1:])]
    # Distinguish the calculated walk at the represented graph nodes from a timetable or an observed walk.
    schedule = None
    if fit:
        labels = ("arrival_at_attraction", "start_visit", "finish_visit", "arrival_at_food",
                  "start_meal", "finish_meal", "return")
        schedule = dict(zip(labels, (round(v,3) for v in [*timing,finish]), strict=True))
    return {"status": status, "reason": None, "walk_seconds": round(walking, 3),
            "without_wait_seconds": round(walking + (profile.visit_min + profile.meal_min) * 60, 3),
            "structural_min_seconds": round(min(r[0] for r in geometry_options)-start_time,3),
            "total_seconds": round(finish - start_time, 3) if fit else None,
            "waiting_seconds": round(timing[1]-timing[0] + timing[4]-timing[3], 3) if fit else None,
            "schedule_seconds_from_local_midnight": schedule,
            "attraction_window": status_stop, "meal_window": food_status,
            "booking_required_not_booked": "dated_slot_booking_required" in (status_stop,food_status),
            "operating_window_unknown": "unknown" in (status_stop,food_status),
            "meal": {k: v for k, v in meal.items() if k != "hours"},
            "uses_hypothetical_service": bool(meal.get("conditional")), "legs": legs}


def fixed_in_incident(trip, closed):
    """An unadapted itinerary is not allowed to silently replace a planned leg."""
    if not closed:
        return unknown("no_predeclared_incident")
    if any(edge_id(edge) == closed for leg in trip.get("legs", []) for edge in leg["edges"]):
        return {"status": "fixed_route_interrupted", "reason": "planned_leg_contains_tested_arc",
                "legs": trip["legs"], "meal": trip.get("meal")}
    return trip


def compare(graph, origin, stop, existing, new_meal, closed, profile=Profile(), *, router=None):
    """No benefit is attributed to wayfinding if generic adaptation already yields it."""
    router = router or RouteCache(graph)
    base = best_trip(graph, origin, stop, existing, profile, router=router)
    combined_pool = [*existing, new_meal] if new_meal is not None else existing
    service = best_trip(graph, origin, stop, combined_pool, profile, router=router) if new_meal is not None else None
    adaptive = best_trip(graph, origin, stop, existing, profile, closed=closed, router=router) if closed else None
    adaptive_mix = (best_trip(graph, origin, stop, combined_pool, profile, closed=closed, router=router)
                    if closed and new_meal is not None else None)
    absent = unknown("no_eligible_conditional_site")
    no_event = unknown("no_predeclared_incident")
    return {
        "S0": {"normal": base, "incident": fixed_in_incident(base, closed)},
        "S1": {"normal": base if closed else no_event, "incident": adaptive or no_event},
        "S2": {"normal": service or absent, "incident": fixed_in_incident(service, closed) if service else absent},
        "S3": {"normal": (service or absent) if closed else no_event,
               "incident": adaptive_mix or (absent if closed else no_event)},
        "conditional_site_only_check": {
            "normal": best_trip(graph,origin,stop,[new_meal],profile,router=router) if new_meal else absent,
            "incident": best_trip(graph,origin,stop,[new_meal],profile,closed=closed,router=router)
                        if new_meal and closed else (absent if closed else no_event),
        },
        "simple_adaptive_control": {"normal": base, "incident": adaptive or no_event},
    }
