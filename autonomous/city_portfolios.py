"""Conditional intervention portfolios on a source-bound directed city graph."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime
import hashlib
from importlib import import_module
from itertools import combinations
import json
import math
from pathlib import Path
import re
import sys

PORTFOLIO_VERSION = "visitor-portfolios-v2"
SCENARIOS = {"lower_tagged_stairs", "contingency_route"}
CANDIDATE_KINDS = {"museum", "gallery"}
OUTSIDE = {"beyond", "no_path"}
VALID_STATUS = OUTSIDE | {"within", "unknown"}
GUARDS = [
    "Сценарии навигации меняют только рекомендации маршрутов. Они не повышают общий сетевой охват и не улучшают доступность физически.",
    "Вариант питания проверяет условное появление точки продажи еды либо лёгкого питания в существующем объекте OSM. Наличие помещения, готовность оператора, режим, спрос и стоимость не проверены.",
    "Запуск объекта, физическая доступность входа, санитарные и охранные ограничения, разрешения и согласие собственника должны быть проверены до любых решений.",
    "Новой улицы, рейса, маршрута транспорта, строительства, закрытия, наблюдаемого потока или роста туризма расчёт не предполагает.",
    "Набор ориентиров и связи графа фиксированы. Условные привязки OSM не доказывают доступ через фактический вход; смещения не включены в время, как в исходном расчёте."
]


def require(condition, error):
    if not condition:
        raise ValueError(error)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    with Path(path).open(encoding="utf-8") as file:
        return json.load(file)


def statuses(access, meals):
    return ("gap" if access in OUTSIDE or meals in OUTSIDE
            else "good" if access == meals == "within" else "unknown")


def candidate_category(tags):
    if (tags.get("access") in {"private", "no", "customers", "permit", "members", "delivery"}
            or tags.get("foot") in {"private", "no"} or tags.get("locked") == "yes"
            or any(tags.get(k) == "yes" for k in ("disused", "abandoned", "construction"))
            or any(k in tags for k in ("access:conditional", "foot:conditional", "disused:tourism",
                                       "abandoned:tourism", "construction:tourism"))):
        return None
    if tags.get("tourism") in CANDIDATE_KINDS:
        return tags["tourism"]
    if tags.get("tourism") == "information" and tags.get("information") in {"office", "visitor_centre"}:
        return "visitor_information"
    return None


def candidate_sites(poi, city_boundary, attach, graph):
    from shapely.geometry import Point, shape
    geom = shape(city_boundary)
    out, exclusions = [], Counter()
    require(geom.is_valid and not geom.is_empty and geom.geom_type in {"Polygon", "MultiPolygon"},
            "Invalid city boundary geometry")
    for f in sorted(poi["features"], key=lambda x:x["id"]):
        if not f["geometry"] or f["geometry"]["type"] != "Point" or not geom.covers(Point(f["geometry"]["coordinates"])):
            continue
        tags = f["properties"]["tags"]
        if not (tags.get("tourism") in CANDIDATE_KINDS or tags.get("tourism") == "information"):
            continue
        category = candidate_category(tags)
        if not category:
            exclusions["ineligible_tag_or_restricted"] += 1
            continue
        name = tags.get("name:ru") or tags.get("name")
        if not isinstance(name, str) or not any(c.isalpha() for c in name) or re.fullmatch(r"(?:node|way|relation)/\d+", name):
            exclusions["no_named_place"] += 1
            continue
        fit = attach(f)
        node = fit["node_id"]
        if node is None or node not in graph:
            exclusions["no_modeled_attachment"] += 1
            continue
        out.append({
            "id":f["id"], "name":name, "category":category,
            "mapped_point":f["geometry"]["coordinates"], "node_id":node,
            "network_point":list(graph.nodes[node]["coordinate"]),
            "attachment_status":fit["status"], "attachment_offset_m":fit.get("offset_m"),
            "evidence_tags":{k:tags[k] for k in ("tourism","information","name","name:ru","access","wikidata","heritage") if k in tags},
            "operational_state":"unverified", "permit_and_cost":"unknown",
        })
    # Distinct site IDs at the same graph node are equivalent to this model.
    # Keep one named representative while exposing other IDs and names.
    unique = {}
    for c in sorted(out, key=lambda x:(x["attachment_status"] != "mapped_network_node",
                                      x["attachment_offset_m"], x["name"].casefold(), x["id"])):
        if c["node_id"] not in unique:
            unique[c["node_id"]] = c | {"equivalent_at_same_modeled_node":[]}
        else:
            unique[c["node_id"]]["equivalent_at_same_modeled_node"].append({"id":c["id"],"name":c["name"]})
            exclusions["same_modeled_node"] += 1
    return sorted(unique.values(), key=lambda c:c["id"]), dict(exclusions)


def walk_from_many(graph, nodes, reverse=False):
    import networkx as nx
    return nx.multi_source_dijkstra_path_length(graph.reverse(copy=False) if reverse else graph, nodes,
                                                weight="travel_time_s") if nodes else None


def threshold_state(node, distances, threshold):
    if node is None or distances is None:
        return "unknown"
    if node not in distances:
        return "no_path"
    return "within" if distances[node] <= threshold else "beyond"


def reach_metrics(landmarks, extra=()):
    extras = set(extra)
    keys = ("food_within", "food_outside", "food_unknown", "arrival_within",
            "arrival_outside", "arrival_unknown", "both_within", "modeled_gap", "overall_unknown")
    measures = Counter(dict.fromkeys(keys, 0))
    for ident, l in landmarks.items():
        food = "within" if ident in extras else l["food"]
        arrival = l["arrival"]
        measures[("food_within" if food == "within" else "food_unknown" if food == "unknown" else "food_outside")] += 1
        measures[("arrival_within" if arrival == "within" else "arrival_unknown" if arrival == "unknown" else "arrival_outside")] += 1
        measures[{"good":"both_within","gap":"modeled_gap","unknown":"overall_unknown"}[statuses(arrival, food)]] += 1
    require(all(sum(measures[k] for k in group)==len(landmarks) for group in
                (keys[:3],keys[3:6],keys[6:])), "Assessment denominators disagree")
    return dict(measures)


def delta_metrics(before, after):
    return {k:{"before":a,"after":after[k],"delta":after[k]-a} for k,a in before.items()}


def routing_package(scenarios, baseline):
    selected, clashes, encountered = [], [], set()
    for s in scenarios:
        if s.get("kind") not in SCENARIOS:
            continue
        ev = s["evidence"]
        related = ev.get("also_for_modeled_pairs", [])
        pair = (ev["origin"],ev["destination"])
        group = {pair} | {(r["origin"],r["destination"]) for r in related}
        clashing = group & encountered
        if clashing:
            clashes.append({"scenario":s["id"],"overlapping_modeled_pair_count":len(clashing)})
        encountered |= group
        selected.append({k:s[k] for k in ("id","kind","title","metrics")}
                        | {"modeled_pair_count":len(group),"navigation_only":True})
    return {"id":"navigation", "kind":"existing_walk_choices", "status":"route_choices_only" if selected else "none_in_checked_pairs",
            "routing_scenarios":selected, "same_pair_overlaps":clashes, "unique_modeled_pairs_labeled":len(encountered),
            "coverage":delta_metrics(baseline,baseline),
            "guardrail":"Число помеченных пар не является числом посетителей. Никакого изменения сети или общего охвата."}


def affected_population(landmarks, gained):
    records = [landmarks[k] for k in sorted(gained)]
    return {
        "landmark_records":len(records),
        "unique_walking_graph_nodes":len({r["node_id"] for r in records if r["node_id"] is not None}),
        "arrival_status_distribution":{k:sum(r["arrival"]==k for r in records)
                                       for k in ("within","beyond","no_path","unknown")},
        "food_status_distribution":{k:sum(r["food"]==k for r in records)
                                     for k in ("within","beyond","no_path","unknown")},
        "attachment_status_distribution":dict(sorted(Counter(
            r.get("attachment_status") or "unknown" for r in records).items())),
    }


def decision_basis(affected, joint_delta):
    count=affected["landmark_records"]
    if not count:
        return {"decision_status":"no_population_coverage_change",
                "decision_note":"Это изменение навигационной рекомендации, не улучшение общего охвата."}
    if joint_delta > 0:
        return {"decision_status":"conditional_candidate_independent_site_validation",
                "decision_note":"По графу улучшаются оба критерия. До внедрения независимо подтвердить вход и подход, существование и доступность площадки, работу оператора и ограничения; модель не подтверждает реальную работу услуги."}
    if affected["arrival_status_distribution"]["no_path"]==count:
        return {"decision_status":"verify_approaches_and_site_before_any_service_rollout",
                "decision_note":"К затронутым ориентирам нет пути от точек прибытия в исходном графе. Первая мера — проверить реальные подходы, связность сети и доступность площадки; запуск услуги сейчас не рекомендован. Прибавка по питанию — только условный сетевой тест."}
    return {"decision_status":"verify_arrival_and_site_partial_effect_only",
            "decision_note":"Охват по обоим критериям не вырос. До обсуждения услуги проверить связь с точками прибытия и доступность площадки. Это условная проверка питания, а не готовая мера внедрения."}


def portfolios(graph, landmarks, candidates, scenarios, threshold_sec, max_sites=3):
    """For every eligible site, compute all reachable oriented landmarks within the exact cutoff."""
    import networkx as nx
    require(type(max_sites) is int and max_sites >= 1, "Site count must be at least one")
    require(threshold_sec > 0 and math.isfinite(threshold_sec), "Invalid walking threshold")
    baseline = reach_metrics(landmarks)
    route = routing_package(scenarios, baseline)
    rev = graph.reverse(copy=False)
    members = {}
    encoded_candidates = []
    food_basis = any(l["food"] != "unknown" for l in landmarks.values())
    unknown_reason = None
    if not landmarks:
        unknown_reason = "no_fixed_population_in_Osm"
    elif not food_basis:
        unknown_reason = "no_comparable_baseline_food_status"
    for c in candidates:
        node = c["node_id"]
        require(node in graph and c["id"] not in members, "Invalid or duplicate candidate")
        distances = nx.single_source_dijkstra_path_length(rev, node, cutoff=threshold_sec, weight="travel_time_s")
        known_gains = sorted(k for k,l in landmarks.items()
                             if l["food"] in OUTSIDE and l["node_id"] in distances)
        unknown_potential = sorted(k for k,l in landmarks.items()
                                   if l["food"] == "unknown" and l["node_id"] in distances)
        members[c["id"]] = set(known_gains)
        encoded_candidates.append(c | {"newly_reached_known_food_gaps":known_gains,
                                       "unknown_baseline_near_candidate_not_counted":unknown_potential,
                                       "single_site_coverage":delta_metrics(baseline,reach_metrics(landmarks,known_gains))})
    empty = affected_population(landmarks, ())
    route["affected_population"] = empty
    route.update(decision_basis(empty, 0))
    packages = [route]
    positive = sorted(k for k in members if members[k])
    possible = min(max_sites, len(positive))
    # Every site was scored above. Limit only the combinatorial optimization,
    # never the population or individual candidate evaluation.
    budget = 20_000
    considered = 0
    for k in range(1,possible+1):
        considered += math.comb(len(positive),k)
        if considered > budget:
            break
    exact = considered <= budget
    strategy = "exact_enumeration" if exact else "deterministic_marginal_greedy_fallback"
    selected, covered, remaining = [], set(), set(positive)
    ranking = lambda sites, union: (-sum(landmarks[k]["arrival"]=="within" for k in union), -len(union), tuple(sites))
    for k in range(1,possible+1):
        if unknown_reason:
            break
        if exact:
            score, next_sites, next_union = None, None, None
            for site_tuple in combinations(positive,k):
                union = set().union(*(members[x] for x in site_tuple))
                trial = ranking(site_tuple, union)
                if score is None or trial < score:
                    score, next_sites, next_union = trial, list(site_tuple), union
        else:
            candidate = min(remaining,key=lambda ident:ranking([ident],members[ident]-covered))
            remaining.remove(candidate)
            next_sites = [*selected,candidate]
            next_union = covered | members[candidate]
        if ranking([],next_union) >= ranking([],covered):
            break
        gained, lost = next_union-covered, covered-next_union
        selected, covered = next_sites,next_union
        results = reach_metrics(landmarks, covered)
        affected = affected_population(landmarks, covered)
        packages.append({"id":f"service_{k}","kind":"hypothetical_food_service","status":"conditional_not_a_project",
                         "site_ids":list(selected),"newly_reached_known_food_gaps":sorted(covered),
                         "additional_food_gaps_vs_previous_package":sorted(gained),
                         "lost_food_gaps_vs_previous_package":sorted(lost),
                         "sum_individual_food_gains":sum(len(members[x]) for x in selected),
                         "union_food_gains":len(covered),
                         "overlap_duplicate_gain_count":sum(len(members[x]) for x in selected)-len(covered),
                         "coverage":delta_metrics(baseline,results),
                         "affected_population":affected,
                         **decision_basis(affected, results["both_within"]-baseline["both_within"]),
                         "includes_navigation_option":route["id"] if route["routing_scenarios"] else None,
                         "unchanged_graph_and_arrival":True,"availability_cost_and_permits":"unknown"})
    if unknown_reason:
        state = "insufficient_comparable_baseline"
    elif not candidates:
        state = "no_eligible_osm_premises"
    elif len(packages) == 1:
        state = "no_added_known_coverage_at_tested_premises"
    else:
        state = "conditional_packages_available"
    return {"baseline":baseline,"fixed_landmark_count":len(landmarks),"candidate_sites":encoded_candidates,
            "eligible_site_count":len(candidates),"food_portfolio_status":state,"reason":unknown_reason,
            "packages":packages,"site_policy":{
                "site_counts":f"1..{max_sites} if positive marginal gains remain",
                "max_sites_in_package":max_sites,
                "candidate_count_cap":None,
                "method":strategy,
                "optimization_objective":"both-cutoff gain; then food-cutoff gain; then stable OSM IDs",
                "exact_combination_budget":budget,
                "positive_gain_sites":len(positive),
                "global_optimum_claimed":exact and bool(len(packages)>1),
                "optimum_scope":"model only under scenario assumptions and candidate sets; not operational or economic",
                "packages_may_not_be_nested":exact,
                "known_gaps_only":True}}


def fixed_population(graph, baseline_features, threshold):
    role_nodes = {"arrival":set(), "food":set()}
    landmarks = {}
    for feature in baseline_features:
        p = feature["properties"]
        role, node = p.get("role"), p.get("node_id")
        if role in role_nodes and node is not None:
            require(node in graph, f"Source {role} marker points outside rebuilt graph")
            role_nodes[role].add(node)
        if role == "attraction":
            require(p["id"] not in landmarks and (node is None or node in graph), "Invalid landmark identity or attachment")
            require(p["arrival_status"] in VALID_STATUS and p["food_status"] in VALID_STATUS, "Invalid source landmark status")
            landmarks[p["id"]] = {
                "node_id":node, "point":feature["geometry"]["coordinates"],"name":p["name"],
                "arrival":p["arrival_status"], "food":p["food_status"], "attachment_status":p.get("status"),
            }
    access = walk_from_many(graph,role_nodes["arrival"])
    meals = walk_from_many(graph,role_nodes["food"],reverse=True)
    for l in landmarks.values():
        require(threshold_state(l["node_id"],access,threshold)==l["arrival"] and
                threshold_state(l["node_id"],meals,threshold)==l["food"], "Recomputed baseline differs from fixed source markers")
    return landmarks, role_nodes


def diagnose(landmarks, analysis, source_scenarios):
    """Tie exact observed defects to conditioned packages or verification tasks."""
    rows, geometry = [], []
    labels_by_point = {}
    packages = {p["id"]:p for p in analysis["packages"]}
    for p in packages.values():
        p["addresses_diagnosis_ids"] = []
    def localized(id_, kind, label, targets, checks, measures=(), verification=None):
        ids = sorted(targets)
        if not ids:
            return
        rows.append({"id":id_,"kind":kind,"label":label,"baseline_count":len(ids),
                     "denominator":len(landmarks),"affected_osm_ids":ids,
                     "exact_baseline_breakdown":checks,"measure_ids":list(measures),
                     "verification":verification})
        for item in ids:
            labels_by_point.setdefault(item,[]).append(id_)
        for item in measures:
            packages[item]["addresses_diagnosis_ids"].append(id_)
    def where(axis, states):
        return {ident for ident, l in landmarks.items() if l[axis] in states}
    food_gaps = where("food",OUTSIDE)
    arrival_gaps = where("arrival",OUTSIDE)
    food_packages = [p["id"] for p in packages.values() if p["kind"]=="hypothetical_food_service"]
    localized("food_access_gap","modeled_access_gap","Питание: нет пути или превышен порог",
              food_gaps, {"beyond":len(where("food",{"beyond"})), "no_path":len(where("food",{"no_path"}))},
              food_packages, {"action":"Подтвердить действующие точки и входы. Для участков, закрытых условной мерой, проверить помещение, разрешения, оператора и режим.",
                              "completion":"Подтверждённые места с открытым входом и фактическим режимом; повторный расчёт по тому же списку ориентиров."})
    localized("arrival_access_gap","modeled_access_gap","Прибытие: нет пути или превышен порог",
              arrival_gaps, {"beyond":len(where("arrival",{"beyond"})), "no_path":len(where("arrival",{"no_path"}))},
              (), {"action":"Сверить фактические входы, остановки, работающие маршруты и пешеходные связки на отмеченных точках.",
                   "completion":"Подтверждённые посадочные точки, пешеходные связи и фактические режимы; новая трасса или рейс сейчас не предложены."})
    no_path = where("food",{"no_path"}) | where("arrival",{"no_path"})
    localized("unresolved_graph_breaks","field_verification","Нет пути в графе: проверить связность на месте",
              no_path, {"no_path_to_food":len(where("food",{"no_path"})),
                        "no_path_from_arrival":len(where("arrival",{"no_path"}))}, (),
              {"action":"Сверить доступные входы, пересечения, запреты и пропущенные пешеходные рёбра между ориентирами и ближайшими опорными точками.",
               "completion":"Протокол измерений и актуальные рёбра/переходы с направлением и ограничениями; путь пересчитан. Не считать разрыв реальной преградой без подтверждения."})
    unknown = where("food",{"unknown"}) | where("arrival",{"unknown"})
    localized("unknown_input","data_gap","Неизвестный охват: уточнить вход или исходные точки",
              unknown, {"unknown_food":len(where("food",{"unknown"})),
                        "unknown_arrival":len(where("arrival",{"unknown"})),
                        "unattached_landmarks":sum(landmarks[i]["node_id"] is None for i in unknown)}, (),
              {"action":"Зафиксировать координаты доступного входа и пешеходного подключения; проверить, существует ли нужный тип опорной точки.",
               "completion":"Подтверждён этаж/вход, связный узел, тип и режим работы опорной точки. Сравнить повторный прогон без заполнения неизвестных значением ноль."})
    conditionals = {i for i,l in landmarks.items() if l.get("attachment_status")=="conditional_nearby_node"}
    localized("unverified_entrances","field_verification","Условная привязка: фактический подход не проверен",
              conditionals, {"conditionally_attached":len(conditionals)}, (),
              {"action":"На карте отметить доступный вход и подход. В первую очередь проверить затронутые сценариями объекты и привязки через ограждения/барьеры.",
               "completion":"Геометрия подтверждённого подхода и входа плюс наличие препятствий; неподтверждённые смещения не превращать в уличные связи."})
    for s in source_scenarios:
        if s.get("kind") not in SCENARIOS:
            continue
        ev = s["evidence"]
        ident = "route_" + s["id"]
        stair = s["kind"]=="lower_tagged_stairs"
        tested = ev.get("tested_arc")
        changed = s["actions"]["exclude"]
        way_ids = sorted({"way/"+str(x["edge"]["osm_id"]) for x in changed})
        rows.append({"id":ident,"kind":"route_stair_exposure" if stair else "route_single_arc_dependence",
                     "label":s["title"],"baseline_count":1,"denominator":None,
                     "affected_osm_ids":way_ids,"measure_ids":["navigation"],"source_scenario_id":s["id"],
                     "exact_baseline_breakdown":{m["id"]:m["before"] for m in s["metrics"]},
                     "tested_way_id":"way/"+str(tested["osm_id"]) if tested else None,
                     "verification":{"action":"Проверить лестницы, покрытия и доступность проходов на месте. Не трактовать модель как подтверждение закрытия или безбарьерности.",
                                     "completion":"Подтверждены открытые проходы по всей трассе, можно дать корректную навигационную рекомендацию."}})
        packages["navigation"]["addresses_diagnosis_ids"].append(ident)
        for f in s["map"]["features"]:
            if f["properties"]["role"]=="corridor":
                geometry.append(dict(type="Feature",geometry=f["geometry"],
                                     properties={"role":"baseline_route_deficit","diagnosis_ids":[ident],"name":s["title"]}))
    for ident, issues in sorted(labels_by_point.items()):
        marker=landmarks[ident]
        geometry.append(dict(type="Feature",geometry={"type":"Point","coordinates":marker["point"]},
                             properties={"role":"original_deficit_point","id":ident,"name":marker["name"],
                                         "diagnosis_ids":issues,"arrival_status":marker["arrival"],"food_status":marker["food"],
                                         "attachment_status":marker.get("attachment_status")}))
    return rows,{"type":"FeatureCollection","features":geometry}


def load_bound_layers(report, caches, runner):
    key = report["cache_identity"]
    require(isinstance(key,str) and re.fullmatch(r"[a-f0-9]{64}",key) and report["source_run_id"]==key[:32],
            "Unbound city extraction cache")
    slot = next((p/"layers"/key for p in caches if (p/"layers"/key/"manifest.json").is_file()),None)
    require(slot is not None,"No matching network and POI cache; rerun the source instance first")
    manifest = read_json(slot/"manifest.json")
    args = manifest["identity"]
    source = report["sources"]
    require(hashlib.sha256(encoded(args)).hexdigest()==key and
            args["pbf_sha256"]==source["pbf"]["sha256"] and args["osm_timestamp"]==report["as_of"] and
            args["scope"]==report["area_id"] and args["boundary_relation"]==source["boundary"]["osm_id"] and
            args["region_relation"]==source["boundary"]["region_id"], "Unbound extracted boundary or PBF")
    values = {}
    for role in ("network","poi"):
        values[role], seen = runner.read_features(slot/(role+".features"),role)
        require(seen==manifest["layers"][role]==source[role], f"Unexpected {role} layer bytes")
    return values


def check_input_kind(report, pbf_sha, archive_reference, archive_sha):
    kind=report["input_kind"]
    require(kind in {"direct_osm_pbf","archived_osm_pbf"}, "Unsupported PBF input kind")
    freshness = report["freshness"]
    if kind=="direct_osm_pbf":
        require(not archive_reference and not archive_sha and not report.get("archive_replay")
                and freshness["status"]=="fresh", "Live baseline is not an explicitly archived replay")
        return {"input_kind":kind,"freshness":freshness}
    archive=report["archive_replay"]
    pbf=report["sources"]["pbf"]
    require(bool(archive_reference and archive_sha) and
            re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",archive_reference) and
            re.fullmatch(r"[a-f0-9]{64}",archive_sha),
            "Archived runs need explicit --archive-reference UTC and --archive-pbf-sha256")
    require(archive["reference_as_of_utc"]==freshness["reference_as_of_utc"]==archive_reference and
            archive["expected_pbf_sha256"]==pbf["sha256"]==archive_sha==pbf_sha and
            archive["cache_identity"]==report["cache_identity"] and
            archive["implementation_sha256"]==report["methodology"]["code_sha256"] and
            archive["network_io"] is False and pbf["origin"]=="local_pbf" and pbf["source_url"] is None and
            not report["methodology"]["live_sources"] and freshness["live_freshness_checked"] is False
            and freshness["status"]=="archive_replay" and freshness["osm_timestamp"]==report["as_of"],
            "Archived source, implementation, local I/O or reference mismatch")
    archive_dt=datetime.fromisoformat(archive_reference.replace("Z","+00:00"))
    stamp=datetime.fromisoformat(report["as_of"].replace("Z","+00:00"))
    delta=(archive_dt-stamp).total_seconds()
    require(delta>=0 and delta==freshness["age_at_reference_seconds"], "Invalid archived source age / reference date")
    return {"input_kind":kind,"freshness":freshness,"archive_replay":archive}


def run(report_path, caches, pbf, max_sites, runner, spatial, pbf_sha, archive_reference=None, archive_sha=None):
    print(f"portfolio_baseline: {report_path.name}",file=sys.stderr,flush=True)
    raw = Path(report_path).read_bytes()
    report = json.loads(raw)
    require(report["stage"]=="spatial_city_assessment" and report["schema_version"]==3,
            "Requires source-bound V3 result")
    input_kind=check_input_kind(report,pbf_sha,archive_reference,archive_sha)
    require(report["sources"]["pbf"]["sha256"]==pbf_sha and
            report["as_of"]==runner.pbf_header(pbf) and
            report["sources"]["boundary"]["pbf_sha256"]==pbf_sha and
            report["as_of"]==report["sources"]["pbf"]["osm_timestamp"], "Unexpected PBF bytes or timestamp")
    protocol, components = runner.implementation_fingerprint()
    require(report["methodology"]["code_sha256"]==protocol and report["methodology"]["code_components"]==components,
            "Checkout does not match the baseline geometry and classification implementation")
    layer = load_bound_layers(report,caches,runner)
    walking = import_module("src.analysis.walking_network")
    pipeline = import_module("src.pipeline.walking_accessibility")
    coords, ways = walking.way_records(layer["network"])
    graph, quality = walking.build_graph(coords,ways,pipeline._node_tags(pbf,coords))
    require(quality==report["graph_quality"], "Reconstructed graph invariants differ from baseline")
    ds = report["city_development"]
    th = ds["thresholds"]
    threshold_sec = th["minutes"]*60
    require(th["speed_m_s"]==walking.SPEED_M_S and th["snap_m"]==walking.SNAP_LIMIT_M, "Baseline weight policy differs")
    base = ds["map"]["features"]
    regions = [f["geometry"] for f in base if f["properties"].get("role")=="boundary"]
    require(len(regions)==1 and hashlib.sha256(encoded(regions[0])).hexdigest()==report["sources"]["boundary"]["sha256"],
            "Map boundary differs from baseline source")
    require(report["sources"]["network"]["sha256"]==ds["network_diagnostics"]["source_snapshot"], "Network provenance differs")
    landmarks, role_nodes = fixed_population(graph,base,threshold_sec)
    s0 = reach_metrics(landmarks)
    require(report["city_development"]["point_assessment"]=={"good":s0["both_within"],"gap":s0["modeled_gap"],
                                                            "unknown":s0["overall_unknown"]}, "Landmark states do not match city summary")
    print(f"portfolio_candidates: {report['city']}",file=sys.stderr,flush=True)
    candidates, exclusions = candidate_sites(layer["poi"],regions[0],spatial._attach_fallback(walking,graph,coords),graph)
    analysis = portfolios(graph,landmarks,candidates,ds["scenarios"],threshold_sec,max_sites)
    diagnostics, diagnosis_map = diagnose(landmarks,analysis,ds["scenarios"])
    geo_sites = [dict(type="Feature",geometry={"type":"Point","coordinates":c["mapped_point"]},
                      properties={k:c[k] for k in ("id","name","category","attachment_status")})
                 for c in candidates]
    geo_gains = {}
    for feat_id in sorted({i for c in analysis["candidate_sites"] for i in c["newly_reached_known_food_gaps"]}):
        f=landmarks[feat_id]
        geo_gains[feat_id] = dict(type="Feature",geometry={"type":"Point","coordinates":f["point"]},
                                  properties={"id":feat_id,"name":f["name"],"baseline_arrival":f["arrival"],"baseline_food":f["food"]})
    return dict(schema_version=1, method_id=PORTFOLIO_VERSION, source_run_id=report["source_run_id"],
                source_report_sha256=hashlib.sha256(raw).hexdigest(),
                source_code_sha256=protocol, portfolio_code_sha256=digest(Path(__file__)),
                city=report["city"],area_id=report["area_id"], as_of=report["as_of"],
                network_sha256=report["sources"]["network"]["sha256"], pbf_sha256=pbf_sha,
                status="conditional_not_recommendation", candidate_exclusions=exclusions,
                modeled_arrival_nodes=len(role_nodes["arrival"]), modeled_food_nodes=len(role_nodes["food"]),
                fixed_landmark_ids=sorted(landmarks), threshold_minutes=th["minutes"],
                permissions_cost_demand_and_hours="unknown", transit_services_modeled=False,
                map={"type":"FeatureCollection","features":geo_sites+list(geo_gains.values())},
                diagnostics=diagnostics, diagnosis_map=diagnosis_map,
                diagnostic_overlaps_not_additive=True,
                limits=GUARDS, attribution="© OpenStreetMap contributors (ODbL)", **input_kind, **analysis)


def main(argv=None):
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("reports",type=Path,nargs="+")
    cli.add_argument("--repo",type=Path,required=True,help="Exact source checkout used for V3 reports")
    cli.add_argument("--cache",type=Path,action="append",required=True)
    cli.add_argument("--pbf",type=Path,required=True)
    cli.add_argument("--archive-reference", help="Explicit fixed UTC historical reference, e.g. 2026-12-19T00:00:00Z")
    cli.add_argument("--archive-pbf-sha256", help="Expected SHA-256 of archive PBF, checked independently")
    cli.add_argument("--max-sites",type=int,default=3)
    cli.add_argument("--output-dir",type=Path,required=True)
    opts=cli.parse_args(argv)
    try:
        require(type(opts.max_sites) is int and opts.max_sites>=1,"Positive site count required")
        pbf=opts.pbf.resolve(strict=True)
        repo=opts.repo.resolve(strict=True)
        sys.path.insert(0,str(repo/"autonomous"))
        spatial=import_module("spatial_city_run")
        spatial.bound_repository(repo)
        runner=import_module("live_pbf_city")
        opts.output_dir.mkdir(parents=True,exist_ok=True)
        inputs = [(p,opts.output_dir/(p.stem+".portfolios.json")) for p in opts.reports]
        require(len({o for _,o in inputs})==len(inputs) and not any(o.exists() for _,o in inputs),"Outputs must have unique new names")
        token=(pbf.stat().st_size,pbf.stat().st_mtime_ns,pbf.stat().st_ino)
        pbf_sha=digest(pbf)
        passed=0
        for path,out in inputs:
            try:
                result=run(path,opts.cache,pbf,opts.max_sites,runner,spatial,pbf_sha,opts.archive_reference,opts.archive_pbf_sha256)
                require(token==(pbf.stat().st_size,pbf.stat().st_mtime_ns,pbf.stat().st_ino),"PBF modified during read")
                require(runner.implementation_fingerprint()[0]==result["source_code_sha256"],"Source changed during read")
                spatial._emit(result,out)
                passed+=1
                print(f"portfolio_complete: {result['city']} ({result['food_portfolio_status']})",file=sys.stderr,flush=True)
            except Exception as e:
                print(f"{path}: {e}",file=sys.stderr,flush=True)
        return 0 if passed==len(inputs) else 2
    except Exception as exc:
        print(str(exc),file=sys.stderr,flush=True)
        return 2


if __name__=="__main__":
    sys.exit(main())
