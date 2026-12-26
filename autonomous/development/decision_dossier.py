"""Deterministic comparisons for a fixed snapshot. No HTTP, demand, or observed operations."""
from collections import Counter
from itertools import combinations
from math import comb, isfinite
import hashlib
import json

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def need(value, message):
    if not value:
        raise ValueError(message)

def controls(members, arrival_good, budget=3, cap=20000):
    """Compare same k on a fixed pool. Empty candidates cannot improve the union."""
    need(all(isinstance(key,str) and isinstance(v,set) for key,v in members.items()),"Invalid site gain sets")
    sites=sorted(members)
    ranks=sorted(sites,key=lambda x:(-len(members[x]&arrival_good),-len(members[x]),x))
    def score(ids):
        u=set().union(*(members[x] for x in ids))
        return len(u&arrival_good),len(u),u
    rows=[]
    for k in range(1,min(budget,len(sites))+1):
        possible=comb(len(sites),k); top=ranks[:k]
        top_b,top_f,_=score(top)
        base={"k":k,"candidate_count":len(sites),"possible_sets":possible,"independent_site_ids":top,
              "independent_both_delta":top_b,"independent_food_delta":top_f}
        if possible>cap:
            rows.append(base|{"status":"not_enumerated_search_cap","distinct_unions":None,
                              "joint_site_ids":None,"joint_both_delta":None,"joint_food_delta":None})
            continue
        best=None; classes=set()
        for ids in combinations(sites,k):
            b,f,union=score(ids); key=(-b,-f,ids)
            classes.add(frozenset(union))
            if best is None or key<best:
                best=key
        b,f=-best[0],-best[1]
        rows.append(base|{"status":"exact","distinct_unions":len(classes),
                 "joint_site_ids":list(best[2]),"joint_both_delta":b,"joint_food_delta":f,
                 "joint_minus_independent_both":b-top_b,"joint_minus_independent_food":f-top_f,
                 "same_resource":"number_of_conditional_sites_not_money"})
    return rows

def sensitivity(points):
    """Local accessibility, not tourist flow. Do not silently classify rounded boundary cases."""
    results=[]
    for threshold in (10,15,20):
        counts=Counter()
        for p in points:
            def within(axis):
                state=p.get(axis+"_status")
                if state=="no_path": return False
                if state not in ("within","beyond"): return None
                if threshold==15: return state=="within"
                m=p.get(axis+"_minutes")
                if not isinstance(m,(int,float)) or not isfinite(m) or abs(m-threshold)<=0.0005: return None
                return m<threshold
            a,b=within("arrival"),within("food")
            counts["gap" if False in (a,b) else "both" if a is True and b is True else "unknown"]+=1
        results.append({"minutes":threshold,"all":len(points),"both":counts["both"],"gap":counts["gap"],
                        "unknown":counts["unknown"],"boundary_policy":"15=stored_status; at other thresholds ±0.0005 minutes unknown"})
    return results

