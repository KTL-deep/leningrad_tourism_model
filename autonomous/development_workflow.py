"""Offline scenario comparison over a verified regional workflow result."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import city_portfolios as portfolio
import live_pbf_city as runner
import regional_workflow as regional
from development.itinerary import RouteCache, compare, edge_id
from development.protocol import Profile, VERSION
from development.operating_conditions import validate as validate_operating_conditions

REPO = Path(__file__).resolve().parents[1]
if "src" not in sys.modules:
    sys.path.insert(0, str(REPO))
from src.analysis import walking_network as walking
from src.pipeline import walking_accessibility as pipeline


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return sha256(regional.canon(value)).hexdigest()


def checked(root, manifest, relative):
    require(isinstance(relative, str) and relative and not Path(relative).is_absolute(), "Invalid artifact path")
    path = (root / relative).resolve(strict=True)
    require(path.is_relative_to(root) and path.is_file(), "Artifact escapes the base run")
    require(manifest["artifacts"].get(relative) == regional.proof(path), f"Invalid artifact: {relative}")
    return regional.read(path)[0]


def verify_manifest(root):
    d, _ = regional.read(root / "run-manifest.json")
    claimed = d.get("run_id")
    original = {k: v for k, v in d.items() if k != "run_id"}
    require(d.get("schema") == "regional-workflow-manifest-v1" and digest(original)[:32] == claimed,
            "Base run ID does not match its manifest")
    require(d.get("pbf_bytes_verified") is True and d.get("ai_runtime") is False,
            "An independently checked, non-AI base run is required")
    require(isinstance(d.get("cities"), list) and d["cities"] and
            len({r.get("city") for r in d["cities"]}) == len(d["cities"]), "Invalid base cohort")
    return d


def place(point, tags, role):
    p = point["properties"]
    return {"id": p["id"], "name": p.get("name") or p["id"], "node": p["node_id"],
            "xy": point["geometry"]["coordinates"], "role": role, "hours": tags.get("opening_hours"),
            "attachment": p.get("status"), "conditional": False}


def pick(points, tags, node, role, name):
    choices = [f for f in points if f["properties"].get("node_id") == node
               and f["properties"].get("role") == role]
    if not choices:
        return None
    def score(f):
        p = f["properties"]
        t = tags.get(p["id"], {})
        labels = [str(x).casefold() for x in (t.get("name:ru"), t.get("name"), p.get("name")) if x]
        matched = any(x in (name or "").casefold() for x in labels)
        return (not matched, not bool(t.get("opening_hours")), p["id"])
    f = min(choices, key=score)
    result = place(f, tags.get(f["properties"]["id"], {}), role)
    result["network_label"] = name
    result["same_node_candidates"] = len(choices)
    return result


def anchor_case(doc, graph, points, tags):
    scenarios = doc["city_development"]["scenarios"]
    chosen = next((s for s in scenarios if s.get("kind") == "contingency_route"), None)
    if chosen is None:
        chosen = next((s for s in scenarios if {"origin","destination"} <= s.get("evidence", {}).keys()), None)
    if chosen is None:
        return None, None, None, None
    e = chosen["evidence"]
    start = pick(points, tags, e["origin"], "arrival", e.get("origin_name"))
    stop = pick(points, tags, e["destination"], "attraction", e.get("destination_name"))
    closed = edge_id(e.get("tested_arc"))
    require(closed is None or graph.has_edge(*closed), "Tested directed arc differs from the verified graph")
    return start, stop, closed, chosen.get("id")


def select_new(p, graph):
    plan = next((x for x in p["packages"] if x.get("kind") == "hypothetical_food_service"
                 and len(x.get("site_ids", [])) == 1), None)
    if plan is None:
        return None, None
    site = next((s for s in p["candidate_sites"] if s["id"] == plan["site_ids"][0]), None)
    require(site and site["node_id"] in graph, "Unbound hypothetical site")
    return {"id": site["id"], "name": site["name"], "node": site["node_id"], "xy": site["mapped_point"],
            "role": "hypothetical_food", "hours": None, "attachment": site["attachment_status"],
            "conditional": True}, plan


def road_context(d, slug):
    rows = (d or {}).get("regional_road_network", {})
    gate = next((x for x in rows.get("gateways", []) if x.get("city") == slug), None)
    return {"interpretation": "physical_car_graph_only_not_a_passenger_service",
            "source": (d or {}).get("as_of"), "gateway_proxy": gate,
            "outbound_modeled_pairs": [
                {k:x.get(k) for k in ("destination","status","distance_m")}
                for x in rows.get("pairs", []) if x["origin"] == slug],
            "passenger_connections": "not_established_in_this_experiment", "tourist_flow": "not_modeled"}


def node_roles(points, layer_tags, start, stop):
    """Separate tagged composition from interpretation and retain evidence IDs."""
    pools = {n: [] for n in ("heritage_culture","outdoor_landscape","other_attractions")}
    for x in points:
        props = x["properties"]
        if props.get("role") != "attraction":
            continue
        tags = layer_tags.get(props["id"],{})
        if tags.get("tourism") in {"museum","gallery"} or any(
                tags.get(k) and tags[k] not in {"no","disused"} for k in ("historic","heritage")):
            kind = "heritage_culture"
        elif (tags.get("leisure") in {"park","nature_reserve","garden"} or "natural" in tags
              or tags.get("tourism") in {"viewpoint","picnic_site"}):
            kind = "outdoor_landscape"
        else:
            kind = "other_attractions"
        pools[kind].append(props["id"])
    vals = {g: {"record_count":len(v),"sample_evidence_ids":sorted(v)[:5]} for g,v in pools.items()}
    ranked = sorted(vals, key=lambda g:(-vals[g]["record_count"],g))
    lead = ranked[0]
    if lead == "other_attractions" or not vals[lead]["record_count"] or vals[lead]["record_count"] == vals[ranked[1]]["record_count"]:
        lead = None
    tags = layer_tags.get(start["id"],{}) if start else {}
    if tags.get("railway") in {"station","halt"}:
        mode = "rail_point_osm"
    else:
        mode = {"ferry_terminal":"ferry_point_osm","bus_station":"bus_point_osm"}.get(tags.get("amenity"),
                                                                  "unverified_arrival_type")
    return {"composition":vals,"predominance_hypothesis":lead,"arrival_gate_type":mode,
            "arrival_gate_evidence":start["id"] if start else None,
            "profile_site_evidence":stop["id"] if stop else None,
            "status":"tagged_composition_not_verified_function",
            "limits":"Counts are OSM records, not visits, catchments, a measured role or an activity timetable."}


def effects(matrix):
    def metric(a,b,key):
        isnum=lambda x:type(x) in (int,float)
        return round(b[key]-a[key],3) if isnum(a.get(key)) and isnum(b.get(key)) else None
    output = {}
    for package in ("S1","S2","S3"):
        output[package] = {}
        for mode in ("normal","incident"):
            original, option = matrix["S0"][mode], matrix[package][mode]
            control = matrix["simple_adaptive_control"][mode]
            output[package][mode] = {
                "baseline_status":original["status"],"package_status":option["status"],
                "walking_seconds_delta":metric(original,option,"walk_seconds"),
                "whole_trip_seconds_delta":metric(original,option,"total_seconds"),
                "adaptive_control_matches":option==control,
                "uses_additional_site":bool(option.get("uses_hypothetical_service")),
            }
    return output


def package_cards(new, plan, closed):
    return {
        "S0": {"title": "Без новой меры: исходный план", "phase": 0, "scope": "reference",
               "actions": [], "conditions": []},
        "S1": {"title": "Резервная пешеходная связь и навигация", "phase": 1,
               "scope": "operations_on_existing_network", "applicability": bool(closed),
               "actions": ["Обследовать проходы и обозначить резервное направление",
                           "Разместить указатели только после согласования доступных и безопасных участков"],
               "conditions": ["входы и законность прохода", "владелец и содержание указателей"],
               "owner_proposed": "владелец улицы или территории и администрация; не согласовано",
               "cost": "unknown", "spatial_reference": closed},
        "S2": {"title": "Условная точка питания", "phase": 2, "scope": "candidate_service",
               "applicability": bool(new), "site": new, "coverage_basis": plan.get("id") if plan else None,
               "actions": ["Проверить существующую площадку; рассмотреть договор с оператором, если допустимо"],
               "conditions": ["права, разрешённость, требования к эксплуатации", "оператор, режим и затраты"],
               "owner_proposed": "владелец площадки и оператор; не согласовано", "cost": "unknown"},
        "S3": {"title": "Сочетание резервной связи и точки питания", "phase": 3,
               "scope": "conditional_joint_package", "applicability": bool(new and closed),
               "requires": ["S1", "S2"], "cost": "unknown",
               "conditions": ["совместная проверка поездки", "независимое выполнение условий обеих мер"]},
    }


def output_city(doc, p, psha, road, cache, source, dated=None):
    layers = portfolio.load_bound_layers(doc, cache, runner)
    coords, ways = walking.way_records(layers["network"])
    graph, quality = walking.build_graph(coords, ways, pipeline._node_tags(source, coords))
    require(quality == doc["graph_quality"], "Walkable graph invariants differ from the frozen run")
    base = doc["city_development"]
    points = [f for f in base["map"]["features"] if f["geometry"]["type"] == "Point"]
    tags = {f["id"]: f["properties"].get("tags", {}) for f in layers["poi"]["features"]}
    start, stop, closed, sid = anchor_case(doc, graph, points, tags)
    meals = [place(f, tags.get(f["properties"]["id"], {}), "food")
             for f in points if f["properties"].get("role") == "food" and f["properties"].get("node_id") in graph]
    dated = dated or {}
    for q in [*meals, *([stop] if stop else [])]:
        if (row := dated.get((doc["city"],q["role"],q["id"]))) is not None:
            q["dated_conditions"] = row
    used_operating = [f for f in [*meals,*([stop] if stop else [])] if "dated_conditions" in f]
    base_minutes = Profile()
    site, plan = select_new(p, graph)
    router = RouteCache(graph)
    matrix = compare(graph, start, stop, meals, site, closed, base_minutes, router=router)
    def compact(row):
        return {"status":row["status"],"seconds":row.get("total_seconds")}
    sensitivity = {}
    for limit in (180, 300):
        alternative = compare(graph, start, stop, meals, site, closed, replace(base_minutes, limit_min=limit), router=router)
        sensitivity[str(limit)] = {k:{mode: compact(v) for mode,v in m.items()} for k,m in alternative.items()}
    speed_sensitivity = {}
    original_seconds = [(edge,edge["travel_time_s"]) for _,_,_,edge in graph.edges(keys=True,data=True)]
    try:
        for speed in (1.0,1.5):
            for edge,seconds in original_seconds:
                edge["travel_time_s"] = seconds * walking.SPEED_M_S / speed
            v = compare(graph,start,stop,meals,site,closed,base_minutes)
            speed_sensitivity[str(speed)] = {k:{mode: compact(entry) for mode,entry in result.items()}
                                             for k,result in v.items()}
    finally:
        for edge,seconds in original_seconds:
            edge["travel_time_s"] = seconds
    bound_anchors = [q for q in (start,stop) if q]
    passport = {
        "city": doc["city"], "boundary": doc["boundary"]["geometry"],
        "function_hypothesis": "прибыть в городской узел, посетить местный ориентир, воспользоваться сервисом и вернуться",
        "function_not_independently_verified": True,
        "role_evidence":node_roles(points,tags,start,stop),
        "boundary_role": "OSM city contour, not municipal authority or measured catchment",
        "network_context_radius_m": doc["methodology"]["surrounding_m"],
        "observed_points": {k:v for k,v in base["osm_inventory"].items()},
        "diagnosis": base["point_assessment"], "preset_anchors": [anchor_report(i) for i in bound_anchors],
        "proposed_link_context": road, "osm_food_points_bound_to_graph": len(meals),
        "uncertainty": ["фактическое прибытие и рейс не подтверждены",
                        "не проверены входы, сезонность, пользование сервисом и спрос",
                        "намеренный модельный отказ не означает перекрытие"],
    }
    basis = doc["sources"]["pbf"]
    return {"schema": VERSION, "source_report_sha256": psha, "source_pbf_sha256": basis["sha256"],
            "source_run_id": doc["source_run_id"], "osm_as_of": doc["as_of"], "profile": asdict(base_minutes),
            "passport": passport, "base_case_selection": "first ranked named V3 case, reserve case preferred before reviewing new model outcomes",
            "source_case_id": sid, "dated_operating_conditions_applied": [
                {"id":q["id"], "role":q["role"], "source":q["dated_conditions"]["source"],
                 "service_date":q["dated_conditions"]["service_date"]}
                for q in used_operating], "model_incident": closed,
            "model_incident_line": [list(graph.nodes[node]["coordinate"]) for node in closed[:2]] if closed else None,
            "packages": package_cards(site, plan, closed),
            "comparison": matrix, "effects": effects(matrix), "duration_sensitivity": sensitivity,
            "uniform_walking_speed_sensitivity_m_s": speed_sensitivity,
            "limits": {"observed_passenger_movements":"not_measured", "spatial_role":"working_hypothesis",
                       "engineering_and_investment_decision":"not_supported_by_this_report",
                       "non_transferable_calibration":"no fitted thresholds"}}


def anchor_report(p):
    return {k:v for k,v in p.items() if k != "hours"} | {"hours_tag":p.get("hours")}


def field_plan(report):
    checks = []
    passport = report["passport"]
    for a in passport["preset_anchors"]:
        checks.append({"id": "entrance:" + a["id"], "target": "entrance_or_boarding", "reference": a["id"],
                       "point": a["xy"], "what": "location, actual access/entry, restrictions, documented time window"})
    if site := report["packages"]["S2"]["site"]:
        checks.append({"id": "site:" + site["id"], "target": "conditional_service", "reference": site["id"],
                       "point": site["xy"], "what": "use permission, operator or refusal, access, cost/source and hours"})
    for key in ("S0","S1","S2","S3"):
        for state,row in report["comparison"][key].items():
            if row["legs"] and row["status"] != "fixed_route_interrupted":
                checks.append({"id":f"{key}:{state}", "target":"directed_full_walk", "direction":"start_to_attraction_to_meal_to_return",
                               "route_sha256":digest([x["line"] for x in row["legs"]]),
                               "expected_walking_seconds":row["walk_seconds"],
                               "what":"direction, full walking geometry (not visits/wait), actual time and restrictions"})
    return {"schema": VERSION, "city":passport["city"], "bound_development_report":digest(report),
            "observations_status":"not_supplied", "observation_requirements":["date and timezone", "independent evidence_ref",
               "observed full walking seconds excluding stops, or documented qualitative finding", "route_sha256 for a walk"],
            "checks":checks}


def build(root, cache, pbf, out, selection=None, operating=None):
    root, pbf = root.resolve(strict=True), pbf.resolve(strict=True)
    require(out.parent.is_dir() and not out.exists() and not out.is_symlink(), "Use a fresh output directory")
    m = verify_manifest(root)
    pbf_proof = regional.proof(pbf)
    common = m["common"]["pbf"]
    require(all(Path(mod.__file__).resolve().is_relative_to(REPO) for mod in (walking, pipeline)),
            "Graph modules are imported from a different checkout")
    method, components = runner.implementation_fingerprint()
    require(method == m["common"]["methodology"]["code_sha256"] and
            components == m["common"]["methodology"]["code_components"], "Model implementation differs from the frozen run")
    require(pbf_proof == {k:common[k] for k in ("sha256","size")} and runner.pbf_header(pbf) == common["osm_timestamp"],
            "Local PBF differs from frozen source")
    known = {r["city"] for r in m["cities"]}
    selection = selection or [r["city"] for r in m["cities"]]
    require(len(selection)==len(set(selection)) and set(selection)<=known, "Select a city from the verified run once")
    requested = set(selection)
    dated = None
    operating_proof = None
    if operating is not None:
        public, body = regional.read(operating)
        dated = validate_operating_conditions(public,requested)
        local_day=datetime.fromisoformat(common["osm_timestamp"].replace("Z","+00:00")).astimezone(
            timezone(timedelta(hours=3))).date()
        require(date.fromisoformat(public["service_date"])>=local_day,
                "The modeled trip date cannot predate the local date of the map snapshot")
        operating_proof = {"sha256":sha256(body).hexdigest(),"date":public["service_date"],
                           "date_is_separate_from_osm_snapshot":True,"booking_transactions":"never_performed"}
    road_path = "regional-road-network.json"
    road = checked(root, m, road_path) if road_path in m["artifacts"] else None
    if road:
        require(road["sources"]["pbf_sha256"]==common["sha256"] and
                road["sources"]["city_input_sha256"] == {regional.CITY_IDS[r["city"]]:r["source_report_sha256"]
                                                          for r in m["cities"] if "report" in r}, "Unbound road report")
    items, missing = [], []
    sources = {"workflow":Path(__file__),
               **{x.name:x for pattern in ("*.py","*.html")
                  for x in Path(__file__).with_name("development").glob(pattern)}}
    fingerprint = {key:regional.proof(path)["sha256"] for key,path in sources.items()}
    from development.presentation import render
    with TemporaryDirectory(prefix=".development-", dir=out.parent) as temp:
        stage = Path(temp)/"bundle"
        stage.mkdir()
        for row in m["cities"]:
            city = row["city"]
            if city not in requested:
                continue
            if not row.get("report") or not row.get("portfolio"):
                missing.append({"city":city, "reason":"no_verified_city_report_or_portfolio"})
                continue
            doc = checked(root, m, row["report"])
            pp = checked(root, m, row["portfolio"]["path"])
            require(doc["city"]==city and regional.signature(doc)==m["common"],
                    "City and regional source basis differ")
            regional.verify_portfolio(pp, row, m["common"])
            require(row["source_report_sha256"] == m["artifacts"][row["report"]]["sha256"], "Unexpected city report binding")
            slug = regional.CITY_IDS.get(city, "")
            require(slug, "Missing study city identifier")
            r = output_city(doc, pp, row["source_report_sha256"], road_context(road, slug), cache, pbf, dated)
            regional.emit(stage/(slug+".json"), r)
            regional.emit(stage/(slug+"-field-plan.json"), field_plan(r))
            items.append(r)
        require(regional.proof(pbf)==pbf_proof, "PBF changed during scenario evaluation")
        if operating_proof is not None:
            used={(r["passport"]["city"],x["role"],x["id"])
                  for r in items for x in r["dated_operating_conditions_applied"]}
            operating_proof["unused_place_records"]=[
                {"city":city,"role":role,"osm_id":ref} for city,role,ref in sorted(set(dated)-used)]
        require(all(regional.proof(path)["sha256"]==fingerprint[key] for key,path in sources.items()),
                "Development source changed during scenario evaluation")
        if items:
            (stage/"index.html").write_text(render(items, missing),encoding="utf-8")
        manifest = {"schema": VERSION, "base_run_id":m["run_id"], "source":common, "cities":[i["passport"]["city"] for i in items],
                    "missing": missing, "independent_validation":"not_supplied",
                    "dated_operating_conditions":operating_proof,
                    "code_sha256":fingerprint,
                    "artifacts":{p.name:regional.proof(p) for p in sorted(stage.iterdir())}}
        manifest["run_id"] = digest(manifest)[:32]
        regional.emit(stage/"development-manifest.json", manifest)
        require(not out.exists() and not out.is_symlink(), "Output changed while running")
        stage.rename(out)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--cache", required=True, action="append", type=Path)
    parser.add_argument("--pbf", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--city", action="append")
    parser.add_argument("--operating-conditions", type=Path,
                        help="Optional offline source record explicitly valid for one local day")
    args = parser.parse_args()
    try:
        result = build(args.run,args.cache,args.pbf,args.out,args.city,args.operating_conditions)
    except (OSError,ValueError,TypeError,KeyError) as err:
        parser.exit(2, f"Development workflow rejected: {err}\n")
    print(regional.canon({k:result[k] for k in ("run_id","cities","missing","independent_validation")}).decode())
    return 2 if result["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
