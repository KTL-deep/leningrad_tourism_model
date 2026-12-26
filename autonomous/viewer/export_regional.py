"""Generate a read-only regional supplement to the approved city snapshot pages.

No network, recomputation, repository mutation, or deployment. Optional source files
must be explicitly tied to their approved digests before any result is rendered.
"""
import argparse
from hashlib import sha256
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlsplit

HEX = re.compile(r"[0-9a-f]{64}")
RUN_ID = re.compile(r"[0-9a-f]{32,64}")
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,40}")
MAX_SOURCE = 32 * 2**20
HERE = Path(__file__).resolve().parent
MARKER = '<script id="regional-data" type="application/json">{}</script>'


def need(test, message):
    if not test:
        raise ValueError(message)


def string(value):
    return value if isinstance(value, str) else None


def number(value):
    return type(value) in (float, int) and isfinite(value)


def integer(value):
    return type(value) is int and value >= 0


def coordinate(value):
    return (isinstance(value, (tuple, list)) and len(value) == 2
            and all(number(x) for x in value)
            and -180 <= value[0] <= 180 and -90 <= value[1] <= 90)


def pinned_object(path, digest):
    need(isinstance(digest, str) and HEX.fullmatch(digest), f"Invalid digest: {path.name}")
    need(path.is_file() and path.stat().st_size <= MAX_SOURCE, f"Missing or oversized: {path.name}")
    contents = path.read_bytes()
    need(sha256(contents).hexdigest() == digest, f"Digest mismatch: {path.name}")
    data = json.loads(contents)
    need(isinstance(data, dict), f"Expected an object: {path.name}")
    return data


def poly_points(geometry):
    shape = geometry.get("type")
    coords = geometry.get("coordinates", [])
    if shape == "Polygon":
        return (coords[0] or []) if coords else []
    if shape == "MultiPolygon":
        return [p for polygon in coords if polygon for p in (polygon[0] or [])]
    return []


def summary_row(meta, report):
    slug = meta["slug"]
    city = meta["city"]
    run = meta["run_id"]
    main = report["city_development"]
    pbf = report["sources"]["pbf"]
    current = report["methodology"]["code_sha256"]
    need(report["schema_version"] == 3 and report["input_kind"] in ("direct_osm_pbf", "archived_osm_pbf")
         and report["city"] == city and report["source_run_id"] == run and RUN_ID.fullmatch(run)
         and pbf["sha256"] == meta["pbf_sha256"] and HEX.fullmatch(pbf["sha256"])
         and HEX.fullmatch(current), f"City or snapshot identity mismatch: {slug}")
    thresholds = main["thresholds"]
    need(all(number(thresholds.get(k)) and thresholds[k] > 0
             for k in ("minutes", "speed_m_s", "snap_m")), f"No compatible thresholds: {slug}")
    a = main["osm_inventory"]["attraction"]
    statuses = main["point_assessment"]
    metrics = {m["id"]: m for m in main["metrics"]}
    road = main.get("network_diagnostics") or {}
    points = poly_points(report["boundary"]["geometry"])
    need(points and all(coordinate(p) for p in points), f"Missing settlement geometry: {slug}")
    xy = [(min(p[i] for p in points) + max(p[i] for p in points)) / 2 for i in range(2)]
    n = {key: statuses[key] for key in ("good", "gap", "unknown")}
    need(all(integer(i) for i in (a["records"], a["attached"], *n.values()))
         and n["good"] + n["gap"] <= a["attached"] <= a["records"] and sum(n.values()) == a["records"],
         f"Point cohort does not reconcile: {slug}")
    n.update(total=a["records"], attached=a["attached"])
    for k in ("arrival_covered", "food_covered"):
        metric = metrics.get(k) or {}
        v = metric.get("value")
        need(v is None or (integer(v) and n["good"] <= v <= a["attached"]),
             f"Point metric disagrees with cohort: {slug} {k}")
        n[k] = v
    need(pbf.get("osm_timestamp") == report["as_of"] and bool(string(report["as_of"])),
         f"Snapshot date mismatch: {slug}")
    relation = report["boundary"].get("id")
    need(isinstance(relation, str) and re.fullmatch(r"relation/[1-9][0-9]*", relation),
         f"Unexpected settlement identity: {slug}")
    hotspots = []
    for h in main.get("hotspots", []):
        if h.get("id") in ("unlinked", "unreachable", "single_critical_edge", "structural_fragility", "food_gap"):
            hotspots.append({k: h.get(k) for k in ("id", "label", "value", "reason", "category")})
    return {
        "id": slug.replace("-", "_"), "page": slug, "name": city, "coords": xy,
        "input_kind": report["input_kind"],
        "as_of": report["as_of"], "pbf_sha256": pbf["sha256"], "method": current,
        "run_id": run, "report_sha256": meta["sha256"], "boundary_id": relation,
        "area_id": report["area_id"], "network_sha256": report["sources"]["network"]["sha256"],
        "thresholds": {k: thresholds[k] for k in ("minutes", "speed_m_s", "snap_m")},
        "cohort": n, "hotspots": hotspots,
        "individual_scenarios": sum(1 for s in main["scenarios"] if s.get("id") not in (None, "S0")),
        "pairs_sampled": (road.get("coverage") or {}).get("evaluated_pairs"),
    }


