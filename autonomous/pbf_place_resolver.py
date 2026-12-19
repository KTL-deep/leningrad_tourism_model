"""Resolve a named city polygon from one local OSM PBF, without geocoding APIs."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import re
from pathlib import Path
import sys
import unicodedata


class PlaceResolutionError(ValueError):
    def __init__(self, reason, candidates=()):
        super().__init__(reason)
        self.candidates = tuple(candidates)


@dataclass(frozen=True)
class Relation:
    id: int
    tags: dict
    members: tuple


@dataclass(frozen=True)
class ResolvedPlace:
    name: str
    relation_id: int
    geometry: object
    place: str
    boundary: str | None
    region_name: str
    region_relation_id: int
    place_node_id: int | None
    place_node_classification: str | None
    classification_status: str
    tags: dict

    def feature(self):
        from shapely.geometry import mapping
        return {"type": "Feature", "id": f"relation/{self.relation_id}",
                "geometry": mapping(self.geometry),
                "properties": {"name": self.name, "relation_id": self.relation_id,
                               "place": self.place, "boundary": self.boundary,
                               "geometry_kind": "osm_administrative_boundary" if self.boundary == "administrative" else "osm_settlement_outline",
                               "place_node_id": self.place_node_id,
                               "place_node_classification": self.place_node_classification,
                               "relation_place_classification": self.tags.get("place"),
                               "classification_status": self.classification_status,
                               "region": self.region_name, "region_relation_id": self.region_relation_id,
                               "osm_tags": self.tags, "crs": "EPSG:4326"}}


def _key(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _matches(tags, value):
    return any(_key(tags.get(k, "")) == value for k in ("name", "name:ru"))


def _describe(r, status):
    return {"relation_id": r.id, "name": r.tags.get("name"),
            "name_ru": r.tags.get("name:ru"), "admin_level": r.tags.get("admin_level"),
            "place": r.tags.get("place"), "status": status}


def _members(r):
    result = {"outer": [], "inner": []}
    for typ, ref, role in r.members:
        if role in {"admin_centre", "label", "subarea"}:
            continue
        if typ == "w" and role in {"outer", "inner", ""}:
            result[role or "outer"].append(ref)
        else:
            raise PlaceResolutionError(f"relation/{r.id}: unsupported member {typ}/{ref} role={role!r}")
    refs = result["outer"] + result["inner"]
    if not result["outer"] or len(set(refs)) != len(refs):
        raise PlaceResolutionError(f"relation/{r.id}: no outer or repeated ring members")
    return result


def _rings(refs, ways, coords):
    from shapely.geometry import Polygon
    paths = {}
    endpoints = {}
    for ref in refs:
        line = ways.get(ref, ())
        if len(line) < 2:
            raise PlaceResolutionError(f"missing or incomplete way/{ref}")
        line = tuple(line)
        paths[ref] = line
        if line[0] != line[-1]:
            for n in (line[0], line[-1]):
                endpoints.setdefault(n, []).append(ref)
    if any(len(incidence) != 2 for incidence in endpoints.values()):
        raise PlaceResolutionError("boundary is not a set of closed rings by OSM node ID")
    all_rings = []
    while paths:
        ref, line = paths.popitem()
        chain = list(line)
        while chain[-1] != chain[0]:
            candidates = [i for i in endpoints.get(chain[-1], ()) if i in paths]
            if len(candidates) != 1:
                raise PlaceResolutionError("cannot close boundary without inventing a link")
            line = paths.pop(candidates[0])
            if line[0] != chain[-1]:
                line = line[::-1]
            chain.extend(line[1:])
        if len(chain) < 4 or len(set(chain[:-1])) != len(chain) - 1:
            raise PlaceResolutionError(f"ring containing way/{ref} has degenerate topology")
        try:
            polygon = Polygon([coords[n] for n in chain])
        except KeyError as exc:
            raise PlaceResolutionError(f"missing boundary node/{exc.args[0]}") from exc
        if polygon.is_empty or not polygon.is_valid or polygon.area <= 0:
            raise PlaceResolutionError(f"ring containing way/{ref} is invalid")
        all_rings.append(polygon)
    return all_rings


def _geometry(r, ways, coords):
    from shapely.geometry import MultiPolygon, Polygon
    members = _members(r)
    outer, inner = (_rings(members[role], ways, coords) for role in ("outer", "inner"))
    holes = [[] for _ in outer]
    for hole in inner:
        hosts = [i for i, shell in enumerate(outer)
                 if shell.contains(hole) and shell.boundary.disjoint(hole.boundary)]
        if not hosts:
            raise PlaceResolutionError("inner ring does not fit inside an outer ring")
        hosts.sort(key=lambda i: outer[i].area)
        holes[hosts[0]].append(hole.exterior.coords)
    parts = [Polygon(p.exterior.coords, holes[i]) for i, p in enumerate(outer)]
    result = parts[0] if len(parts) == 1 else MultiPolygon(parts)
    if result.is_empty or not result.is_valid:
        raise PlaceResolutionError("OSM boundary has invalid polygon/multipolygon topology")
    return result


def _scan(path, city_key, region_key):
    import osmium
    types = osmium.osm
    source = osmium.io.File(str(path), "pbf")
    regions, cities, unverified_city_nodes = [], [], {}
    candidate_filter = osmium.filter.KeyFilter("boundary", "place")
    for obj in osmium.FileProcessor(source, types.RELATION).with_filter(candidate_filter):
        tags = dict(obj.tags)
        is_administrative = tags.get("boundary") == "administrative"
        has_settlement_place = tags.get("place") in {"city", "town"}
        is_settlement_outline = has_settlement_place and (
            (not tags.get("boundary") and tags.get("type") == "multipolygon")
            or (tags.get("boundary") == "place" and tags.get("type") == "boundary"))
        is_region = is_administrative and _matches(tags, region_key)
        is_city = (is_administrative or is_settlement_outline) and _matches(tags, city_key)
        if not (is_region or is_city):
            continue
        r = Relation(obj.id, tags, tuple((m.type, m.ref, m.role) for m in obj.members))
        (regions if is_region else cities).append(r)
    if len(regions) != 1:
        raise PlaceResolutionError("need exactly one exact-name administrative region in this PBF",
                                   [_describe(r, "region_candidate") for r in regions])
    if not cities:
        raise PlaceResolutionError("no exact-name administrative city or settlement polygon relation in this PBF")
    region = regions[0]
    way_refs = {ref for r in [region, *cities] for typ, ref, role in r.members
                if typ == "w" and role in ("outer", "inner", "")}
    if not way_refs:
        raise PlaceResolutionError("no candidate boundary ways")
    ways = {o.id: tuple(n.ref for n in o.nodes)
            for o in osmium.FileProcessor(source, types.WAY).with_filter(osmium.filter.IdFilter(way_refs))}
    nodes = set().union(*(set(ns) for ns in ways.values()))
    linked = {ref for r in cities for typ, ref, role in r.members
              if typ == "n" and role in ("admin_centre", "label")}
    # Exact-name city/town nodes identify the place; they never create a polygon.
    coords = {}
    processor = osmium.FileProcessor(source, types.NODE)
    processor = processor.with_filter(osmium.filter.IdFilter(nodes | linked))
    for obj in processor:
        if not obj.location.valid():
            continue
        xy = (obj.location.lon, obj.location.lat)
        if obj.id in nodes:
            coords[obj.id] = xy
        if obj.id in linked:
            tags = dict(obj.tags)
            if _matches(tags, city_key) and tags.get("place") in {"city", "town"}:
                unverified_city_nodes[obj.id] = (xy, tags["place"])
    return region, cities, ways, coords, unverified_city_nodes


def _select(region, cities, ways, coords, place_nodes):
    from shapely.geometry import Point
    try:
        g_region = _geometry(region, ways, coords)
    except PlaceResolutionError as exc:
        raise PlaceResolutionError(f"region boundary not verified: {exc}",
                                   [_describe(region, "region_boundary_invalid")]) from exc
    eligible = []
    results = []
    unresolved = False
    for r in sorted(cities, key=lambda x: x.id):
        try:
            geometry = _geometry(r, ways, coords)
        except PlaceResolutionError as exc:
            unresolved = True
            results.append(_describe(r, f"invalid_boundary: {exc}"))
            continue
        if g_region.disjoint(geometry):
            results.append(_describe(r, "outside_region"))
            continue
        if not g_region.covers(geometry):
            unresolved = True
            results.append(_describe(r, "intersects_but_not_contained_by_region"))
            continue
        linked = {ref for typ, ref, role in r.members if typ == "n" and role in ("label", "admin_centre")
                  and ref in place_nodes}
        if any(not geometry.covers(Point(*place_nodes[ref][0])) for ref in linked):
            unresolved = True
            results.append(_describe(r, "linked_exact_place_outside_city_boundary"))
            continue
        place = r.tags.get("place")
        if len(linked) > 1:
            unresolved = True
            results.append(_describe(r, "ambiguous_linked_place_nodes"))
            continue
        node_id = next(iter(linked), None)
        node_place = place_nodes[node_id][1] if node_id is not None else None
        if r.tags.get("boundary") == "place" and node_id is None:
            unresolved = True
            results.append(_describe(r, "place_boundary_requires_exact_contained_linked_node"))
            continue
        classification_status = "relation_only"
        if place not in {"city", "town"}:
            if node_id is None:
                unresolved = True
                results.append(_describe(r, "no_city_or_town_tag_or_exact_linked_place"))
                continue
            place = node_place
            classification_status = "linked_place_only"
        elif node_place is not None:
            classification_status = "matching_city_town_tags" if node_place == place else "conflicting_city_town_tags"
        results.append(_describe(r, "eligible"))
        eligible.append(ResolvedPlace(r.tags.get("name") or r.tags["name:ru"], r.id, geometry, place,
                                      r.tags.get("boundary"), region.tags.get("name") or region.tags["name:ru"],
                                      region.id, node_id, node_place, classification_status, r.tags))
    if unresolved or len(eligible) != 1:
        raise PlaceResolutionError("city identification is ambiguous or incomplete; no polygon selected", results)
    return eligible[0]


def resolve_place(pbf: str | Path, city_name: str, *, region_name="Ленинградская область") -> ResolvedPlace:
    """Return one verified OSM city polygon in EPSG:4326, with its source geometry type.

    Exact match means case-folded NFC, normalized spaces, no fuzzy or prefix lookup.
    Refuses partial coverage, unnamed authorities, and same-name administrative ambiguity.
    """
    path = Path(pbf).resolve()
    if not path.is_file() or not re.search(r"\.osm\.pbf(?:\.[0-9a-f]{64})?\Z", path.name.lower()):
        raise PlaceResolutionError("provide a complete local .osm.pbf file")
    city_key, region_key = _key(city_name), _key(region_name)
    if not city_key or not region_key or city_key == region_key:
        raise PlaceResolutionError("city and region must be distinct exact names")
    try:
        return _select(*_scan(path, city_key, region_key))
    except (ImportError, OSError, RuntimeError) as exc:
        raise PlaceResolutionError(f"PBF could not be processed: {exc}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pbf", required=True)
    parser.add_argument("--city", required=True)
    parser.add_argument("--region", default="Ленинградская область")
    args = parser.parse_args()
    try:
        result = resolve_place(args.pbf, args.city, region_name=args.region).feature()
    except PlaceResolutionError as exc:
        print(json.dumps({"error": str(exc), "candidates": exc.candidates}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
