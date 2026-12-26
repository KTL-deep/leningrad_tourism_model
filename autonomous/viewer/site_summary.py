"""Static before/after view generated from the same verified data as the audit."""
from __future__ import annotations

import json
from pathlib import Path

from export_regional import need, pack, pinned_object

METRICS = (
    ("arrival_within", "В 15 минутах от узла прибытия"),
    ("food_within", "В 15 минутах до питания"),
    ("both_within", "Соблюдены оба порога"),
    ("modeled_gap", "Есть разрыв или превышен порог"),
    ("overall_unknown", "Недостаточно данных"),
)
WALK_METRICS = {
    "tagged_stairs_m", "length_m", "travel_time_s", "dependence_on_tested_arc",
}


def xy(value):
    """Use only the supplied finite WGS84 positions, never synthetic geometry."""
    if (isinstance(value, (tuple, list)) and len(value) == 2
            and all(type(v) in (int, float) for v in value)
            and -180 <= value[0] <= 180 and -90 <= value[1] <= 90):
        return [round(v, 7) for v in value]
    return None


def line(geometry):
    coordinates = geometry.get("coordinates")
    if geometry.get("type") == "LineString" and isinstance(coordinates, list):
        points = [xy(p) for p in coordinates]
        if len(points) > 1 and all(p is not None for p in points):
            return points
    return []


def city_map(report):
    streets, major, food = [], [], []
    for feature in report["city_development"].get("map", {}).get("features", []):
        role = feature.get("properties", {}).get("role")
        geometry = feature.get("geometry", {})
        if role in {"major_street_context", "street_context"} and (points := line(geometry)):
            (major if role == "major_street_context" else streets).append(points)
        if role == "food" and geometry.get("type") == "Point" and (point := xy(geometry.get("coordinates"))):
            food.append({"xy": point, "label": feature.get("properties", {}).get("name") or "Точка питания OSM"})
    boundary = report.get("boundary", {}).get("geometry", {})
    polygons = boundary.get("coordinates", []) if boundary.get("type") == "MultiPolygon" else (
        [boundary.get("coordinates", [])] if boundary.get("type") == "Polygon" else [])
    rings = [[p for v in poly[0] if (p := xy(v)) is not None] for poly in polygons if poly]
    return {"streets": streets, "major": major, "boundary": [r for r in rings if len(r) > 3], "food": food}


def walking_map(scenario):
    paths = {}
    for feature in scenario.get("map", {}).get("features", []):
        role = feature.get("properties", {}).get("role")
        if role in {"corridor", "alternative"} and (path := line(feature.get("geometry", {}))):
            paths[role] = path
    if not all(role in paths for role in ("corridor", "alternative")):
        return None
    evidence = scenario.get("evidence", {})
    return {"kind": "walk", "before": paths["corridor"], "after": paths["alternative"],
            "endpoints": [
                {"xy": paths["corridor"][0], "label": evidence.get("origin_name") or "Начало"},
                {"xy": paths["corridor"][-1], "label": evidence.get("destination_name") or "Конец"},
            ]}


def food_map(plan, portfolio):
    sites = {x["id"]: x for x in portfolio.get("candidate_sites", [])}
    selected = [{"xy": xy(sites[key]["mapped_point"]), "label": sites[key].get("name") or "Кандидат"}
                for key in plan.get("site_ids", []) if key in sites]
    ids = set(plan.get("newly_reached_known_food_gaps") or [])
    changed = [{"xy": xy(x["coords"]), "label": x.get("label") or "Ориентир"}
               for x in portfolio.get("gains", []) if x.get("id") in ids]
    if not selected or not all(p["xy"] is not None for p in [*selected, *changed]):
        return None
    return {"kind": "food", "added": selected, "changed": changed}


def summary(manifest, specs=(), portfolios=()):
    bundle = pack(manifest, specs, portfolios)
    config = json.loads(manifest.read_text(encoding="utf-8-sig"))
    city_portfolios = {p["city_id"]: p for p in bundle["portfolios"]["cities"]}
    cities = []
    for city, entry in zip(bundle["cities"], config["cities"], strict=True):
        report = pinned_object((manifest.parent / entry["report"]).resolve(), entry["sha256"])
        portfolio = city_portfolios.get(city["id"], {})
        cohort = city["cohort"]
        options = []
        for s in report["city_development"]["scenarios"]:
            if s.get("kind") in {"lower_tagged_stairs", "contingency_route"}:
                options.append({"title": s["title"], "note": s["reason"], "map": walking_map(s), "rows": [
                    {k: m[k] for k in ("label", "unit", "before", "after", "delta")}
                    for m in s["metrics"] if m["id"] in WALK_METRICS
                ]})
        threshold = bundle["thresholds"]["minutes"]
        for p in portfolio.get("packages", []):
            if p.get("kind") != "hypothetical_food_service":
                continue
            metric_rows = []
            for key, label in METRICS:
                if key in p["coverage"]:
                    metric_rows.append({"label": label.replace("15", str(threshold)), "unit": "",
                                        **p["coverage"][key]})
            sites = {x.get("site_id", x.get("id")): x for x in portfolio.get("candidate_sites", [])}
            names = [sites.get(id_, {}).get("name") or sites.get(id_, {}).get("label")
                     for id_ in p.get("site_ids", [])]
            names = [name for name in names if name]
            options.append({
                "title": f"Добавить точки питания: {len(p.get('site_ids', []))}",
                "note": ("Проверить возможные места: " + ", ".join(names) + ". " if names else "")
                        + "Модельный сценарий. Наличие помещения, затраты и разрешения не проверены.",
                "rows": metric_rows,
                "map": food_map(p, portfolio),
            })
        cities.append({"id": city["id"], "name": city["name"], "cohort": cohort, "options": options, "map": city_map(report)})
    return {"snapshot": bundle["snapshot"], "minutes": bundle["thresholds"]["minutes"],
            "cities": cities}


def build(manifest: Path, out: Path, specs=(), portfolios=()):
    need(not out.exists() and not out.is_symlink() and out.parent.is_dir(), "Use a fresh Site directory")
    data = summary(manifest, specs, portfolios)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    page = Path(__file__).with_name("site_summary.html").read_text(encoding="utf-8")
    script = Path(__file__).with_name("site_map.js").read_text(encoding="utf-8")
    need(page.count("/* SITE_MAP */") == 1 and "</script" not in script.lower(), "Invalid Site map script")
    page = page.replace("/* SITE_MAP */", script)
    marker = '<script id="summary" type="application/json">{}</script>'
    need(page.count(marker) == 1, "Invalid Site template")
    out.mkdir()
    (out / "index.html").write_text(page.replace(marker, marker.replace("{}", payload), 1), encoding="utf-8", newline="\n")
    (out / "summary.json").write_text(payload + "\n", encoding="utf-8", newline="\n")
