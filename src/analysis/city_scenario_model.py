"""Small, auditable set of service scenarios; the same calculation evaluates every package."""

from itertools import combinations
import math
from statistics import median

import networkx as nx

from src.analysis import walking_network as walking


class Travel:
    """One bounded set of origin searches, shared by samples, trips and scenarios."""

    def __init__(self, graph, points):
        self.graph = graph
        self.points = points
        self._tables = {}

    def table(self, origin):
        if origin is None or origin not in self.graph:
            return {}
        if origin not in self._tables:
            self._tables[origin] = nx.single_source_dijkstra_path_length(
                self.graph, origin, weight="travel_time_s", cutoff=4 * 3600
            )
        return self._tables[origin]

    def distance(self, origin, target, *, straight=False):
        a, b = self.points[origin], self.points[target]
        u, v = a["attachment"]["node_id"], b["attachment"]["node_id"]
        if u is None or v is None or (u == v and origin != target):
            return None
        if straight:
            return walking.geodesic_distance_m(a["point"], b["point"]) / walking.SPEED_M_S
        return self.table(u).get(v)

    def geometry(self, origin, target):
        u, v = (self.points[key]["attachment"]["node_id"] for key in (origin, target))
        path = nx.shortest_path(self.graph, u, v, weight="travel_time_s") if v in self.table(u) else []
        return [list(self.graph.nodes[ref]["coordinate"]) for ref in path]


def apply_actions(windows, actions, *, outage=None):
    """Apply approved experimental assumptions only; an outage cannot be undone by changing hours."""
    return dict(windows) | {a["facility"]: a["desired_window"] for a in actions
                            if a["legal_status"] != "blocked" and a["facility"] != outage}


def coverage(travel, sample, windows, limit, *, straight=False):
    """Score only the model sample, with unknown/no modelled service as separate outcomes."""
    rows = []
    for anchor in sample["anchors"]:
        for minute in sample["minutes"]:
            options, unknown = [], False
            for key, window in windows.items():
                if window == []:
                    continue
                if window is None:
                    unknown = True
                    continue
                distance = travel.distance(anchor, key, straight=straight)
                if distance is None:
                    unknown = True
                    continue
                if distance > limit * 60:
                    continue
                arrival = minute + distance / 60
                if window[0] <= arrival and arrival + sample["visit_minutes"] <= window[1]:
                    options.append((distance, key))
            result = min(options, default=None)
            rows.append({"anchor": anchor, "minute": minute,
                         "status": "conditional_covered" if result else "unknown" if unknown else "not_covered_in_model",
                         "toilet": result[1] if result else None, "walk_s": round(result[0], 3) if result else None})
    return rows


def _simulate(travel, stops, start, budget, dated_windows):
    minute = start
    legs, log = [], []
    previous = None
    for name, duration in stops:
        if name in dated_windows and dated_windows[name][0] == []:
            return {"status": "not_feasible_in_tested_chain", "reason": "closed_in_profile", "at": name}
        if previous is not None:
            seconds = travel.distance(previous, name)
            if seconds is None:
                return {"status": "unknown", "reason": "unverified_network_connection", "at": name}
            minute += seconds / 60
            legs.append({"from": previous, "to": name, "walk_s": round(seconds, 3)})
        arrival = minute
        if name in dated_windows:
            hours, last = dated_windows[name]
            if hours is None:
                return {"status": "unknown", "reason": "unverified_opening_hours", "at": name}
            if not hours:
                return {"status": "not_feasible_in_tested_chain", "reason": "closed_in_profile", "at": name}
            minute = max(minute, hours[0])
            if minute + duration > hours[1] or last is not None and minute > last:
                return {"status": "not_feasible_in_tested_chain", "reason": "outside_visit_window", "at": name}
        if minute + duration > start + budget:
            return {"status": "not_feasible_in_tested_chain", "reason": "time_budget_exceeded", "at": name}
        log.append({"location": name, "arrival_minute": round(arrival, 2),
                    "visit_minute": round(minute, 2), "departure_minute": round(minute + duration, 2)})
        minute += duration
        previous = name
    return {"status": "conditionally_feasible", "reason": None,
            "elapsed_minute": round(minute - start, 2), "stops": log, "legs": legs}