def timed_chain(case,profile, *, attraction_start=None):
    """One explicit, hypothetical reserved opening for B only. Never infer a new C window."""
    legs=case.get("legs",[])
    if len(legs)!=3 or case.get("status")=="fixed_route_interrupted":
        return {"result":"no_complete_directed_chain","total_seconds":None,"confirmed":False}
    durations=[leg.get("walk_seconds") for leg in legs]
    if any(not isinstance(t,(int,float)) or not isfinite(t) or t<0 for t in durations):
        return {"result":"unknown_travel_time","total_seconds":None,"confirmed":False}
    if attraction_start is None:
        return {"result":case["status"],"spatial_chain":True,"attraction_window":case.get("attraction_window"),
                "meal_window":case.get("meal_window"),"total_seconds":case.get("total_seconds"),
                "minimum_seconds":case.get("structural_min_seconds"), "confirmed":False}
    start=profile["start_min"]*60; enact=start+attraction_start
    arrival=start+durations[0]; slot_start=max(arrival,enact)
    # This is a fixed scheduled session, not a free-entry opening window.
    if arrival>enact:
        return {"result":"misses_hypothetical_session","arrives_seconds":arrival,"session_seconds":enact,"total_seconds":None,"confirmed":False}
    finish_b=slot_start+profile["visit_min"]*60; arrive_c=finish_b+durations[1]
    min_return=arrive_c+profile["meal_min"]*60+durations[2]
    previous=case.get("schedule_seconds_from_local_midnight") or {}
    same_meal_slot=(previous.get("start_meal") is not None and arrive_c<=previous["start_meal"]
                    and case.get("meal_window") in ("osm_declared_window","dated_source_window"))
    finish=(previous["finish_meal"]+durations[2]) if same_meal_slot else min_return
    result=("exceeds_budget_even_without_further_waits" if finish-start>profile["limit_min"]*60
            else "fits_hypothetical_session_and_known_meal_window" if same_meal_slot
            else "spatially_fits_meal_window_unknown")
    return {"result":result,"spatial_chain":True,"attraction_window":"conditional_session_not_confirmed",
            "meal_window":case.get("meal_window") if same_meal_slot else "not_established_for_changed_time",
            "arrival_at_B":round(arrival,3),"session_at_B":round(enact,3),"arrival_at_C":round(arrive_c,3),
            "minimum_seconds":round(min_return-start,3),"total_seconds":round(finish-start,3) if same_meal_slot else None,
            "confirmed":False}

