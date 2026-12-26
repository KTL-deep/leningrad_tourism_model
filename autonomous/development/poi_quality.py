"""Audit existing OSM role records; an attached POI does not imply a verified entrance."""
from __future__ import annotations

from collections import defaultdict
from math import asin, cos, isfinite, radians, sin, sqrt
from re import fullmatch

ROLES = ("arrival", "attraction", "food", "service")
DIRECT = "mapped_network_node"
CONDITIONAL = "conditional_nearby_node"
KNOWN_AXIS = {"within", "beyond", "no_path"}


def osm_id(value):
    return isinstance(value, str) and fullmatch(r"(?:node|way|relation)/[1-9][0-9]*", value) is not None


def coordinates(xy):
    if (not isinstance(xy, (tuple, list)) or len(xy) != 2 or
        any(type(n) not in (int, float) or not isfinite(n) for n in xy) or
        abs(xy[0]) > 180 or abs(xy[1]) > 90):
        return None
    return list(xy)


def straight_m(a, b):
    """Spherical great-circle separation for diagnostics, never a walking distance."""
    if coordinates(a) is None or coordinates(b) is None:
        return None
    lon, lat, lon2, lat2 = map(radians, (*a, *b))
    h = sin((lat2-lat)/2)**2 + cos(lat)*cos(lat2)*sin((lon2-lon)/2)**2
    return round(12_742_017.6 * asin(sqrt(min(1.0, h))), 1)


def _kind(role, tags):
    for k in {"arrival": ("railway", "amenity", "public_transport", "highway"),
              "attraction": ("tourism", "historic", "leisure", "natural"),
              "food": ("amenity",), "service": ("amenity", "tourism")}[role]:
        if tags.get(k) and tags[k] not in ("no", "disused"):
            return f"{k}={tags[k]}"
    return "type_not_supplied"


def verified_poi_layer(report, path):
    """Read optional original extraction bytes, never borrow another city's/date's tags."""
    import hashlib
    import json
    from shapely.geometry import Point, shape

    source = report.get("sources", {}).get("poi", {})
    if path.stat().st_size != source.get("size"):
        raise ValueError("POI layer size mismatch")
    expected = source.get("sha256")
    raw = path.read_bytes()
    if not expected or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("POI layer SHA256 mismatch")
    polygon = shape(report["boundary"]["geometry"])
    if polygon.is_empty or not polygon.is_valid or polygon.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("Invalid source city boundary")
    tags, outer = {}, []
    for line in raw.splitlines():
        f = json.loads(line)
        oid, props, g = f["id"], f["properties"], f.get("geometry") or {}
        if oid in tags or not osm_id(oid):
            raise ValueError("Invalid source attribute identity")
        attrs = props.get("tags", {})
        tags[oid] = attrs
        if g.get("type") != "Point" or coordinates(g.get("coordinates")) is None:
            continue
        if polygon.covers(Point(g["coordinates"])) or attrs.get("access") in ("private","no") or any(
                attrs.get(k) == "yes" for k in ("disused", "abandoned")):
            continue
        # The verified extractor clipped this point layer to the analysis envelope.
        # The primary city pipeline predates outer services and did not attach them.
        roles = []
        if (attrs.get("railway") in ("station","halt","tram_stop") or attrs.get("highway") == "bus_stop"
            or attrs.get("public_transport") in ("station","platform","stop_position")
            or attrs.get("amenity") in ("bus_station","ferry_terminal")):
            roles.append("arrival")
        if attrs.get("amenity") in ("restaurant","cafe","fast_food","food_court"):
            roles.append("food")
        if attrs.get("amenity") in ("drinking_water","toilets"):
            roles.append("service")
        for role in roles:
            outer.append({"id":oid,"role":role,"kind":_kind(role,attrs),"xy":g["coordinates"],
                          "scope":"outside_city_inside_extraction","routing_status":"not_computed"})
    return tags, sorted(outer, key=lambda r:(r["role"], r["id"]))