def https_url(value):
    if not isinstance(value, str):
        return None
    parts = urlsplit(value)
    return value if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password else None


def list_of(data):
    return data if isinstance(data, list) else []


def geometry(value):
    if value is None:
        return None
    need(isinstance(value, dict) and value.get("type") == "LineString"
         and isinstance(value.get("coordinates"), list), "Expected regional LineString")
    coords = value["coordinates"]
    need(2 <= len(coords) <= 100_000 and all(coordinate(p) for p in coords),
         "Invalid regional route coordinates")
    return {"type": "LineString", "coordinates": coords}


def regional_section(raw, ids, snapshot, pbf):
    data = raw or {}
    if not data:
        return {"status": "unavailable", "gateways": [], "pairs": [], "limitations": []}
    need(data.get("schema_version") == 1, "Unsupported regional network schema")
    need(data.get("as_of") == snapshot, "Regional network snapshot date mismatch")
    sources = data.get("sources") or {}
    src = sources.get("pbf", {}) if isinstance(sources, dict) else next(
        (x for x in sources if isinstance(x, dict) and (x.get("id") == "pbf" or x.get("kind") == "osm_pbf")), {})
    digest = ((src.get("sha256") if isinstance(src, dict) else None)
              or data.get("pbf_sha256") or (sources.get("pbf_sha256") if isinstance(sources, dict) else None))
    need(digest == pbf, "Regional road network is not tied to the approved OSM PBF")
    hashes = sources.get("city_input_sha256") if isinstance(sources, dict) else None
    need(hashes == {slug: city["report_sha256"] for slug, city in ids.items()},
         "Regional road network is not tied to the approved individual city reports")
    need(data["methodology"].get("city_methodology_sha256") == next(iter(ids.values()))["method"],
         "Regional road network belongs to a different city calculation method")
    network = data["regional_road_network"]
    gateways, gateway_ids, gateway_cities = [], {}, set()
    for g in network.get("gateways", []):
        available = g["id"] is not None
        need(g["city"] in ids and g["city"] not in gateway_cities
             and ((available and coordinate(g["coords"]) and bool(string(g["id"]))
                   and g["id"] not in gateway_ids)
                  or (not available and g["coords"] is None)), "Invalid regional gateway")
        gateway_cities.add(g["city"])
        if available:
            gateway_ids[g["id"]] = (g["city"], g["coords"])
        gateways.append({k: g.get(k) for k in (
            "city", "id", "kind", "label", "coords", "snap_distance_m", "source_hub")})
    need(gateway_cities == set(ids), "Missing city gateway data")
    result, pairs = [], set()
    for r in network.get("pairs", []):
        pair = (r["origin"], r["destination"])
        status = r["status"]
        need(set(pair).issubset(ids) and pair[0] != pair[1] and pair not in pairs
             and status in {"modeled_physical_path", "unknown_gateway", "no_path_in_model"},
             "Invalid regional city pair")
        pairs.add(pair)
        g = geometry(r.get("geometry"))
        length = r.get("distance_m")
        if g is None:
            need(status != "modeled_physical_path" and length is None, "Missing modeled route")
        else:
            need(status == "modeled_physical_path" and number(length) and length > 0
                 and r.get("edge_count") == len(g["coordinates"]) - 1
                 and gateway_ids.get(r.get("origin_gateway_id")) == (pair[0], g["coordinates"][0])
                 and gateway_ids.get(r.get("destination_gateway_id")) == (pair[1], g["coordinates"][-1]),
                 "Distance/geometry/endpoints disagree with the modeled route")
        result.append({k: r.get(k) for k in (
            "origin", "destination", "status", "distance_m", "edge_count", "reason",
            "origin_gateway_id", "destination_gateway_id",
        )} | {"geometry": g})
    required = {(a,b) for a in ids for b in ids if a != b}
    need(pairs == required and network.get("ordered_pair_count") == len(result)
         and network.get("modeled_path_count") == sum(r["geometry"] is not None for r in result),
         "Regional ordered pair counts do not reconcile")
    return {"status": data.get("status", "unavailable"), "as_of": snapshot,
            "gateways": gateways, "pairs": result,
            "methodology": data.get("methodology"),
            "limitations": [x for x in list_of(data.get("limitations")) if isinstance(x, str)][:20]}