def trip_outcomes(travel, profiles, museum_and_park, wc_hours, *, geometry=False):
    windows = (museum_and_park | {key: (hours, None) for key, hours in wc_hours.items()})
    output = []
    for profile in profiles:
        uses_wc = any(name == "$wc" for name, _ in profile["stops"])
        choices = sorted(wc_hours) if uses_wc else [None]
        if not choices:
            output.append({"id": profile["id"], "name": profile["name"], "toilet": None,
                           "budget_minute": profile["budget_minute"], "status": "unknown",
                           "reason": "unverified_opening_hours"})
            continue
        results = [
            (toilet, _simulate(travel, [(toilet if name == "$wc" else name, duration)
                                      for name, duration in profile["stops"]],
                               profile["start_minute"], profile["budget_minute"], windows))
            for toilet in choices
        ]
        def order(pair):
            _, result = pair
            rank = {"conditionally_feasible": 0, "unknown": 1, "not_feasible_in_tested_chain": 2}
            return rank[result["status"]], result.get("elapsed_minute", math.inf), pair[0] or ""

        chosen, result = min(results, key=order)
        if geometry:
            for leg in result.get("legs", ()):
                leg["coordinates"] = travel.geometry(leg["from"], leg["to"])
        output.append({"id": profile["id"], "name": profile["name"], "toilet": chosen,
                       "budget_minute": profile["budget_minute"], **result})
    return output


def candidate_actions(config, points, base_windows, today):
    output = []
    for template in config["actions"]:
        key, desired = template["facility"], template["desired_window"]
        prev = base_windows[key]
        parts = points[key]
        if prev is None:
            reason = "unverified_current_service_schedule"
        elif not parts["point"] or parts["attachment"]["node_id"] is None:
            reason = "service_location_unverified_or_unattached"
        elif template["group"] == "restore_service" and prev != []:
            reason = "facility_not_closed_for_season"
        elif template["group"] == "existing" and (not prev or desired[0] != prev[0] or desired[1] <= prev[1]):
            reason = "no_supported_opening_time_extension"
        else:
            reason = None
        added = None if reason else (desired[1] - (prev[1] if prev else desired[0])) / 60
        output.append({**template, "previous_window": prev, "eligible_for_experiment": reason is None,
                       "exclusion_reason": reason, "added_staffed_hours_per_day": added,
                       "capex_rub": None, "opex_rub": None, "legal_status": "requires_review",
                       "owner_role": "Оператор объекта; согласование режима и содержания",
                       "legal_scope": "Эксплуатация без строительных работ; согласие оператора не получено.",
                       "requires": ["подтверждение фактического подхода и сезонной готовности помещения",
                                    "решение оператора, персонал и эксплуатационные ресурсы"],
                       "point": parts["point"], "geometry_precision": parts["binding"],
                       "evaluated_on": today.isoformat()})
    return output


def _ids(actions):
    return tuple(a["id"] for a in actions)


def _cost(actions):
    return sum(a["added_staffed_hours_per_day"] for a in actions)


def count_covered(rows):
    return sum(r["status"] == "conditional_covered" for r in rows)


def _evaluate(travel, config, base, actions, visiting, *, outage=None, geometry=False):
    changed = apply_actions(base, actions, outage=outage)
    sample = config["service_sample"]
    matrix = coverage(travel, sample, changed, sample["primary_limit_minutes"])
    trips = trip_outcomes(travel, config["walking_trips"], visiting, changed, geometry=geometry)
    times = [r["walk_s"] / 60 for r in matrix if r["walk_s"] is not None]
    return {
        "median_walk_minute_among_covered": round(median(times), 2) if times else None,
        "actions": list(_ids(actions)), "added_staffed_hours_per_day": _cost(actions),
        "coverage": matrix, "conditionally_covered": count_covered(matrix),
        "coverage_unknown": sum(row["status"] == "unknown" for row in matrix),
        "trip_count": sum(t["status"] == "conditionally_feasible" for t in trips), "trips": trips,
        "operating_windows": changed,
        "sensitivity": {str(limit): count_covered(coverage(travel, sample, changed, limit))
                        for limit in sample["sensitivity_limit_minutes"]},
    }


def _quality(before, after):
    return (after["conditionally_covered"] - before["conditionally_covered"],
            after["trip_count"] - before["trip_count"])


def _rank(report):
    return (-report["conditionally_covered"], -report["trip_count"],
            report["added_staffed_hours_per_day"], report["actions"])