def quality_rows(report, anchors=(), *, poi_layer=None):
    features = report.get("city_development", {}).get("map", {}).get("features")
    if not isinstance(features, list):
        raise ValueError("City map POI features not supplied; cannot construct an empty cohort")
    anchor_tags = {(a["role"], a["id"]): a.get("hours_tag") for a in anchors}
    raw_tags, outer = verified_poi_layer(report, poi_layer) if poi_layer is not None else ({}, [])
    seen, groups, rows = set(), defaultdict(list), []
    for f in features:
        p = f.get("properties", {})
        role, oid = p.get("role"), p.get("id")
        if role not in ROLES:
            continue
        if not osm_id(oid) or (role, oid) in seen:
            raise ValueError(f"Invalid or duplicate POI role identity: {role}/{oid}")
        seen.add((role, oid))
        if poi_layer is not None and oid not in raw_tags:
            raise ValueError(f"City map POI absent from verified layer: {oid}")
        tags = raw_tags.get(oid, p.get("tags") or {})
        name = p.get("name")
        named = bool(isinstance(name, str) and name.strip() and name.strip() != oid)
        xy = coordinates(p.get("coordinate") or f.get("geometry", {}).get("coordinates"))
        node, status = p.get("node_id"), p.get("status", "unknown")
        attached = (type(node) is int and node > 0 and status in (DIRECT, CONDITIONAL))
        if (node is not None or status in (DIRECT, CONDITIONAL)) and not attached:
            raise ValueError(f"Inconsistent node/attachment: {oid} ({role})")
        reason = p.get("reason")
        record = {"role": role, "id": oid, "name": name, "named": named,
                  "kind": _kind(role, tags), "xy": xy, "graph_node_id": node,
                  "offset_m": p.get("offset_m"), "attachment": status, "attached": attached,
                  "attachment_reason": reason, "entrance": "not_verified",
                  "approach_barriers": "not_surveyed", "source_scope": "city_report",
                  "hours_tag": tags.get("opening_hours") or anchor_tags.get((role, oid)),
                  "arrival_axis": p.get("assessment_from_arrival", p.get("arrival_status")),
                  "food_axis": p.get("assessment_to_food", p.get("food_status"))}
        rows.append(record)
        if named and xy is not None:
            # Candidate only; never merge a node and a way or their hours on this basis.
            groups[("same_name_and_coordinate", role, name.strip().casefold(), *xy)].append(oid)
        for tag in ("wikidata", "wikipedia"):
            if tags.get(tag):
                groups[("shared_reference", role, tag, str(tags[tag]))].append(oid)
    groups_out = [{"basis": k[0], "role": k[1], "ids": sorted(ids)}
                  for k, ids in sorted(groups.items()) if len(ids) > 1]
    return {"rows": sorted(rows, key=lambda x: (x["role"], x["id"])),
            "possible_duplicate_groups": groups_out,
            "external_belt_inventory": "mapped_not_routed" if poi_layer is not None else "not_supplied_by_city_report",
            "outer_service_and_arrival_rows": outer, "full_tags_supplied": poi_layer is not None,
            "entrance_verification": "not_supplied", "barrier_survey": "not_supplied",
            "duplicate_policy": "flag_only_no_records_merged"}


def coverage_metrics(rows, fixed_ids):
    by_id = {r["id"]: r for r in rows if r["role"] == "attraction"}
    if (not isinstance(fixed_ids, list) or set(fixed_ids) != set(by_id) or
            len(fixed_ids) != len(by_id)):
        raise ValueError("Fixed landmark population differs from city attraction IDs")
    ids = sorted(fixed_ids)
    attached = [i for i in ids if by_id[i]["attached"]]
    result = {}
    for key, axes in (("from_arrival", ("arrival_axis",)), ("to_food", ("food_axis",)),
                      ("both_within", ("arrival_axis", "food_axis"))):
        known = [i for i in attached if all(by_id[i][a] in KNOWN_AXIS for a in axes)]
        within = [i for i in known if all(by_id[i][a] == "within" for a in axes)]
        result[key] = {"unit": "OSM_landmark_records", "n_all": len(ids),
                       "n_attached": len(attached), "n_known": len(known), "n_within": len(within),
                       "known_ids": known, "within_ids": within,
                       "unknown_ids": sorted(set(ids)-set(known)),
                       "unknown_reason": "unattached_or_axis_not_supplied" if len(known)<len(ids) else None}
    return {"all_ids": ids, "attached_ids": attached, "coverage": result,
            "direct_ids": [i for i in ids if by_id[i]["attachment"] == DIRECT],
            "conditional_ids": [i for i in ids if by_id[i]["attachment"] == CONDITIONAL],
            "unit": "OSM_landmark_records_not_visitors"}