def dossier(city,portfolio,trip):
    name=city["city"]
    need(name==portfolio["city"]==trip["passport"]["city"],"Mixed city in dossier")
    pts=[f["properties"] for f in city["city_development"]["map"]["features"]
         if f.get("properties",{}).get("role")=="attraction"]
    need(len(pts)==len({p["id"] for p in pts})==portfolio["fixed_landmark_count"],"Different denominators")
    population=set(portfolio["fixed_landmark_ids"]);need(population=={p["id"] for p in pts},"Changed cohort IDs")
    arrival={p["id"] for p in pts if p["arrival_status"]=="within"}
    sites={c["id"]:set(c["newly_reached_known_food_gaps"]) for c in portfolio["candidate_sites"]}
    need(all(g<=population for g in sites.values()),"Candidate gains outside fixed city")
    cases=trip["comparison"]; normal=cases["S0"]["normal"];profile=trip["profile"]
    cards=[]; transitions=[]
    for key in ("S0","S1","S2","S3"):
        package=trip["packages"][key];source=package.get("coverage_basis")
        if key=="S3":source=trip["packages"]["S2"].get("coverage_basis")
        cov=next((x["coverage"] for x in portfolio["packages"] if x["id"]==source),None)
        available=package.get("applicability",True)
        if key=="S0" or (key=="S1" and available):
            before=after=portfolio["baseline"]["both_within"];arrival_delta=food_delta=0
        elif available and cov is not None:
            both=cov["both_within"];before,after=both["before"],both["after"]
            arrival_delta=cov["arrival_within"]["delta"];food_delta=cov["food_within"]["delta"]
        else:
            before=portfolio["baseline"]["both_within"];after=arrival_delta=food_delta=None
        cards.append({"id":key,"title":package["title"],"location":(package.get("site") or {}).get("id"),
                      "applicability":available,"actions":package.get("actions",[]),"conditions":package.get("conditions",[]),
                      "owner_proposed":package.get("owner_proposed"),"cost":None,"all_landmarks":len(pts),
                      "both_before":before,"both_after":after,"joint_delta":after-before if after is not None else None,
                      "food_delta":food_delta,"arrival_delta":arrival_delta,"observed_effect":None,
                      "trip_status":cases[key]["normal"]["status"],"uses_site":cases[key]["normal"].get("uses_hypothetical_service")})
        for mode, value in cases[key].items():
            control=cases["simple_adaptive_control"][mode]
            transitions.append({"scenario":key,"mode":mode,"status":value["status"],"control_status":control["status"],
                               "control_walk_seconds":control.get("walk_seconds"),"walk_seconds":value.get("walk_seconds"),
                               "total_seconds":value.get("total_seconds"),"uses_site":value.get("uses_hypothetical_service"),
                               "confirmed_trip":False,"compare_same_case":trip.get("source_case_id")})
    for card in cards:
        k=card["id"];ref=trip["packages"]["S1"].get("spatial_reference")
        card["spatial_reference"]={"route_edge":ref if k in ("S1","S3") else None,
            "site_id":((trip["packages"]["S2"].get("site") or {}).get("id") if k in ("S2","S3") else None)}
        card["verification"]=("сверить направленную линию и фактическую проходимость" if k=="S1" else
            "сверить функцию площадки, вход, режим и условия размещения" if k=="S2" else
            "независимо проверить оба условия; не приписывать обычное перестроение пакету" if k=="S3" else "сохранить неизменный контроль")
        if k=="S3":
            parts=cards[1:3]
            card["actions"]=[x for c in parts for x in c["actions"]]
            card["owner_proposed"]="; ".join(c["owner_proposed"] for c in parts if c["owner_proposed"]) or None
            card["conditions"]=list(dict.fromkeys([*card["conditions"],*(x for c in parts for x in c["conditions"])]))
    tested=controls(sites,arrival)
    for row in tested:
        actual=next((p for p in portfolio["packages"] if p.get("kind")=="hypothetical_food_service" and len(p["site_ids"])==row["k"]),None)
        row["actually_proposed_site_ids"]=actual["site_ids"] if actual else None
        row["actually_proposed_both_delta"]=actual["coverage"]["both_within"]["delta"] if actual else None
    issues=normal.get("attraction_window")=="outside_osm_declared_window"
    conditional=timed_chain(normal,profile,attraction_start=60*60) if issues else None
    anchors={p["role"]:p["id"] for p in trip["passport"]["preset_anchors"]}
    cards.append({"id":"S4_session","title":"Проверить дополнительный сеанс через час после начала поездки",
                  "location":anchors.get("attraction"),"applicability":issues,"conditions":["проверить полномочия и возможность работы в этот день","подтвердить сеанс и питание при изменённом времени"],
                  "owner_proposed":"оператор объекта посещения; не согласовано","cost":None,"observed_effect":None,
                  "all_landmarks":len(pts),"both_before":portfolio["baseline"]["both_within"],
                  "both_after":portfolio["baseline"]["both_within"] if issues else None,"joint_delta":0 if issues else None,
                  "food_delta":0 if issues else None,"arrival_delta":0 if issues else None,
                  "trip_status":conditional["result"] if conditional else "no_documented_window_conflict_in_this_case",
                  "interpretation":"Условное изменение режима, не изменение сети или предложение согласованного расписания."})
    return {"city":name,"snapshot":city["as_of"],"cohort_sha256":digest(sorted(population)),
            "source_case":trip["source_case_id"],"fixed_profile":profile,"anchors":anchors,
            "scenario_cards":cards,"transitions":transitions,"controls":tested,"threshold_sensitivity":sensitivity(pts),
            "baseline_timeline":timed_chain(normal,profile),"hypothetical_session":conditional,
            "forced_site_check":{mode:timed_chain(v,profile) for mode,v in cases["conditional_site_only_check"].items()},
            "budget_sensitivity":trip.get("duration_sensitivity"),"speed_sensitivity":trip.get("uniform_walking_speed_sensitivity_m_s"),
            "limits":["one frozen example trip, not a citywide demand survey","budget counts sites, monetary cost unknown",
                      "OSM hours and model routes do not prove a real trip","no field or permit confirmation"]}