def proxy_sensitivity(raw, selected, digest, snapshot):
    if raw is None:
        return None
    need(selected is not None, "Sensitivity requires a pinned regional report")
    network = selected["regional_road_network"]
    counts = [raw.get(k) for k in ("initial_modeled_path_count", "selected_modeled_path_count", "ordered_pair_count")]
    need(raw.get("schema_version") == 1
         and raw.get("kind") == "regional_proxy_choice_sensitivity_not_project_impact"
         and raw.get("as_of") == snapshot
         and raw.get("snapshot_mode") == selected.get("snapshot_mode")
         and raw.get("selected_report_sha256") == digest
         and raw.get("same_road_derivative_sha256") == selected["sources"].get("derivative_sha256")
         and HEX.fullmatch(selected["sources"].get("derivative_sha256", ""))
         and HEX.fullmatch(raw.get("initial_report_sha256", ""))
         and all(integer(x) for x in counts) and counts[0] <= counts[2]
         and counts[1:] == [network["modeled_path_count"], network["ordered_pair_count"]],
         "Proxy sensitivity does not match the final pinned road graph")
    return dict(initial=counts[0], selected=counts[1], total=counts[2])


def timetable_section(raw, ids):
    data = raw or {}
    if not data:
        return {"status": "unavailable", "connections": []}
    need(data.get("schema_version") == 1
         and data.get("status") in ("scheduled_only", "unavailable")
         and data.get("observed_service") is None,
         "Unsupported timetable schema or observational claim")
    connections = []
    if data["status"] == "scheduled_only":
        keys = ("service_date", "source_authority", "source_url", "sha256", "timezone")
        need(all(bool(string(data.get(k))) for k in keys)
             and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", data["service_date"])
             and HEX.fullmatch(data["sha256"]) and https_url(data["source_url"])
             and data.get("observed_service") is None, "Missing dated GTFS source or false observation")
        seen = set()
        for row in list_of(data.get("connections")):
            pair = (row["from_city_id"], row["to_city_id"])
            need(set(pair).issubset(ids) and pair[0] != pair[1] and pair not in seen
                 and integer(row.get("scheduled_trip_count")), "Invalid or duplicate dated GTFS connection")
            seen.add(pair)
            connections.append({k: row.get(k) for k in (
                "from_city_id", "to_city_id", "scheduled_trip_count",
                "earliest_departure", "latest_departure")})
    return {k: data.get(k) for k in (
        "status", "service_date", "source_authority", "source_url", "sha256", "timezone",
        "reason", "coverage", "source_scope",
    )} | {"source_url": https_url(data.get("source_url")), "connections": connections}