def _nondominated(rows):
    def objective(x):
        return x["conditionally_covered"], x["trip_count"], -x["added_staffed_hours_per_day"]

    return [r for r in rows if not any(
        all(a >= b for a, b in zip(objective(other), objective(r))) and objective(other) != objective(r)
        for other in rows
    )]


def compare_packages(travel, config, base, actions, visiting):
    """Enumerate all subsets of the configured pilot action pool, not all city interventions."""
    usable = [a for a in actions if a["eligible_for_experiment"] and a["legal_status"] != "blocked"]
    if len(usable) > 8:
        raise ValueError("Pilot allows at most eight actions per scenario run")
    pool = [list(items) for size in range(len(usable) + 1) for items in combinations(usable, size)]
    reports = {tuple(_ids(a)): _evaluate(travel, config, base, a, visiting) for a in pool}
    baseline = reports[()]

    def score(p):
        return _rank(reports[_ids(p)])

    definitions = [
        ("S0", "Без изменений", lambda groups: not groups),
        ("S1", "Продлить работу действующих точек", lambda groups: groups == {"existing"}),
        ("S2", "Восстановить сезонное обслуживание", lambda groups: groups == {"restore_service"}),
        ("S3", "Сочетать продление и сезонное открытие", lambda groups: groups == {"existing", "restore_service"}),
    ]
    scenarios = []
    for code, name, test in definitions:
        candidates = [p for p in pool if test({a["group"] for a in p})]
        if not candidates:
            scenarios.append({"id": code, "name": name, "status": "not_formed",
                              "reason": "no_supported_package_of_this_type"})
            continue
        selected = min(candidates, key=score)
        r = _evaluate(travel, config, base, selected, visiting, geometry=True)
        gain = _quality(baseline, r)
        scenarios.append({"id": code, "name": name, "status": "baseline" if not selected else "conditional_experiment",
                          "coverage_change": gain[0], "trip_change": gain[1], **r})

    def summary(x):
        keys = ("actions", "added_staffed_hours_per_day", "conditionally_covered", "trip_count")
        return {key: x[key] for key in keys}

    budgets = config["budget_staffed_hours"]
    grid = []
    sample = config["service_sample"]
    for budget in budgets:
        candidates = [a for a in pool if _cost(a) <= budget]
        winner = min(candidates, key=score)
        def straight_rank(items):
            result = coverage(travel, sample, apply_actions(base, items),
                              sample["primary_limit_minutes"], straight=True)
            return -count_covered(result), _cost(items), list(_ids(items))

        geodesic = min(candidates, key=straight_rank)
        grid.append({"limit_staffed_hours_per_day": budget, "network": summary(reports[_ids(winner)]),
                     "straight_line_baseline_evaluated_on_network": summary(reports[_ids(geodesic)]),
                     "network_threshold_sensitivity": {
                         str(limit): list(_ids(min(candidates, key=lambda a: (
                             -reports[_ids(a)]["sensitivity"][str(limit)], *_rank(reports[_ids(a)])[1:]
                         ))))
                         for limit in sample["sensitivity_limit_minutes"]
                     }})

    event = None
    if usable:
        budget = budgets[0]
        prior = min((a for a in pool if _cost(a) <= budget), key=score)
        if prior:
            outage = prior[0]["facility"]
            affected = dict(base, **{outage: []})
            frozen = _evaluate(travel, config, affected, prior, visiting, outage=outage)
            available = [a for a in pool if _cost(a) <= budget and all(i["facility"] != outage for i in a)]
            renewed = min((_evaluate(travel, config, affected, a, visiting, outage=outage) for a in available),
                          key=_rank)
            event = {"status": "synthetic", "outage": outage, "budget_staffed_hours_per_day": budget,
                     "frozen_package_effective_actions": [a["id"] for a in prior if a["facility"] != outage],
                     "frozen_retains_original_cost_ceiling": True,
                     "frozen": summary(frozen), "recalculated": summary(renewed),
                     "network_gain_from_recalculation": _quality(frozen, renewed)[0]}

    return {"scenarios": scenarios, "package_count": len(pool),
            "pareto": [summary(r) for r in sorted(_nondominated(reports.values()), key=_rank)],
            "budget_comparison": grid, "controlled_event": event}
