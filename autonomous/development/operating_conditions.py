"""Optional, exact-date operating conditions; no booking or external requests."""
from __future__ import annotations

from datetime import date
import re
from urllib.parse import urlsplit

from development.protocol import DAYS

SCHEMA = "dated-trip-operating-conditions-v1"
ROLES = {"attraction","food"}
ID = re.compile(r"(node|way|relation)/[1-9]\d*\Z")


def need(flag, message):
    if not flag:
        raise ValueError(message)


def from_minutes(v):
    need(type(v) is int and 0<=v<=1440,"Invalid local operating minute")
    return v


def validate(data, cities, profile_weekday="Sa"):
    need(data.get("schema")==SCHEMA and data.get("scope")=="published_for_exact_local_date",
         "Dated operating evidence required; regular desk timetables are not valid historical inputs")
    d=date.fromisoformat(data["service_date"])
    need(DAYS[d.weekday()]==profile_weekday, "Service date must match the preregistered profile weekday")
    rows=data["places"]
    need(isinstance(rows,list) and rows, "Operating evidence needs at least one place")
    result={}
    for row in rows:
        k=(row["city"],row["role"],row["osm_id"])
        need(k[0] in cities and k[1] in ROLES and isinstance(k[2],str) and ID.fullmatch(k[2]) and k not in result,
             "Unexpected, unbound, or duplicate dated place")
        p=urlsplit(row["source"])
        need(p.scheme=="https" and p.hostname and not p.username and not p.password
             and row.get("identity_checked") is True,"Dated place requires a primary source and explicit identity check")
        seen=date.fromisoformat(row["reviewed_on"])
        need(seen<=date.today(),"Evidence cannot be reviewed in the future")
        need(isinstance(row.get("windows"),list) and type(row.get("booking_required")) is bool,
             "Need explicit windows (empty means closed) and booking status")
        bounds=[]
        for a,b in row["windows"]:
            a,b=from_minutes(a),from_minutes(b)
            need(a<b and (not bounds or bounds[-1][1]<=a),"Windows must be sorted, disjoint and nonempty")
            bounds.append((a,b))
        starts=row.get("session_starts")
        if starts is not None:
            need(isinstance(starts,list) and all(type(v) is int for v in starts)
                 and starts==sorted(set(starts))
                 and all(any(a<=v<b for a,b in bounds) for v in starts),"Sessions must lie in a window")
        result[k]={"windows":bounds,"session_starts":starts,"booking_required":row["booking_required"],
                   "source":row["source"],"service_date":d.isoformat()}
    return result


def visit_with_conditions(arrives, dwell, day, place, fallback):
    op=place.get("dated_conditions")
    if op is None:
        return fallback(arrives,dwell,place.get("hours"),day)
    for a,b in op["windows"]:
        starts=op["session_starts"]
        choices=[max(arrives,a*60)] if starts is None else [x*60 for x in starts if a<=x<b]
        for start in choices:
            if start>=arrives and start+dwell<=b*60:
                status="dated_slot_booking_required" if op["booking_required"] else "dated_source_window"
                return start,start+dwell,status
    return None,None,"outside_dated_source_window"