def portfolio_section(artifacts, cities):
    if not artifacts:
        return {"status": "unavailable", "cities": []}
    by_name = {city["name"]: city for city in cities.values()}
    result = []
    for block, file_sha in artifacts:
        need(block.get("schema_version") == 1, "Unsupported portfolio schema")
        city = by_name.get(block["city"])
        need(city is not None, "Unknown portfolio city")
        matches = (
            ("source_report_sha256", "report_sha256"), ("source_code_sha256", "method"),
            ("source_run_id", "run_id"), ("area_id", "area_id"), ("network_sha256", "network_sha256"),
            ("pbf_sha256", "pbf_sha256"), ("as_of", "as_of"),
        )
        need(all(block.get(src) == city[dst] for src, dst in matches),
             f"Portfolio is not tied to the approved city report: {city['id']}")
        need(block.get("threshold_minutes") == city["thresholds"]["minutes"]
             and block.get("fixed_landmark_count") == city["cohort"]["total"]
             and block.get("transit_services_modeled") is False,
             f"Non-comparable portfolio cohort: {city['id']}")
        expected = {
            "arrival_within": city["cohort"]["arrival_covered"], "food_within": city["cohort"]["food_covered"],
            "both_within": city["cohort"]["good"], "modeled_gap": city["cohort"]["gap"],
            "overall_unknown": city["cohort"]["unknown"],
        }
        def compiled_coverage(raw_coverage):
            show = {}
            for key, base in expected.items():
                m = raw_coverage.get(key) or {}
                values = [m.get(k) for k in ("before", "after", "delta")]
                need(values[0] == base, f"Portfolio baseline disagrees: {city['id']} {key}")
                if base is None or values[1] is None:
                    need(values[2] is None, f"Invalid unknown portfolio delta: {key}")
                else:
                    need(all(integer(i) and i <= city["cohort"]["total"] for i in values[:2])
                         and type(values[2]) is int and values[1] - values[0] == values[2],
                         f"Invalid portfolio delta: {key}")
                show[key] = dict(zip(("before", "after", "delta"), values))
            return show
        candidates = [{k: site.get(k) for k in (
            "id", "name", "category", "mapped_point", "network_point", "attachment_status",
            "attachment_offset_m", "operational_state",
        )} for site in block.get("candidate_sites", [])]
        ids = {site["id"] for site in candidates}
        need(len(ids) == len(candidates) and all(string(s["id"]) and coordinate(s["mapped_point"])
             and coordinate(s["network_point"]) for s in candidates), "Invalid portfolio site candidates")
        packages = []
        for plan in block.get("packages", []):
            pkg = {k: plan.get(k) for k in (
                "id", "kind", "status", "guardrail", "site_ids", "unique_modeled_pairs_labeled",
                "newly_reached_known_food_gaps", "overlap_duplicate_gain_count", "union_food_gains",
                "unchanged_graph_and_arrival", "same_pair_overlaps", "addresses_diagnosis_ids",
                "affected_population", "decision_status", "decision_note",
                "additional_food_gaps_vs_previous_package", "lost_food_gaps_vs_previous_package",
            )}
            need(pkg["kind"] in ("existing_walk_choices", "hypothetical_food_service")
                 and bool(string(pkg["id"])) and set(pkg["site_ids"] or []).issubset(ids),
                 "Invalid portfolio package")
            pkg["coverage"] = compiled_coverage(plan["coverage"])
            pkg["routing_scenarios"] = [
                {"id": a.get("id"), "title": a.get("title")} for a in plan.get("routing_scenarios", [])
            ]
            packages.append(pkg)
        need(len({p["id"] for p in packages}) == len(packages), "Duplicate portfolio package ID")
        gains = []
        for f in (block.get("map") or {}).get("features", []):
            prop, geom = f.get("properties") or {}, f.get("geometry") or {}
            if prop.get("baseline_food") is None:
                continue
            need(geom.get("type") == "Point" and coordinate(geom.get("coordinates")),
                 "Invalid model gain point")
            gains.append({"id": prop.get("id"), "baseline_food": prop["baseline_food"],
                          "coords": geom["coordinates"], "label": prop.get("name") or prop.get("label")})
        diagnostics = [{k: row.get(k) for k in (
            "id", "kind", "label", "baseline_count", "denominator", "verification",
        )} for row in block.get("diagnostics", [])]
        diagnose = []
        for f in (block.get("diagnosis_map") or {}).get("features", []):
            prop, geom = f.get("properties") or {}, f.get("geometry") or {}
            if geom.get("type") == "Point" and coordinate(geom.get("coordinates")):
                diagnose.append({"id": prop.get("id"), "label": prop.get("name"), "coords": geom["coordinates"],
                                 "diagnoses": prop.get("diagnosis_ids") or []})
        result.append({k: block.get(k) for k in (
            "status", "reason", "food_portfolio_status", "eligible_site_count", "fixed_landmark_count",
            "portfolio_code_sha256", "limits", "site_policy",
        )} | {"city_id": city["id"], "source_report_sha256": city["report_sha256"],
              "artifact_sha256": file_sha, "packages": packages, "candidate_sites": candidates,
              "gains": gains, "diagnostics": diagnostics, "diagnosis_points": diagnose})
    need(len({x["city_id"] for x in result}) == len(result), "Duplicate portfolio city")
    return {"status": "available", "cities": result}


