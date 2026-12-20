"""Offline evaluation of frozen trip results against independent, typed evidence."""
from __future__ import annotations

from datetime import date
import hashlib
from html.parser import HTMLParser
import json
from itertools import pairwise
from math import isfinite
from urllib.parse import urlsplit

from pyproj import Geod

VERSION = "development-release-evidence-v1"
GEOD = Geod(ellps="WGS84")
WEAK_REFERENCE_TYPES = {"venue_identity_only", "address_not_resolved", "event_times_only"}
SCHEDULE_TYPES = {"published_window", "published_sessions"}


def need(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class ReleasedTripData(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.count = 0
        self.body = []

    def handle_starttag(self, name, attrs):
        if name == "script":
            a = dict(attrs)
            self.active = a.get("id") == "trip-data" and a.get("type") == "application/json"
            if self.active:
                self.count += 1

    def handle_endtag(self, name):
        if name == "script":
            self.active = False

    def handle_data(self, content):
        if self.active:
            self.body.append(content)


def read_release(raw, expected_sha):
    need(0 < len(raw) <= 16_000_000 and sha(raw) == expected_sha, "Unbound release file")
    html = ReleasedTripData()
    html.feed(raw.decode("utf-8-sig"))
    html.close()
    need(html.count == 1, "Expected one released trip data block")
    data = json.loads("".join(html.body))
    need(isinstance(data.get("cities"),list) and data["cities"], "Missing released city cohort")
    need(len({c.get("city") for c in data["cities"]}) == len(data["cities"]), "Duplicate released city")
    return data


def distance(a,b):
    for point in (a,b):
        need(isinstance(point,list) and len(point)==2 and all(type(v) in (int,float) and isfinite(v) for v in point)
             and -180 <= point[0] <= 180 and -90 <= point[1] <= 90, "Invalid release route coordinate")
    return GEOD.inv(*a,*b)[2]


def geometry(c):
    row = c["cases"]["S0"]["normal"]
    lines = row["lines"]
    if not lines:
        return None
    need(len(lines)==3 and all(isinstance(s,list) and s for s in lines), "Expected origin, attraction, meal, return")
    need(lines[0][-1]==lines[1][0] and lines[1][-1]==lines[2][0] and lines[0][0]==lines[2][-1],
         "The released trip is not a continuous round trip")
    return {"each_metres":[sum(distance(a,b) for a,b in pairwise(leg)) for leg in lines],
            "direct_metres":[distance(leg[0],leg[-1]) for leg in lines]}


def baseline(c, speed_m_s, limits=(180,240,300)):
    dist = geometry(c)
    if dist is None:
        return {"status":"no_comparable_release_geometry"}
    need(type(speed_m_s) in (int,float) and isfinite(speed_m_s) and speed_m_s>0, "Invalid walking speed")
    profile = c["profile"]
    dwell = (profile["visit_min"]+profile["meal_min"])*60
    network = sum(dist["each_metres"])/speed_m_s
    direct = sum(dist["direct_metres"])/speed_m_s
    reported = c["cases"]["S0"]["normal"]["walk_seconds"]
    need(type(reported) in (float,int) and abs(network-reported)<=.1, "Route geometry does not reconstruct the released walk")
    need(direct <= network + .01, "Direct benchmark is not a distance lower bound")
    cases=[]
    for limit in limits:
        n, b = network + dwell <= limit*60, direct + dwell <= limit*60
        cases.append({"budget_min":limit,"graph_fits_without_wait_or_hours":n,
                      "straight_line_fits_without_wait_or_hours":b,"structural_optimism":b and not n})
    sensitivity=[]
    for speed in sorted({1.0, speed_m_s, 1.5}):
        seconds=sum(dist["each_metres"])/speed+dwell
        sensitivity.append({"walking_speed_m_s":speed,"graph_minutes_with_dwell":round(seconds/60,2),
                            "fits_budgets_min":[limit for limit in limits if seconds<=limit*60]})
    return {"status":"compared_fixed_released_stops_structural_only",
            "walking_speed_m_s":speed_m_s,"first_leg_seconds":round(dist["each_metres"][0]/speed_m_s,3),
            "graph_metres":round(sum(dist["each_metres"]),1),"straight_line_metres":round(sum(dist["direct_metres"]),1),
            "graph_minutes_with_dwell":round((network+dwell)/60,2),
            "straight_line_minutes_with_dwell":round((direct+dwell)/60,2),
            "graph_extra_minutes":round((network-direct)/60,2),"cases":cases,
            "fixed_stops_speed_sensitivity":sensitivity}


def interval_minute(v):
    need(type(v) is int and 0<=v<=1440, "Invalid opening minute")
    return v


def desk_case(c, geometry_row, row, reviewed_on, speed_m_s):
    obj = next((p for p in c["anchors"] if p["role"]=="attraction"),None)
    need(obj and obj["id"]==row["target_id"], "Desk evidence is not bound to the released attraction")
    sources = row["sources"]
    need(isinstance(sources,list) and sources, "Desk evidence needs primary sources")
    for s in sources:
        u=urlsplit(s["url"])
        need(u.scheme=="https" and u.hostname and not u.username and not u.password
             and isinstance(s["title"],str) and bool(s["title"]), "Invalid primary source URL")
    source_date=date.fromisoformat(c["source_date"][:10])
    evidence_kind=row["kind"]
    operational={
        "node_identity":row["identity"],"kind":evidence_kind,"candidate_arrival_local":None,
        "candidate_visit_local":None,"visit_test":"not_established","route_test":"not_observed",
        "booking":row.get("booking","unknown"),"confirmed_available":False,
        "identity_is_open_question":row["identity"]!="documented_named_venue",
    }
    res={"city":c["city"],"target":obj["name"],"target_id":obj["id"],"profile_day":c["profile"]["weekday"],
         "sources":sources,"published_claim":row["finding"],"role_evidence":row["role_evidence"],
         "follow_up":row["follow_up"],"reviewed_on":reviewed_on.isoformat(),
         "relationship_to_archive":"contemporary_desk_check_not_historical_or_field_validation",
         "after_snapshot":reviewed_on > source_date,"model_hours_tag":obj.get("hours_tag")}
    if geometry_row["status"]!="no_comparable_release_geometry":
        operational["candidate_arrival_local"]=round(
            c["profile"]["start_min"]+geometry_row["first_leg_seconds"]/60,2)
    if evidence_kind in WEAK_REFERENCE_TYPES:
        need(not any(k in row for k in ("visitor_sessions_min","open_interval_min")),
             "Weak source cannot provide a published visitor window")
        return res | {"operational":operational}
    need(evidence_kind in SCHEDULE_TYPES and row["identity"]=="documented_named_venue",
         "Unknown desk evidence type or unmatched scheduled site")
    need(row["weekday"]==c["profile"]["weekday"],"Published rule does not cover the modeled weekday")
    if geometry_row["status"]=="no_comparable_release_geometry":
        return res | {"operational":operational}
    prof=c["profile"]
    arrival=prof["start_min"]*60+geometry_row["first_leg_seconds"]
    operational["candidate_arrival_local"]=round(arrival/60,2)
    if evidence_kind=="published_window":
        a,b=map(interval_minute,row["open_interval_min"])
        last=interval_minute(row.get("last_admission_min",b))
        need(a<b and a<=last<=b,"Invalid published time window")
        start=max(arrival,a*60)
        fits=start<=last*60 and start+prof["visit_min"]*60<=b*60
    else:
        a,b=map(interval_minute,row["open_interval_min"])
        sessions = [interval_minute(v) for v in row["visitor_sessions_min"]]
        need(a<b and sessions==sorted(set(sessions)) and all(a<=v<b for v in sessions),"Invalid venue sessions")
        start=next((v*60 for v in sessions if v*60>=arrival and v+prof["visit_min"]<=b),None)
        fits=start is not None
    if fits:
        operational["candidate_visit_local"]=round(start/60,2)
        operational["waiting_minutes"]=round((start-arrival)/60,2)
        operational["visit_test"]="published_slot_booking_required" if row.get("booking")=="required" else "consistent_with_published_visit_window"
        g=geometry(c)
        optimistic_return=start + (prof["visit_min"]+prof["meal_min"])*60 + sum(g["each_metres"][1:])/speed_m_s
        operational["optimistic_whole_trip_minutes"]=round((optimistic_return-prof["start_min"]*60)/60,2)
        operational["budget_fits_if_food_and_access_available"]=optimistic_return<=(prof["start_min"]+prof["limit_min"])*60
    else:
        operational["visit_test"]="does_not_fit_regular_published_window"
    return res | {"operational":operational}


def measure_gate(desk, a, b, package_site):
    """Eligibility, not a normative or investment approval."""
    q=desk["operational"]
    route = a.get("lines") or []
    route_ref = ("route:" + sha(json.dumps(route,separators=(",",":"),allow_nan=False).encode())
                 if route and any(len(leg)>1 for leg in route) else None)
    site_ref = "site:" + package_site["id"] if package_site and package_site.get("id") else None
    return {
        "wayfinding": {
            "stage":"verify_before_any_installation" if route_ref else "no_bound_measure",
            "object_or_geometry_ref":route_ref,
            "increment_over_generic_replanning_proven":False,
            "model_comparator":"identical_replanning" if a==b else "different_model_outputs_review_required",
            "needed":["independent verification of exact legal and safe walkway",
                      "authority/owner and maintenance arrangement","implementation and operating resources"],
        },
        "new_food_service": {
            "stage":"verify_before_any_rollout" if site_ref else "no_bound_measure",
            "object_or_geometry_ref":site_ref,
            "source_of_conflict":q["identity_is_open_question"],
            "needed":["confirmed site and entrance","availability and permitted operation",
                      "operator's eligibility and costs","a verified added benefit for the complete trip"],
        },
        "no_investment_recommendation":True,
    }


def audit(raw, evidence):
    need(evidence.get("schema")==VERSION,"Unsupported evidence schema")
    release = read_release(raw,evidence["release_sha256"])
    when=date.fromisoformat(evidence["reviewed_on"])
    speed=evidence["walking_speed_m_s"]
    need(evidence["speed_source"]=="V3 graph parameter: 1.25 m/s" and speed==1.25,"Unexpected release walking speed")
    need(isinstance(evidence.get("cases"),list),"No desk case list")
    by_city={p["city"]:p for p in evidence["cases"]}
    need(len(by_city)==len(evidence["cases"]),"Duplicate desk city")
    need(set(by_city)=={c["city"] for c in release["cities"]},"Desk comparison must account for every released city")
    pin=evidence.get("archive_pbf_sha256")
    need(isinstance(pin,str) and len(pin)==64 and all(ch in "0123456789abcdef" for ch in pin),
         "A valid archived PBF digest is required")
    need(len({c["source_date"] for c in release["cities"]})==1,"Released cities use different snapshots")
    records=[]
    for c in release["cities"]:
        structural=baseline(c,speed)
        observed=desk_case(c,structural,by_city[c["city"]],when,speed)
        arms=c["cases"]
        records.append({"city":c["city"],"straight_line_comparison":structural,"published_source_check":observed,
                        "implementation_gates":measure_gate(observed,arms["S1"]["incident"],
                            arms["simple_adaptive_control"]["incident"],c["packages"]["S2"].get("site"))})
    return {"schema":VERSION,"release_sha256":sha(raw),"reviewed_on":when.isoformat(),
            "osm_snapshot":release["cities"][0]["source_date"],"archive_pbf_sha256":evidence["archive_pbf_sha256"],
            "evidence_provenance":"explicit local transcription of sources; no runtime network calls",
            "conclusion_scope":"same-stop structural comparison and desk evidence; no measured journey, demand or proof of field effectiveness",
            "portfolio_claim":"budget comparability and operating feasibility require separate evidence",
            "cities":records}
