"""One-city, deterministic OSM-only V3 assessment using the repository's E03 archive.

Run with the repository's Python environment. No AI, document analysis, or
operator/status registry is involved. Requires a V2 E03 collector and reader.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
from importlib import import_module
import json
from math import cos, isfinite, radians
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unicodedata

import network_diagnostics

METHOD_ID = "lf-travel-nodes-spatial-v3"
REGION = "Ленинградская область"
MINUTES = 15
MAX_AGE_DAYS = 30
MAX_HOUR_FUTURE_SKEW = 1
ROLES = ("arrival", "attraction", "food", "service")
FOOD_AMENITIES = {"cafe", "restaurant", "fast_food", "food_court"}
SERVICE_AMENITIES = {"toilets", "drinking_water"}
ARRIVAL_RAIL = {"station", "halt", "tram_stop"}
LANDMARK_TOURISM = {"attraction", "museum", "gallery", "viewpoint", "artwork", "zoo", "theme_park"}
LANDMARK_LEISURE = {"park", "garden", "nature_reserve"}
ID_RE = {n: re.compile(r"[a-f0-9]{%s}\Z" % n) for n in (32, 64)}


class RunError(ValueError):
    """Analysis cannot safely be represented as valid."""


def need(ok, message):
    if not ok:
        raise RunError(message)


def good_id(value, size):
    return isinstance(value, str) and bool(ID_RE[size].fullmatch(value))


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", str(text)).casefold().replace("ё", "е").split())


def record_id(obj, role, size=64):
    value = obj.get(role)
    need(good_id(value, size), f"Invalid or missing {role}")
    return value


def finite_number(n):
    return type(n) in (float, int) and isfinite(n)


def as_utc(value, label):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("timezone missing")
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError) as exc:
        raise RunError(f"Missing or malformed {label}") from exc


def timestamp(dt):
    return dt.isoformat().replace("+00:00", "Z")


def optional_import(name):
    try:
        return import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return None
        raise


def bound_repository(repo):
    repo = repo.resolve(strict=True)
    for path in ("scripts/collect_territory.py", "src/presentation/results.py", "src/pipeline/walking_accessibility.py"):
        need((repo / path).is_file(), f"Not a compatible repository: missing {path}")
    # Runner is a standalone CLI; imports below must come from the selected checkout.
    for package in ("src", "scripts"):
        need(package not in sys.modules, "Import repository modules only in a clean Python process")
    sys.path.insert(0, str(repo))
    return repo


def collect_id(collector, city, store):
    def unavailable(_area, *_args, **_kwargs):
        return SimpleNamespace(status="excluded", reason="disabled_spatial_only",
                               statistics=(), snapshot_ids=(), requests=(), candidate=None,
                               parser_version="spatial-only-v1")
    collected = []
    name = f"{city}, {REGION}, Россия"
    code = collector.main([name, "--store", str(store)],
                          statistics_adapter=SimpleNamespace(discover=unavailable),
                          result_callback=collected.append)
    need(code == 0 and len(collected) == 1, "E03 collection failed")
    result = collected[0]
    need(result.get("collection_status") == "succeeded" and
         result.get("required_spatial_inputs_collected") is True,
         "E03 collection did not verify spatial inputs")
    return record_id(result, "run_manifest_id", 32)


def verified_view(view, run_id, city, walk_pipeline, now, max_age_days, live):
    manifest = view["run"]
    area_id = record_id(manifest, "area_id")
    need(manifest.get("run_id") == run_id, "Run view is not bound to the requested run")
    need(manifest.get("status") in ("partial", "succeeded"), "Spatial archive is not usable")
    area = view["collection"]["study_area"]
    need(area.get("area_id") == area_id, "Run and spatial boundary differ")
    city_name = area["name"].split(",", 1)[0].strip()
    need(bool(city_name) and normalize(REGION) in {normalize(x) for x in area.get("jurisdictions", [])},
         "Resolved settlement is outside the supported region")
    if city is not None:
        need(normalize(city_name) == normalize(city),
             f"Name mismatch: requested {city!r}, resolved {city_name!r}")
    layers, raw = walk_pipeline._source_inputs(view)
    raw_snapshot = {"snapshot_id": record_id(raw, "snapshot_id"), "sha256": record_id(raw, "content_hash")}
    inputs = {}
    for kind in ("network", "poi"):
        need(view[kind].get("type") == "FeatureCollection" and
             isinstance(view[kind].get("features"), list), f"Missing verified {kind} features")
        inputs[kind] = {"snapshot_id": record_id(layers[kind], "snapshot_id"),
                        "sha256": record_id(layers[kind], "sha256")}
    network_prov = view["network"].get("provenance", {})
    # Do not use retrieval time as a substitute for source freshness.
    osm_at = as_utc(network_prov.get("osm_base_timestamp"), "OSM base timestamp")
    poi_at = view["poi"].get("provenance", {}).get("osm_base_timestamp")
    if poi_at:
        need(as_utc(poi_at, "POI base timestamp") == osm_at, "OSM network and POI dates differ")
    age_seconds = (now - osm_at).total_seconds()
    need(age_seconds >= -MAX_HOUR_FUTURE_SKEW * 3600, "Spatial snapshot is in the future")
    fresh = age_seconds <= max_age_days * 86400
    need(not live or fresh, "Live OSM snapshot is older than the chosen freshness limit")
    need(bool(view["network"]["features"]), "Spatial network is empty")
    return area_id, city_name, area, inputs, raw_snapshot, {
        "osm_timestamp": timestamp(osm_at),
        "status": "fresh" if fresh else "stale_archive",
        "max_age_days": max_age_days,
    }


def _feature(role, geometry, **props):
    return {"type": "Feature", "geometry": geometry,
            "properties": dict(props, layer=role, role=role)}


# Context is a display layer, never a substitute for exact route arcs.
_ROAD_CLASS = {k: i for i, k in enumerate((
    "motorway", "trunk", "primary", "secondary", "tertiary",
    "residential", "living_street", "unclassified", "pedestrian",
    "footway", "path", "steps", "cycleway", "service",
))}


def _position(value):
    return (isinstance(value, (tuple, list)) and len(value) == 2 and
            all(finite_number(x) for x in value) and
            abs(value[0]) <= 180 and abs(value[1]) <= 90)


def _positions_nested(value):
    if _position(value):
        yield value
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _positions_nested(child)


def _road_context(network, boundary, max_lines=2500, max_vertices=60000):
    """Bounded, deterministic context near the city; keep original vertices.

    No raster tiles, API calls or implied public pedestrian access. A heavily
    fragmented or unusually long road is skipped rather than drawn wrongly.
    """
    poly = list(_positions_nested(boundary.get("coordinates")))
    if not poly:
        return [], {"features": 0, "vertices": 0, "candidates": 0, "truncated": False}
    west, east = min(p[0] for p in poly), max(p[0] for p in poly)
    south, north = min(p[1] for p in poly), max(p[1] for p in poly)
    mx = (west + east) / 2
    my = (south + north) / 2
    lon_weight = cos(radians(my))
    ordered = []
    for f in network["features"]:
        g = f.get("geometry") or {}
        coords = g.get("coordinates")
        tags = (f.get("properties") or {}).get("tags") or {}
        kind = tags.get("highway")
        if kind in _ROAD_CLASS:
            priority = _ROAD_CLASS[kind]
        elif isinstance(kind, str) and kind.endswith("_link") and kind[:-5] in _ROAD_CLASS:
            priority = _ROAD_CLASS[kind[:-5]]
        else:
            continue
        name = " ".join(tags.get("name", "").split())[:120]
        if priority > 4 and not name:
            continue
        if g.get("type") != "LineString" or not isinstance(coords, list) or not 2 <= len(coords) <= 512:
            continue
        if not all(_position(x) for x in coords):
            continue
        xs, ys = zip(*coords)
        if max(xs) < west or min(xs) > east or max(ys) < south or min(ys) > north:
            continue
        central = ((sum(xs)/len(xs) - mx) * lon_weight)**2 + (sum(ys)/len(ys) - my)**2
        ordered.append((priority >= 5, priority if priority < 5 else 0, central,
                        str(f["id"]), kind, name, coords))
    ordered.sort(key=lambda i: i[:4])
    total = 0
    out = []
    for minor, _, _, ident, kind, name, coords in ordered:
        if len(out) >= max_lines or total + len(coords) > max_vertices:
            break
        total += len(coords)
        out.append(_feature("street_context" if minor else "major_street_context",
                            {"type":"LineString","coordinates":coords},
                            id=ident, name=name, highway=kind, contextual_only=True))
    return out, {"features":len(out), "vertices":total, "candidates":len(ordered),
                 "truncated":len(out) < len(ordered), "attribution":"© OpenStreetMap contributors"}


def _roles(tags):
    highway, railway, public_transport = (tags.get(k) for k in ("highway", "railway", "public_transport"))
    if (highway == "bus_stop" or railway in ARRIVAL_RAIL or
            public_transport in ("station", "platform", "stop_position") or
            tags.get("amenity") in ("bus_station", "ferry_terminal")):
        yield "arrival"
    if tags.get("tourism") in LANDMARK_TOURISM or tags.get("leisure") in LANDMARK_LEISURE or (
            tags.get("historic") not in (None, "", "no")):
        yield "attraction"
    if tags.get("amenity") in FOOD_AMENITIES:
        yield "food"
    if tags.get("amenity") in SERVICE_AMENITIES:
        yield "service"


def _attach_fallback(walking, graph, coords):
    # Reuse V2's exact eligible snap checks with a latitude index (filter is conservative).
    data = sorted((float(graph.nodes[i]["coordinate"][1]), i) for i in graph.nodes)
    lats = [a for a, _ in data]
    delta = walking.SNAP_LIMIT_M / 100_000
    @lru_cache(maxsize=8192)
    def indexes(lat):
        return [i for _, i in data[bisect_left(lats, lat - delta):bisect_right(lats, lat + delta)]]
    def attach(feature):
        p = feature.get("geometry")
        if not p or p.get("type") != "Point":
            return {"node_id": None, "status": "unknown", "reason": "missing_point"}
        subset = indexes(float(p["coordinates"][1]))
        direct = feature["properties"].get("osm_id")
        if direct in graph and direct not in subset:
            subset = [direct, *subset]
        return walking.attach(graph.subgraph(subset), feature, coords)
    return attach


def _coverage_status(time_s, *, comparable):
    if time_s is None:
        return "no_path" if comparable else "unknown"
    if not finite_number(time_s) or time_s < 0:
        return "unknown"
    return "within" if time_s <= MINUTES * 60 else "beyond"


def _fallback(area, features, graph, coords, walking, attach):
    from shapely.geometry import Point, shape
    import networkx as nx
    geom = area["request_geometry"]
    city = shape(geom)
    need(not city.is_empty and city.is_valid and city.geom_type in ("Polygon", "MultiPolygon"),
         "Missing valid city footprint")
    origin = city.centroid
    groups = {r: [] for r in ROLES}
    marks = [_feature("boundary", geom, name=area["name"])]
    for key, f in sorted(features.items()):
        g = f.get("geometry")
        if not g or g.get("type") != "Point":
            continue
        a, b = g["coordinates"]
        need(finite_number(a) and finite_number(b) and abs(a) <= 180 and abs(b) <= 90, "Invalid POI coordinates")
        if not city.covers(Point(a, b)):
            continue
        props = f["properties"]
        tags = props.get("tags", {})
        if tags.get("access") in ("no", "private") or tags.get("disused") == "yes" or tags.get("abandoned") == "yes":
            continue
        roles = tuple(_roles(tags))
        if not roles:
            continue
        fit = attach(f)
        x = int((a - origin.x) * cos(radians(origin.y)) * 111.195 // 1)
        y = int((b - origin.y) * 111.195 // 1)
        for role in roles:
            row = dict(id=key, name=tags.get("name") or key, node_id=fit["node_id"],
                       offset_m=fit.get("offset_m"), status=fit.get("status"),
                       reason=fit.get("reason"), cell=f"{x},{y}", coordinate=[a, b])
            groups[role].append(row)
            marks.append(_feature(role, g, **row))
    attached = {role: {p["node_id"] for p in rows if p["node_id"] is not None and p["node_id"] in graph}
                for role, rows in groups.items()}
    landmarks = groups["attraction"]
    linked = [x for x in landmarks if x["node_id"] in attached["attraction"]]
    access = nx.multi_source_dijkstra_path_length(graph, attached["arrival"], weight="travel_time_s") if attached["arrival"] else None
    meals = nx.multi_source_dijkstra_path_length(graph.reverse(copy=False), attached["food"], weight="travel_time_s") if attached["food"] else None
    coverage = lambda table: sum(table.get(p["node_id"], float("inf")) <= MINUTES * 60 for p in linked) if table is not None and linked else None
    access_count, food_count = coverage(access), coverage(meals)
    access_times = [access[p["node_id"]] for p in linked if access is not None and p["node_id"] in access]
    cells = Counter(x["cell"] for x in landmarks)
    base = [
        _metric("arrival_covered", "Ориентиры в 15 минутах от узлов прибытия", access_count, "шт."),
        _metric("arrival_mean", "Среднее время среди достижимых ориентиров",
                round(sum(access_times) / (60 * len(access_times)), 3) if access_times else None, "мин"),
        _metric("food_covered", "Ориентиры в 15 минутах ходьбы от питания", food_count, "шт.")]
    for feature in marks:
        f = feature["properties"]
        if f["role"] != "attraction":
            continue
        for kind, table in (("arrival", access), ("food", meals)):
            t = table.get(f["node_id"]) if table is not None and f["node_id"] is not None else None
            f[kind + "_minutes"] = round(t / 60, 3) if t is not None else None
            f[kind + "_status"] = _coverage_status(t, comparable=table is not None and f["node_id"] is not None)
    diag = [
        _block("resources", "Ресурсы и распределение ориентиров",
               _metric("attractions", "Ориентиры OSM", len(landmarks), "шт.", "osm_observation"),
               _metric("cells", "Ориентиры размещены в ячейках ≈ 1 км²", len(cells), "шт."),
               _metric("linked", "Привязаны к сети", len(linked), "шт."),
               _metric("unlinked", "Без привязки", len(landmarks) - len(linked), "шт.")),
        _block("access", "Прибытие и пешеходная сеть",
               _metric("stations", "Узлы и посадочные точки OSM", len(groups["arrival"]), "шт.", "osm_observation"),
               _metric("linked_stations", "Уникальные узлы прибытия в сети", len(attached["arrival"]), "шт."),
               _metric("isolated", "Привязанные ориентиры без найденного пути", len(linked)-len(access_times) if access is not None else None, "шт."),
               _metric("frequency", "Частота рейсов", None, "рейсов/сутки", reason="Граф не содержит актуального расписания."), *base[:2]),
        _block("services", "Питание и другие точки услуг",
               _metric("food", "Точки питания OSM", len(groups["food"]), "шт.", "osm_observation"),
               _metric("linked_food", "Уникальные точки питания в сети", len(attached["food"]), "шт."),
               base[2], _metric("food_gap", "Привязанные ориентиры вне расчётного охвата питания",
                                 len(linked)-food_count if food_count is not None else None, "шт."),
               _metric("public_service", "Туалеты и питьевая вода в OSM (не проверка режима)",
                       len(groups["service"]), "шт.", "osm_observation"))]
    return {"diagnostics": diag, "metrics": base, "cells": dict(cells),
            "map": {"type": "FeatureCollection", "features": marks}}, groups


def _metric(key, title, value, unit, status="network_calculated", reason=None):
    return dict(id=key, label=title, value=value, unit=unit,
                status="unknown" if value is None else status, reason=reason)


def _block(key, title, *metrics):
    return dict(id=key, title=title, metrics=list(metrics))


def _scenario_anchors(groups, features, coords, city):
    """Eligible named points for visitor routes; does not change baseline counts."""
    def classify(role, tags, name):
        tokens = set(normalize(name).replace("-", " ").split())
        if (tags.get("landuse") in {"industrial", "railway"} or "industrial" in tags
                or tags.get("man_made") in {"works", "storage_tank"} or
                tags.get("building") in {"industrial", "warehouse", "manufacture"} or
                tags.get("railway:station_category") in {"freight", "goods"} or
                tags.get("service") in {"yard", "siding"} or
                tokens & {"завод", "фабрика", "промзона", "перевалка", "экспорт", "депо"}):
            return None
        tourism, historic, amenity = (tags.get(k) for k in ("tourism", "historic", "amenity"))
        references = sum(bool(tags.get(k)) for k in ("wikidata", "wikipedia", "website"))
        if role == "arrival":
            if tags.get("railway") == "station" and (tags.get("train") == "yes" or
                    tags.get("public_transport") == "station" or tags.get("station") in {"light_rail", "subway"}):
                return (0 if normalize(name) == normalize(city) else 3, -references, "Ж/д станция")
            if amenity == "bus_station":
                return (1, -references, "Автовокзал")
            if amenity == "ferry_terminal":
                return (2, -references, "Паромная посадка")
            if tags.get("railway") in {"halt", "tram_stop"} or tags.get("highway") == "bus_stop" or (
                    tags.get("public_transport") in {"platform", "stop_position"} and
                    any(tags.get(k) == "yes" for k in ("bus", "train", "tram", "trolleybus"))):
                return (4, -references, "Остановка")
        if role == "attraction":
            heritage = bool(tags.get("ref:egrokn") or tags.get("heritage:ref") or
                            str(tags.get("heritage", "")).isdigit())
            if tourism in {"museum", "gallery"} or (historic in {"castle", "fort", "archaeological_site"} and (heritage or references)):
                return (0, -references, "")
            if tags.get("leisure") in {"park", "nature_reserve", "garden"} and (references or heritage):
                return (0, -references, "")
            if tourism in {"attraction", "viewpoint", "artwork", "zoo", "theme_park"} or heritage:
                return (1, -references, "")
        return None

    result = {}
    for role in ("arrival", "attraction"):
        eligible = []
        for record in groups.get(role, ()):
            n = record.get("node_id")
            if n is None or n not in coords:
                continue
            tags = features.get(record.get("id"), {}).get("properties", {}).get("tags", {})
            label = tags.get("name:ru") or tags.get("name")
            if not isinstance(label, str) or not any(c.isalpha() for c in label) or not label.strip():
                continue
            label = label.strip()
            info = classify(role, tags, label)
            if info is not None:
                tier, ref, prefix = info
                label = f"{prefix} «{label}»" if prefix else label
                eligible.append((tier, ref, normalize(label), str(n), str(record["id"]), n, label))
        nodes, labels = set(), set()
        result[role] = []
        for tier, ref, norm, _, _, n, label in sorted(eligible):
            if n not in nodes and norm not in labels:
                result[role].append((tier, ref, norm, n, label))
                nodes.add(n)
                labels.add(norm)
    return result


def _ordered_pairs(groups, coords, limit, features, city):
    anchors = _scenario_anchors(groups, features, coords, city)
    pairs, labels, ranks = [], {}, {}
    if limit <= 0 or not anchors["arrival"]:
        return pairs, labels, ranks
    matrix = []
    for tier, refs, norm, source, source_name in anchors["arrival"][:4]:
        x, y = coords[source]
        targets = sorted(
            (target_tier, target_ref,
             ((coords[target][0] - x) * cos(radians(y))) ** 2 + (coords[target][1] - y) ** 2,
             tnorm, str(target), target, target_name)
            for target_tier, target_ref, tnorm, target, target_name in anchors["attraction"]
            if source != target
        )
        matrix.append((tier, refs, norm, source, source_name, targets))
    # Sample the primary arrival more deeply, then cycle multiple distinct named origins.
    for index in range(limit):
        for origin_index, (tier, refs, norm, source, source_name, targets) in enumerate(matrix):
            positions = (index * 2, index * 2 + 1) if origin_index == 0 else (index,)
            for pos in positions:
                if pos >= len(targets):
                    continue
                target_tier, _, _, _, _, target, target_name = targets[pos]
                pair = source, target
                labels[pair] = source_name, target_name
                ranks[pair] = (tier, target_tier, pos, refs, norm)
                pairs.append(pair)
                if len(pairs) == limit:
                    return pairs, labels, ranks
    return pairs, labels, ranks


def _edge_action(edge, verb, way_names):
    name = way_names.get(edge["osm_id"]) or f"отрезок {edge['source']} → {edge['target']}"
    return dict(label=f"{verb}: {name}",
                evidence=f"OSM way/{edge['osm_id']}, отрезок {edge['segment']}",
                edge=edge)


def _scenario(pair, primary, alternative, difference, names, way_names, number, edge=None, supports=0):
    if not primary.get("geometry") or not alternative.get("geometry"):
        return None
    if primary["geometry"] == alternative["geometry"]:
        # Another tag or parallel OSM key on identical geometry is not a
        # navigational alternative a user could recognize or follow.
        return None
    def slot(e):
        return json.dumps([e["source"], e["target"], e["key"]], ensure_ascii=False, sort_keys=True)
    a = {slot(e): e for e in primary["edges"]}
    b = {slot(e): e for e in alternative["edges"]}
    o, t = names.get(pair) or tuple(names.get(k) for k in pair)
    if not o or not t:
        return None
    if edge is None:
        kind = "lower_tagged_stairs"
        title = f"{o} → {t}: короче путь по размеченным лестницам"
        reason = "Меньше метров на участках OSM с тегом steps. Безбарьерность не проверялась."
    else:
        need(slot(edge) in a and slot(edge) not in b, "Detour trace did not omit the investigated arc")
        kind = "contingency_route"
        title = f"{o} → {t}: резервный маршрут"
        reason = ("Обход использует существующую сеть на случай временной недоступности одного "
                  "участка. Сейчас его закрытие не утверждается. Заторы не измерялись.")
    metrics = [
        dict(id=field, label=label, unit=unit, status="network_calculated",
             before=primary[field], after=alternative[field], delta=difference[field])
        for field, label, unit in (("tagged_stairs_m", "Длина по размеченным лестницам OSM", "м"),
                                   ("tagged_stair_segments", "Размеченные лестничные сегменты OSM", "шт."),
                                   ("length_m", "Длина по сети", "м"),
                                   ("travel_time_s", "Расчётное время, без ожидания", "с"))
    ]
    if edge is not None:
        metrics.append(dict(id="dependence_on_tested_arc", label="Проходы по проверяемому участку", unit="шт.",
                            status="network_calculated", before=1, after=0, delta=-1))
    actions = {
        "add": [_edge_action(b[key], "Предлагаемый участок маршрута", way_names) for key in b if key not in a],
        "retain": [_edge_action(a[key], "Общий участок маршрутов", way_names) for key in a if key in b],
        "exclude": [_edge_action(a[key], "Не используется в варианте маршрута", way_names) for key in a if key not in b],
    }
    drawings = [_feature("corridor", primary["geometry"], name="Обычный кратчайший маршрут"),
                _feature("alternative", alternative["geometry"],
                         name="Маршрут с меньшей длиной размеченных лестниц" if edge is None else "Резервная трасса")]
    proof = dict(origin=pair[0], destination=pair[1], origin_name=o, destination_name=t)
    if edge is not None:
        proof.update(tested_arc=edge, supported_baseline_pairs=supports)
    return dict(id=f"S{number}", kind=kind, title=title, status="proposal",
                summary="Изменение только маршрута, без строительства или закрытия участков.",
                reason=reason, metrics=metrics, actions=actions, evidence=proof,
                map={"type": "FeatureCollection", "features": drawings})


def _scenarios(net, names, base, way_names=None, pair_ranks=None):
    pair_ranks = pair_ranks or {}
    fallback_rank = (99,)
    way_names = way_names or {}
    result = [dict(id="S0", title="Исходная сеть", status="baseline", metrics=base,
                   actions={"add": [], "retain": [], "exclude": []},
                   map={"type": "FeatureCollection", "features": []})]
    routes = {(r["origin"], r["destination"]):r for r in net["routes"]}
    selected_pairs = set()
    signatures = {}

    def retain(scenario, pair, limit):
        if scenario is None:
            return False
        changes = scenario["actions"]
        if scenario["kind"] == "contingency_route" and sum(
                x["edge"]["length_m"] for x in changes["exclude"]) < 10:
            return False
        sig = (scenario["kind"], *(
            tuple(sorted(json.dumps(
                [x["edge"]["source"], x["edge"]["target"], x["edge"]["key"]], sort_keys=True)
                         for x in changes[k])) for k in ("add", "exclude")))
        if sig in signatures:
            existing = signatures[sig]["evidence"]["also_for_modeled_pairs"]
            current = scenario["evidence"]
            other = {k: current[k] for k in ("origin", "destination", "origin_name", "destination_name", "tested_arc")
                     if k in current}
            if (other["origin"], other["destination"]) != (
                    signatures[sig]["evidence"]["origin"], signatures[sig]["evidence"]["destination"]) and not any(
                        (row["origin"], row["destination"]) == (other["origin"], other["destination"]) for row in existing):
                existing.append(other)
            return False
        if len(result) >= limit:
            return False
        signatures[sig] = scenario
        scenario["evidence"]["also_for_modeled_pairs"] = []
        result.append(scenario)
        selected_pairs.add(pair)
        return True

    for pair, r in sorted(routes.items(), key=lambda item: pair_ranks.get(item[0], fallback_rank)):
        alt = r["lower_tagged_stair_option"]
        if alt is None or alt["difference"]["tagged_stairs_m"] > -5:
            continue
        proposed = _scenario(pair, r["baseline"], alt["route"], alt["difference"], names, way_names, len(result))
        retain(proposed, pair, 4)

    # Route choice only. A successful single-arc sensitivity probe may yield
    # a real contingency route, but it does not establish a current closure.
    # Prioritize tested arcs that support several baseline pairs; on ties use
    # the least added walk time and stable endpoint/edge IDs.
    candidates = []
    for item in net["structural_fragility"]:
        for impact in item["directed_removal_impacts"]:
            alt = impact["replacement"]
            if impact["status"] != "detour" or alt is None or not alt.get("geometry"):
                continue
            pair = (impact["origin"], impact["destination"])
            edge = item["edge"]
            key = (pair_ranks.get(pair, fallback_rank), -item["supported_baseline_pairs"], impact["difference"]["travel_time_s"],
                   tuple(map(str, pair)), str(edge["osm_id"]), str(edge["segment"]))
            candidates.append((key, pair, item, impact))
    for _, pair, item, impact in sorted(candidates, key=lambda x:x[0]):
        if pair in selected_pairs:
            continue
        proposed = _scenario(pair, routes[pair]["baseline"], impact["replacement"], impact["difference"],
                             names, way_names, len(result), edge=item["edge"], supports=item["supported_baseline_pairs"])
        retain(proposed, pair, 6)
    for entry in result[1:]:
        entry["evidence"]["source_snapshot"] = net["source_snapshot"]
    return result


def _hotspots(net, groups, coords):
    result = []
    count = sum(x["node_id"] is None for x in groups["attraction"])
    if count:
        result.append(dict(id="unlinked", label="Ориентиры без привязки",
                           category="data_gap", status="unknown", observed=False, value=count,
                           reason="Программа не обнаружила подходящий узел. Это не доказательство недоступности."))
    for entry in net["structural_fragility"]:
        edge = entry["edge"]
        no_detour = sum(d["status"] == "no_directed_detour" for d in entry["directed_removal_impacts"])
        if not no_detour:
            continue
        a, b = edge["source"], edge["target"]
        result.append(dict(id=f"fragile-{edge['osm_id']}-{edge['segment']}-{a}-{b}",
                           label=f"Связь {a} → {b} без обхода для части проверенных пар",
                           category="structural_bottleneck", status="structural_hypothesis", observed=False,
                           value=no_detour, evidence="Исключение одного направленного ребра только для проверки связности.",
                           geometry={"type": "LineString", "coordinates": [list(coords[a]), list(coords[b])]},
                           model=dict(supported_pairs=entry["supported_baseline_pairs"], no_detour_pairs=no_detour)))
    unreachable = sum(r["status"] == "unreachable_on_snapshot" for r in net["routes"])
    if unreachable:
        result.append(dict(id="unreachable", label="Часть проверенных пар не связана в модели",
                           category="structural_gap", status="structural_hypothesis", observed=False,
                           value=unreachable, reason="Пути не найдены в ориентированном графе OSM."))
    linked = sum(r["status"] == "modeled_on_snapshot" for r in net["routes"])
    if linked:
        result.append(dict(id="reachable", label="На части проверенных пар найден путь в модели",
                           category="strength", kind="strength", status="network_calculated", observed=False,
                           value=linked, reason="Обнаружен направленный путь на снимке OSM, а не наблюдение поездок."))
    return result


def _assessment_markers(features):
    summaries = Counter()
    updated = []
    for f in features:
        props = f.get("properties") or {}
        if props.get("role") != "attraction":
            updated.append(f)
            continue
        def state(selector):
            status = props.get(selector + "_status")
            if status in ("within", "beyond", "no_path", "unknown"):
                return status
            # Legacy renderers may supply only rounded minutes. An exact
            # threshold display cannot distinguish the two raw-time sides.
            model_minutes = props.get(selector + "_minutes")
            if finite_number(model_minutes) and model_minutes >= 0:
                if model_minutes < MINUTES:
                    return "within"
                if model_minutes > MINUTES:
                    return "beyond"
            return "unknown"
        access, food = state("arrival"), state("food")
        # A known modeled gap is preserved even if another indicator is unknown.
        assessment = ("gap" if any(k in ("beyond", "no_path") for k in (access, food))
                      else "good" if access == food == "within" else "unknown")
        note = {"good":"Прибытие и питание: путь в пределах порога модели.",
                "gap":"Путь или время вне порога хотя бы по одному показателю сети.",
                "unknown":"Не хватает привязки или данных; нет вывода об охвате."}[assessment]
        summaries[assessment] += 1
        updated.append(dict(f, properties=dict(props, assessment=assessment, assessment_reason=note,
                                               assessment_from_arrival=access, assessment_to_food=food)))
    return updated, {key:summaries[key] for key in ("good","gap","unknown")}


def _summaries_of_assessment(summary):
    entries = []
    for ident, label, category, code, reason in (
        ("good", "Ориентиры в пороге от прибытия и до питания", "strength", "network_calculated",
         "Путь не дольше 15 минут по обоим критериям сети, не измерение спроса."),
        ("gap", "Ориентиры с разрывом или вне порога маршрута", "service_gap", "structural_hypothesis",
         "Хотя бы по одному из двух критериев сети нет пути или требуется более 15 минут."),
        ("unknown", "Ориентиры без вывода по порогу", "data_gap", "unknown",
         "Не хватает доступной привязки или опорных данных; отсутствие услуги не доказано."),
    ):
        if summary[ident]:
            entries.append(dict(id="point-" + ident, label=label, category=category, kind=category,
                                status=code, observed=False, value=summary[ident], reason=reason))
    return entries


def analyze(store, run_id, city, max_age_days=MAX_AGE_DAYS, *, now=None, max_pairs=24, max_fragility_edges=16):
    now = now or datetime.now(timezone.utc)
    results = import_module("src.presentation.results")
    walk_pipeline = import_module("src.pipeline.walking_accessibility")
    walking = import_module("src.analysis.walking_network")
    v2 = optional_import("src.analysis.city_development")
    view = results.load_run_view(store, run_id)
    region = verified_view(view, run_id, city, walk_pipeline, now, max_age_days, city is not None)
    _, _, area, layers, raw, freshness = region
    return analyze_spatial(area, view["network"], view["poi"],
                           store / "blobs" / (raw["sha256"] + ".bin"), run_id=run_id,
                           layers=layers, raw=raw, freshness=freshness, nearby_source="Nominatim/E03",
                           walking=walking, walk_pipeline=walk_pipeline, v2=v2,
                           max_pairs=max_pairs, max_fragility_edges=max_fragility_edges)


def analyze_spatial(area, network, poi, pbf, *, run_id, layers, raw, freshness,
                    nearby_source, walking=None, walk_pipeline=None, v2=None,
                    max_pairs=24, max_fragility_edges=16):
    """Pure analysis over verified input layers, no fetching or documents.

    A direct-PBF adapter must verify the city scope, layer hashes and OSM
    freshness before calling. E03 verifies the same via its native archive.
    """
    walking = walking or import_module("src.analysis.walking_network")
    walk_pipeline = walk_pipeline or import_module("src.pipeline.walking_accessibility")
    area_id = record_id(area, "area_id")
    name = area["name"].split(",", 1)[0].strip()
    need(bool(name) and normalize(REGION) in {normalize(x) for x in area.get("jurisdictions", ())},
         "Resolved settlement is outside the supported region")
    need(good_id(run_id, 32) or good_id(run_id, 64), "Invalid spatial run identity")
    need(network.get("type") == poi.get("type") == "FeatureCollection", "Invalid spatial layer schema")
    for record in (layers["network"], layers["poi"], raw):
        if "snapshot_id" in record:
            record_id(record, "snapshot_id")
        record_id(record, "sha256")
    coords, ways = walking.way_records(network)
    need(coords and ways, "No usable spatial topology")
    tags = walk_pipeline._node_tags(pbf, coords)
    graph, quality = walking.build_graph(coords, ways, tags)
    need(len(graph) and graph.number_of_edges() > 0, "Pedestrian graph is empty")
    features = {f["id"]: f for f in poi["features"]}
    need(len(features) == len(poi["features"]), "Duplicate POI identifiers")
    if v2 is None:
        attach = _attach_fallback(walking, graph, coords)
        data, groups = _fallback(area, features, graph, coords, walking, attach)
        classifier = "spatial_osm_tags_v1"
    else:
        attach = v2.attachment_lookup(graph, coords)
        _, groups = v2._inventory(area, features, attach)
        # No city/date lookup parameters or operator registry are supplied. Keep
        # only baseline diagnostics and geometry, not legacy proposal outputs.
        data = v2.develop(area, features, graph, coords, MINUTES, attach=attach)
        classifier = "repo_city_development_v2"
    pairs, pair_names, pair_ranks = _ordered_pairs(groups, coords, max_pairs, features, name)
    net = network_diagnostics.analyze_network(graph, pairs=pairs, source_snapshot=layers["network"]["sha256"],
                                             max_pairs=max_pairs, max_fragility_edges=max_fragility_edges,
                                             max_detour_probes=24, include_detour_geometry=True)
    net["coverage"]["pair_selection"] = ("Именованные пассажирские точки и туристические ориентиры с подтверждающими тегами OSM. "
                                         "Приоритет крупным входам в город и музейным, культурным и природным объектам; "
                                         "внутри категории — внешние идентификаторы и расстояние по прямой. "
                                         "Оценка маршрутов выполняется по направленному пешеходному графу.")
    net["coverage"]["population_complete"] = False
    net["coverage"]["presentation_min_stair_reduction_m"] = 5
    net["coverage"]["presentation_min_contingency_replaced_length_m"] = 10
    net["coverage"]["presentation_deduplicates_same_edge_changes"] = True
    names_by_way = {key: tags.get("name") for key, (_, tags) in ways.items()
                    if isinstance(tags.get("name"), str)}
    scenarios = _scenarios(net, pair_names, data["metrics"], names_by_way, pair_ranks)
    hotspots = _hotspots(net, groups, coords)
    # Make the largest role specific and attach counts independently of UI.
    observations = {role: dict(records=len(rows), attached=sum(p.get("node_id") is not None for p in rows))
                    for role, rows in groups.items()}
    baseline_map = data["map"]
    markers, point_assessment = _assessment_markers(baseline_map["features"])
    hotspots += _summaries_of_assessment(point_assessment)
    road_features, context = _road_context(network, area["request_geometry"])
    baseline_map = dict(baseline_map, features=road_features + markers)
    for row in hotspots:
        if row.get("geometry"):
            baseline_map["features"].append(_feature("structural_bottleneck", row["geometry"], name=row["label"]))
    frequency = {"value": None, "status": "unknown", "reason": "OSM не содержит применимого расписания рейсов."}
    return {
        "schema_version": 3, "stage": "spatial_city_assessment", "status": "partial",
        "source_run_id": run_id, "city": name, "area_id": area_id,
        "as_of": freshness["osm_timestamp"], "freshness": freshness,
        "sources": dict(layers, pbf=raw),
        "methodology": dict(id=METHOD_ID, classifier=classifier, threshold_minutes=MINUTES,
                            walking_speed_m_s=walking.SPEED_M_S, attachment_limit_m=walking.SNAP_LIMIT_M,
                            live_sources=[nearby_source, "OpenStreetMap/Geofabrik"],
                            ai_runtime=False, manual_review_runtime=False),
        "graph_quality": quality,
        "city_development": {
            "status": "proposals_available" if len(scenarios) > 1 else "diagnostic_only",
            "diagnostics": data["diagnostics"], "hotspots": hotspots, "scenarios": scenarios,
            "metrics": data["metrics"], "map": baseline_map,
            "network_diagnostics": net, "road_context": context, "osm_inventory": observations, "point_assessment": point_assessment, "thresholds": dict(minutes=MINUTES, speed_m_s=walking.SPEED_M_S,
                                                           snap_m=walking.SNAP_LIMIT_M),
            "traffic_congestion": frequency | {"reason": net["traffic_congestion_reason"]},
            "actual_visitation": frequency | {"reason": net["actual_visitation_reason"]},
            "transit_frequency": frequency,
            "limitations": [
                "Нет наблюдений поездок, скоростей, проходимости и посещаемости.",
                "Размеченная лестница не исчерпывает препятствия; отсутствие тега не доказывает безбарьерность.",
                "Не было чтения публикаций о текущих перекрытиях. Открытость путей известна только в пределах OSM-снимка.",
                "Исследуются выбранные пары; узкие места остальной сети не исключены.",
                "Длина обхода — модельное сравнение, не прогноз потока и не эффект строительства.",
            ],
        },
    }


def _deterministic_payload(report):
    return json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n"


def _emit(report, out):
    payload = _deterministic_payload(report)
    if out is None:
        sys.stdout.write(payload)
        return
    need(out.parent.is_dir(), "Output directory does not exist")
    need(not out.exists() and not out.is_symlink(), "Output file already exists")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=out.parent,
                                     suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        f.write(payload)
    try:
        # Atomic promotion without clobbering a concurrent result.
        os.link(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    print(json.dumps({"status": "partial", "output": str(out), "sha256": hashlib.sha256(payload.encode()).hexdigest(),
                      "source_run_id": report["source_run_id"]}, ensure_ascii=False))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd(), help="V2 checkout with its Python dependencies installed")
    p.add_argument("--store", type=Path, required=True, help="Local E03 data directory")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--city", help="City name without region", dest="city")
    mode.add_argument("--run-id", help="Previously verified local E03 run (no network collection)")
    p.add_argument("--freshness-days", type=int, default=MAX_AGE_DAYS)
    p.add_argument("--out", type=Path, help="Write the report to an unused path instead of stdout")
    args = p.parse_args(argv)
    try:
        bound_repository(args.repo)
        need(1 <= args.freshness_days <= 90, "Choose a freshness limit from 1 to 90 days")
        store = args.store.resolve()
        city = args.city.strip() if args.city is not None else None
        if city is not None:
            need(0 < len(city) <= 100 and not city.startswith("-") and
                 all(x.isalpha() or x.isdigit() or x in " -'’" for x in city), "Supply a city name without other parameters")
            run = collect_id(import_module("scripts.collect_territory"), city, store)
        else:
            run = args.run_id
            need(good_id(run, 32), "Invalid E03 run ID")
        report = analyze(store, run, city, args.freshness_days)
        _emit(report, args.out.absolute() if args.out else None)
        return 0
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, ImportError) as exc:
        print(json.dumps({"stage": "spatial_city_assessment", "status": "failed", "error": str(exc)},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