def pack(manifest, specs=(), portfolio_specs=()):
    config = json.loads(manifest.read_text(encoding="utf-8-sig"))
    entries = config.get("cities")
    need(isinstance(entries, list) and 1 <= len(entries) <= 40, "Invalid city cohort")
    need(bool(https_url(config.get("method_url"))), "Expected an approved HTTPS method URL")
    cities = {}
    for entry in entries:
        slug = entry["slug"]
        city = entry["city"]
        need(isinstance(slug, str) and SLUG.fullmatch(slug) and isinstance(city, str)
             and city.strip() and slug.replace("-", "_") not in cities, "Invalid or duplicate city slug")
        report = pinned_object((manifest.parent / entry["report"]).resolve(), entry["sha256"])
        data = summary_row(entry, report)
        cities[data["id"]] = data
    sample = next(iter(cities.values()))
    need(len({c["name"] for c in cities.values()}) == len(cities) and all(
        all(c[k] == sample[k] for k in ("as_of", "pbf_sha256", "method", "thresholds", "input_kind"))
        for c in cities.values()), "City comparison requires an identical snapshot, method and thresholds")
    loaded = {k: (pinned_object(Path(v[0]).resolve(), v[1]), v[1]) for k, v in specs if v is not None}
    extra = [(pinned_object(Path(v[0]).resolve(), v[1]), v[1]) for v in portfolio_specs]
    def raw(key):
        return loaded.get(key, (None, None))[0]
    road = regional_section(raw("regional"), cities, sample["as_of"], sample["pbf_sha256"])
    road["proxy_sensitivity"] = proxy_sensitivity(
        raw("proxy-sensitivity"), raw("regional"), loaded.get("regional", (None,None))[1], sample["as_of"])
    return {
        "cities": list(cities.values()), "snapshot": sample["as_of"],
        "method": sample["method"], "pbf_sha256": sample["pbf_sha256"],
        "thresholds": sample["thresholds"], "method_url": config["method_url"],
        "regional": road,
        "timetable": timetable_section(raw("timetable"), cities),
        "portfolios": portfolio_section(extra, cities),
        "artifact_sha256": {k: v[1] for k, v in loaded.items()},
    }


def make_html(data, template=None, js=None):
    if template is None:
        template = (HERE / "regional_template.html").read_text(encoding="utf-8")
    if js is None:
        js = (HERE / "regional_app.js").read_text(encoding="utf-8")
    body = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    body = body.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    need(template.count(MARKER) == 1 and template.count("/* REGIONAL_APP */") == 1
         and "</script" not in js.lower(), "Incompatible regional template")
    # These links also work with JavaScript disabled and only target existing city paths.
    noscript = "".join(f'<li><a href="../cities/{c["page"]}.html">{escape(c["name"])}</a></li>'
                       for c in data["cities"])
    return (template.replace(MARKER, MARKER.replace("{}", body, 1), 1)
            .replace("/* REGIONAL_APP */", js, 1).replace("<!-- CITY_LINKS -->", noscript, 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="Fresh overlay root; writes regional/index.html only")
    for option in ("regional", "timetable", "proxy-sensitivity"):
        parser.add_argument(f"--{option}", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--portfolio", action="append", default=[], nargs=2, metavar=("PATH", "SHA256"))
    args = parser.parse_args()
    try:
        need(not args.out.exists(), "Use a fresh output directory")
        data = pack(args.manifest, ((k, getattr(args, k.replace("-", "_"))) for k in
                                    ("regional", "timetable", "proxy-sensitivity")), args.portfolio)
        html = make_html(data)
        target = args.out / "regional" / "index.html"
        target.parent.mkdir(parents=True)
        target.write_text(html, encoding="utf-8")
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
