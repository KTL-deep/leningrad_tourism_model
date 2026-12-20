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
                options.append({"title": s["title"], "note": s["reason"], "rows": [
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
            })
        cities.append({"id": city["id"], "name": city["name"], "cohort": cohort, "options": options})
    return {"snapshot": bundle["snapshot"], "minutes": bundle["thresholds"]["minutes"],
            "cities": cities}


def build(manifest: Path, out: Path, specs=(), portfolios=()):
    need(not out.exists() and not out.is_symlink() and out.parent.is_dir(), "Use a fresh Site directory")
    data = summary(manifest, specs, portfolios)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    page = Path(__file__).with_name("site_summary.html").read_text(encoding="utf-8")
    marker = '<script id="summary" type="application/json">{}</script>'
    need(page.count(marker) == 1, "Invalid Site template")
    out.mkdir()
    (out / "index.html").write_text(page.replace(marker, marker.replace("{}", payload), 1), encoding="utf-8")
    (out / "summary.json").write_text(payload + "\n", encoding="utf-8")
