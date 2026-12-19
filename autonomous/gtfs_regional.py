"""Offline dated GTFS Schedule direct city connections, never observed service."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import date
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlparse
import zipfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_ZIP = 150_000_000
MAX_MEMBER = 100_000_000
MAX_ROWS = 2_000_000
REQUIRED = {
    "agency": {"agency_name", "agency_url", "agency_timezone"},
    "stops": {"stop_id", "stop_name", "stop_lat", "stop_lon"},
    "routes": {"route_id", "route_type"},
    "trips": {"route_id", "service_id", "trip_id"},
    "stop_times": {"trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"},
}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class TimetableError(ValueError):
    pass


def require(condition, why):
    if not condition:
        raise TimetableError(why)


def parse_date(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{8}", value), "Expected GTFS YYYYMMDD date")
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError as exc:
        raise TimetableError(f"Bad GTFS calendar date: {value}") from exc


def iso_date(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value), "Expected YYYY-MM-DD date")
    return parse_date(value.replace("-", ""))


def seconds(value):
    match = re.fullmatch(r"([0-9]{1,3}):([0-5][0-9]):([0-5][0-9])", value)
    require(match, f"Bad GTFS service-day time: {value!r}")
    h, m, s = map(int, match.groups())
    return 3600*h + 60*m + s


def clock(total):
    return f"{total // 3600:02}:{total // 60 % 60:02}:{total % 60:02}"


def identifier(value, key):
    require(isinstance(value, str) and value.strip() and len(value) <= 500, f"Bad {key}")
    return value


def int_string(value, key):
    require(re.fullmatch(r"[0-9]{1,12}", value), f"Invalid {key}")
    return int(value)


def indexing(rows, key):
    result = {}
    for r in rows:
        k = identifier(r.get(key), key)
        require(k not in result, f"Duplicate {key}: {k}")
        result[k] = r
    return result


def table(z, name, columns, *, required=True):
    key = f"{name}.txt"
    if key not in z.namelist():
        require(not required, f"Missing {key}")
        return
    require(z.getinfo(key).file_size <= MAX_MEMBER, f"{key} exceeds size limit")
    with z.open(key) as data, io.TextIOWrapper(data, encoding="utf-8-sig", newline="") as stream:
        r = csv.DictReader(stream)
        require(r.fieldnames and len(set(r.fieldnames)) == len(r.fieldnames) and columns <= set(r.fieldnames),
                f"{key} is missing required names or has duplicate headers")
        for i, row in enumerate(r, 1):
            require(i <= MAX_ROWS and all(k is not None and v is not None for k, v in row.items()),
                    f"Malformed {key} row or row limit exceeded")
            yield row


def valid_url(value):
    parts = urlparse(value) if isinstance(value, str) else None
    return bool(parts and parts.scheme == "https" and parts.hostname and not parts.username and not parts.password)


def source_scope(m, digest, on):
    require(m.get("schema_version") == 1, "Unsupported provenance schema")
    require(m.get("feed_sha256") == digest, "GTFS bytes do not match provenance manifest")
    require(valid_url(m.get("source_url")) and valid_url(m.get("authority_evidence_url")),
            "An HTTPS publishing source and operator-authority evidence URL are required")
    identifier(m.get("source_authority"), "source_authority")
    identifier(m.get("reuse_basis"), "reuse_basis")
    published, retrieved = iso_date(m.get("published_on")), iso_date(m.get("retrieved_on"))
    validity_from, validity_through = iso_date(m.get("valid_from")), iso_date(m.get("valid_through"))
    require(published <= retrieved and published <= on and validity_from <= on <= validity_through,
            "Requested service day is outside source evidence or chronology")
    cities = m.get("city_ids")
    require(isinstance(cities, list) and len(cities) >= 2, "Whitelisted city IDs are required")
    for city in cities:
        identifier(city, "city_id")
    require(len(set(cities)) == len(cities), "Duplicate city_id in whitelist")
    out = {}
    mappings = m.get("stop_city")
    require(isinstance(mappings, list) and mappings, "Verified stop-to-city mapping is required")
    for row in mappings:
        require(isinstance(row, dict), "Invalid mapping object")
        stop, city = (identifier(row.get(k), k) for k in ("stop_id", "city_id"))
        require(city in cities and stop not in out, "Unknown city or duplicate stop in mapping")
        require(valid_url(row.get("evidence_url")), "Mapping requires an HTTPS evidence URL")
        require(row.get("validation") in {"verified_stop_location", "verified_operator_stop_identity"},
                "A declared stop verification basis is required")
        out[stop] = {k: row[k] for k in ("stop_id", "city_id", "validation", "evidence_url")}
    return set(cities), out


def active_services(z, when):
    ranges = indexing(table(z, "calendar", {"service_id", "start_date", "end_date", *DAYS},
                            required=False), "service_id")
    active = set()
    for k, r in ranges.items():
        start, end = parse_date(r["start_date"]), parse_date(r["end_date"])
        require(start <= end and all(r[day] in ("0", "1") for day in DAYS), "Invalid weekly calendar")
        if start <= when <= end and r[DAYS[when.weekday()]] == "1":
            active.add(k)
    exceptions = set()
    known = set(ranges)
    for r in table(z, "calendar_dates", {"service_id", "date", "exception_type"}, required=False):
        k, day = identifier(r["service_id"], "service_id"), parse_date(r["date"])
        require((k,day) not in exceptions and r["exception_type"] in ("1", "2"),
                "Conflicting or invalid calendar exception")
        exceptions.add((k, day))
        known.add(k)
        if day == when:
            (active.add if r["exception_type"] == "1" else active.discard)(k)
    require(known, "Neither weekly services nor dated exceptions are present")
    return active, known


def agency_zone(z, routes):
    agencies = list(table(z, "agency", REQUIRED["agency"]))
    zones = {r["agency_timezone"] for r in agencies}
    require(len(zones) == 1 and agencies, "GTFS feed needs a single agency timezone")
    if len(agencies) > 1:
        a = indexing(agencies, "agency_id")
        require(all(r.get("agency_id") in a for r in routes.values()), "Missing route agency in multi-agency feed")
    zone, = zones
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise TimetableError(f"Unavailable agency timezone: {zone}") from exc
    return zone


def coords(row):
    try:
        lat, lon = (float(row[k]) for k in ("stop_lat", "stop_lon"))
        require(-90 <= lat <= 90 and -180 <= lon <= 180, "Invalid stop latitude/longitude")
        return lat,lon
    except (TypeError, ValueError, KeyError) as exc:
        raise TimetableError("Mapped scheduled stop has no valid coordinates") from exc


def connections_for(z, mapped, when):
    stops = indexing(table(z, "stops", REQUIRED["stops"]), "stop_id")
    routes = indexing(table(z, "routes", REQUIRED["routes"]), "route_id")
    trips = indexing(table(z, "trips", REQUIRED["trips"]), "trip_id")
    zone = agency_zone(z, routes)
    active, known = active_services(z, when)
    require(all(t["service_id"] in known and t["route_id"] in routes for t in trips.values()),
            "Trip references unknown route/service")
    require(all(s in stops for s in mapped), "Verified mapping contains unknown GTFS stop")
    for s in mapped:
        require(stops[s].get("location_type", "") in ("", "0"),
                "Map actual boarding stops/platforms, not station parents or entrances")
        coords(stops[s])
    registered = {tid for tid, r in trips.items() if r["service_id"] in active}
    frequency_trips = set()
    for r in table(z, "frequencies", {"trip_id", "start_time", "end_time", "headway_secs"}, required=False):
        k = r["trip_id"]
        require(k in trips, "Frequency data references unknown trip")
        frequency_trips.add(k)

    rows_by_trip = defaultdict(dict)
    excluded_flex = set()
    for r in table(z, "stop_times", REQUIRED["stop_times"]):
        tid, stop = r["trip_id"], r["stop_id"]
        require(tid in trips, "Stop time refers to unknown trip")
        if tid not in registered or tid in frequency_trips:
            continue
        if r.get("location_id") or r.get("location_group_id") or not stop:
            excluded_flex.add(tid)
            continue
        require(stop in stops, "Stop time refers to unknown stop")
        seq = int_string(r["stop_sequence"], "stop_sequence")
        require(seq not in rows_by_trip[tid], "Duplicate stop_sequence within trip")
        p, d, t = (r.get(k, "") or x for k,x in (("pickup_type","0"),("drop_off_type","0"),("timepoint","1")))
        require(p in "0123" and len(p)==1 and d in "0123" and len(d)==1 and t in ("0","1"),
                "Unsupported pickup_type/drop_off_type/timepoint")
        if r.get("start_pickup_drop_off_window") or r.get("end_pickup_drop_off_window"):
            excluded_flex.add(tid)
        arrival = seconds(r["arrival_time"]) if r["arrival_time"] else None
        departure = seconds(r["departure_time"]) if r["departure_time"] else None
        require(arrival is None or departure is None or arrival <= departure, "Negative dwell time")
        rows_by_trip[tid][seq] = (stop, p, d, t, arrival, departure)

    eligible = registered - frequency_trips - excluded_flex
    require(eligible <= rows_by_trip.keys(), "Active fixed-time trip has no stop times")
    pairs = defaultdict(list)
    for tid in sorted(eligible):
        earliest = {}
        trip_pairs = {}
        prior = -1
        ordered = [r for _,r in sorted(rows_by_trip[tid].items())]
        require(len(ordered) >= 2, "Active fixed-time trip requires at least two stops")
        require(all(r[4] is not None and r[5] is not None for r in (ordered[0], ordered[-1])),
                "First and last stops on an active trip require exact supplied times")
        for stop,pickup,dropoff,timepoint,arrival,departure in ordered:
            for t in (arrival, departure):
                if t is not None:
                    require(t >= prior, "Trip times go backwards across stop_sequence")
                    prior = t
            if stop not in mapped or timepoint == "0":
                continue
            city = mapped[stop]["city_id"]
            if dropoff == "0" and arrival is not None:
                for start,(dep,source) in earliest.items():
                    if start != city and (start,city) not in trip_pairs:
                        require(arrival >= dep, "Intercity trip arrives before departure")
                        trip_pairs[start,city] = {"trip_id": tid, "route_id": trips[tid]["route_id"],
                                                  "origin_stop_id": source, "destination_stop_id": stop,
                                                  "departure": clock(dep), "arrival": clock(arrival)}
            if pickup == "0" and departure is not None:
                earliest.setdefault(city, (departure, stop))
        for pair,row in trip_pairs.items():
            pairs[pair].append(row)
    report = []
    for (a,b),rows in sorted(pairs.items()):
        rows.sort(key=lambda r: (seconds(r["departure"]), r["trip_id"]))
        report.append({"from_city_id":a,"to_city_id":b,"scheduled_trip_count":len(rows),
                       "earliest_departure":rows[0]["departure"],"latest_departure":rows[-1]["departure"],
                       "trip_ids":[r["trip_id"] for r in rows], "evidence":rows})
    return zone, report, {"active_trip_records":len(registered),
                          "excluded_frequency_templates":len(registered & frequency_trips),
                          "excluded_flexible_trips":len(excluded_flex),
                          "eligible_fixed_schedule_trips":len(eligible),
                          "verified_stops":len(mapped)}


def analyze(path=None, provenance=None, service_date=None):
    if path is None and provenance is None:
        return {"schema_version": 1, "status": "unavailable", "service_date": service_date,
                "connections": [], "observed_service": None,
                "reason": "No source-verified dated GTFS Schedule and validated stop mapping provided"}
    require(path is not None and isinstance(provenance, dict) and service_date is not None,
            "A GTFS ZIP, provenance mapping and service date are required together")
    when = iso_date(service_date)
    path = Path(path)
    require(0 < path.stat().st_size <= MAX_ZIP, "GTFS archive size unsupported")
    # Read once so the exact bytes parsed are also the exact bytes hashed.
    with path.open("rb") as f:
        blob = f.read(MAX_ZIP + 1)
    require(0 < len(blob) <= MAX_ZIP, "GTFS archive size unsupported")
    digest = sha256(blob).hexdigest()
    cities,mapped = source_scope(provenance,digest,when)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = z.namelist()
        require(len(names) <= 100 and len(names) == len(set(names)), "GTFS archive has too many or duplicate members")
        infos = list(table(z,"feed_info",{"feed_publisher_name","feed_publisher_url","feed_lang"},required=False))
        require(len(infos) <= 1, "Multiple feed_info rows")
        if infos:
            s,e = infos[0].get("feed_start_date"), infos[0].get("feed_end_date")
            require((not s or parse_date(s)<=when) and (not e or when<=parse_date(e)),
                    "Requested service day outside declared feed_info")
        zone, report, counts = connections_for(z,mapped,when)
    return {"schema_version":1,"status":"scheduled_only","service_date":service_date,
            "source_authority":provenance["source_authority"],"source_url":provenance["source_url"],
            "authority_evidence_url":provenance["authority_evidence_url"],"sha256":digest,
            "reuse_basis":provenance["reuse_basis"],
            "timezone":zone,"city_ids":sorted(cities),"observed_service":None,
            "feed_scope":{k:provenance[k] for k in ("published_on","retrieved_on","valid_from","valid_through")},
            "verified_stop_mapping":[mapped[k] for k in sorted(mapped)],
            "counts":counts,"connections":report,
            "limits":["One direct scheduled GTFS trip_id; no transfers, real-time or observations.",
                      "No pair row is not evidence that no service exists.",
                      "Frequency templates and flexible services are excluded.",
                      "24+ times remain on the agency-local GTFS service-day scale.",
                      "Agency source authority and mapping validation are supplied evidence, not verified by this offline reader."]}



def unique_object(items):
    result = {}
    for key,value in items:
        require(key not in result, f"Duplicate provenance JSON key: {key}")
        result[key] = value
    return result

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gtfs",type=Path)
    p.add_argument("--provenance",type=Path, help="Local verified-source and stop-city manifest (JSON)")
    p.add_argument("--date",help="GTFS local service date YYYY-MM-DD")
    a = p.parse_args(argv)
    try:
        if a.provenance is not None:
            require(a.provenance.stat().st_size <= 2_000_000,"Provenance exceeds size limit")
            manifest = json.loads(a.provenance.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        else:
            manifest = None
        result = analyze(a.gtfs,manifest,a.date)
    except (TimetableError,OSError,zipfile.BadZipFile,RuntimeError,ValueError,csv.Error) as exc:
        print(json.dumps({"schema_version":1,"status":"unavailable","service_date":a.date,"connections":[],
                          "observed_service":None,"reason":str(exc)},ensure_ascii=False))
        return 2
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
