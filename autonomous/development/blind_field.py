"""V01: freeze two baseline circuits, export a blind sheet, review a separate journal.

Only the reference archive is supported. No HTTP, AI, field observations or
calibration are part of generating the package. Run --help for the offline CLI.
"""
import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import io
from math import isfinite
from pathlib import Path
import re
from statistics import median
from zipfile import ZipFile

MAP = "1fc538d47fd9f394ba270915c78cf8a66689f3e35b77137da625e59a612e4e19"
ARCHIVE = "53cac3b16d7212203d36ff4ffe80a659a173f7e51fe34053db61c25103def020"
# Preregistered identifiers and signatures of physical points, S0 lines and model times.
# The signatures bind the private model evidence too, not the observer's findings.
SPEC = {
    "Приозерск": ("PR", "priozersk", (1785381878, 1422377031, 5665659779),
                  "549d3fd052d05feb8fb711913266be8cbfa80fd4642bedb9a44e998c0cc83e27"),
    "Лодейное Поле": ("LP", "lodeynoye_pole", (2011157276, 9407856092, 7843192585),
                      "0ecc2d75d24c38255b9b9ae1535894a98d0dcb5e21c0c7a90502820d7bb4088c"),
}
BIND = ("task_id", "reference_map_sha256", "geometry_sha256")
FORM = BIND + ("observed_at", "evidence_ref", "independent", "actual_location", "conditions",
               "finding", "walk_seconds", "wait_seconds", "approach", "service")
FINDINGS_RU = {"участок непроходим": "impassable", "вход иной": "other_entrance",
               "отклонение": "deviation", "не установлено": "unknown",
               "пройден по заданию": "walked_as_planned", "идентифицировано": "identified"}
POINT_KEYS = ("id", "node", "xy", "name", "role", "conditional")
INSTRUCTION = {
    "leg": "Пройти в указанном направлении; отметить ходьбу и ожидание отдельно. Закрытое место не пересекать.",
    "A": "Установить точку входа/посадки, отдельно записать физический подход и факт рейса на дату и время.",
    "B": "Установить вход, отдельно записать физический подход и факт допуска посетителя на дату и время.",
    "C": "Установить вход, отдельно записать физический подход и факт обслуживания на дату и время.",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def build_blind_field(trips: list[dict], reference_map_sha256: str) -> dict:
    """Extract six legs + six real POI targets. Private matching MUST NOT go to observer."""
    require(reference_map_sha256 == MAP, "Wrong reference map SHA-256")
    selected = {}
    for trip in trips:
        city = trip["passport"]["city"]
        if city in SPEC:
            require(city not in selected, f"Duplicate reference city: {city}")
            selected[city] = trip
    require(selected.keys() == SPEC.keys(), "Both preregistered cities required")
    sheet, features, matching, candidates = [], [], [], []
    for city, (prefix, _, osm_ids, signature) in SPEC.items():
        trip = selected[city]
        normal = trip["comparison"]["S0"]["normal"]
        points = [{k: p[k] for k in POINT_KEYS} for p in [*trip["passport"]["preset_anchors"], normal["meal"]]]
        legs = normal["legs"]
        require([p["id"] for p in points] == [f"node/{n}" for n in osm_ids]
                and [p["role"] for p in points] == ["arrival", "attraction", "food"]
                and all(p["conditional"] is False for p in points)
                and normal["uses_hypothetical_service"] is False and len(legs) == 3,
                "S0 reference stops changed")
        bound = {"points": points, "legs": [{k: leg[k] for k in ("line", "walk_seconds")} for leg in legs]}
        require(digest(bound) == signature, f"Reference geometry, stops or timing changed: {city}")

        def task(short, kind, start, end, geom, seconds=None):
            geom_hash = digest(geom["coordinates"])
            ident = f"{prefix}-{short}"
            row = dict(task_id=ident, city=city, kind=kind, direction=short,
                       from_osm=start["id"], from_name=start["name"], to_osm=end["id"], to_name=end["name"],
                       reference_map_sha256=MAP, geometry_sha256=geom_hash,
                       instruction=INSTRUCTION["leg" if kind == "leg" else short])
            sheet.append(row)
            features.append(dict(type="Feature", id=ident, properties={"task_id": ident}, geometry=geom))
            matching.append(dict(task_id=ident, kind=kind, expected_walk_seconds=seconds,
                                 geometry_sha256=geom_hash, reference_map_sha256=MAP))

        for i, (direction, leg) in enumerate(zip(("AB", "BC", "CA"), legs, strict=True)):
            u, v = points[i], points[(i+1) % 3]
            require((leg["nodes"][0], leg["nodes"][-1]) == (u["node"], v["node"]), "Wrong leg direction")
            task(direction, "leg", u, v, {"type": "LineString", "coordinates": leg["line"]}, leg["walk_seconds"])
        for short, p in zip("ABC", points, strict=True):
            task(short, "point", p, p, {"type": "Point", "coordinates": p["xy"]})
        site = trip["packages"]["S2"].get("site")
        if site:
            candidates.append({"city": city, "osm_id": site["id"], "name": site["name"],
                               "status": "conditional_site_outside_sample_not_observed"})
    return {"schema": "vkr-blind-field-v1", "reference_map_sha256": MAP, "sheet": sheet,
            "geometry": {"type": "FeatureCollection", "features": features},
            "private_matching": matching, "separate_candidates": candidates}


def load_reference(archive):
    """Verify bytes before using any members; check each S0 line against the original HTML."""
    h = sha256()
    with Path(archive).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    require(h.hexdigest() == ARCHIVE, "Wrong evidence archive SHA-256")
    with ZipFile(archive) as z:
        page = z.read("original/VKR_Tipovaya_poezdka_6_gorodov.html")
        md = sha256(page).hexdigest()
        require(md == MAP, "Wrong reference map SHA-256")
        raw, = re.findall(rb'<script id="trip-data" type="application/json">(.*?)</script>', page, re.S)
        cities = json.loads(raw)["cities"]
        reports = []
        for city, (_, slug, _, _) in SPEC.items():
            r = json.loads(z.read(f"replay/replayed-map/{slug}.json"))
            source, = [c for c in cities if c["city"] == city]
            normal = source["cases"]["S0"]["normal"]
            model = r["comparison"]["S0"]["normal"]
            require(normal["lines"] == [x["line"] for x in model["legs"]]
                    and normal["meal"]["id"] == model["meal"]["id"], "HTML/report disagree")
            reports.append(r)
    return build_blind_field(reports, md)


def seconds(value, *, zero=False):
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ValueError("Invalid observed duration") from None
    require(isfinite(x) and (x >= 0 if zero else x > 0), "Invalid observed duration")
    return x


def review_field(plan, journal):
    """One baseline record per task; repeats/detours are not extra baseline observations."""
    expected = {r["task_id"]: r for r in plan["private_matching"]}
    require(len(expected) == len(plan["private_matching"]) == 12, "Invalid private matching ledger")
    seen, observations, residuals = set(), [], []
    for row in journal:
        require(set(row) == set(FORM) and all(isinstance(v, str) for v in row.values()), "Wrong journal columns")
        row = {k: v.strip() for k, v in row.items()}
        ident = row["task_id"]
        require(ident in expected and ident not in seen, "Unknown or duplicate task ID")
        seen.add(ident)
        ref = expected[ident]
        require(all(row[k] == ref[k] for k in BIND), "Journal refers to different map or geometry")
        if not any(row[k] for k in FORM[len(BIND):]):
            continue  # untouched field form, not a finding of 'unknown'
        require(all(row[k] for k in ("observed_at", "evidence_ref", "actual_location", "conditions"))
                and row["independent"] == "yes", "Independent, dated, localized evidence required")
        date = datetime.fromisoformat(row["observed_at"].replace("Z", "+00:00"))
        require(date.utcoffset() is not None and date <= datetime.now(timezone.utc), "Timezone or observed date invalid")
        finding = FINDINGS_RU.get(row["finding"].casefold(), row["finding"])
        residual = None
        if ref["kind"] == "leg":
            require(finding in {"walked_as_planned", "impassable", "other_entrance", "deviation", "unknown"}
                    and not row["approach"] and not row["service"], "Invalid leg finding")
            if finding == "walked_as_planned":
                walked = seconds(row["walk_seconds"])
                seconds(row["wait_seconds"], zero=True)
                residual = round(walked - ref["expected_walk_seconds"], 3)
                residuals.append(residual)
            else:
                require(not row["walk_seconds"] and not row["wait_seconds"],
                        "Incomplete, deviated or unverified leg is not a comparable duration")
        else:
            require(finding in {"identified", "other_entrance", "unknown"}
                    and not row["walk_seconds"] and not row["wait_seconds"], "Invalid point finding")
            require(all(row[k] in {"yes", "no", "unknown"} for k in ("approach", "service")),
                    "Assess physical approach and observed service separately")
            if finding == "unknown":
                require(row["approach"] == row["service"] == "unknown", "Unidentified point cannot confirm service or approach")
        observations.append({"task_id": ident, "finding": finding, "evidence_ref": row["evidence_ref"],
                             "approach": row["approach"] or None, "service": row["service"] or None,
                             "residual_seconds": residual,
                             "absolute_error_seconds": abs(residual) if residual is not None else None})
    return {"planned": 12, "observed": len(observations), "unobserved": 12 - len(observations),
            "comparable_legs": len(residuals), "planned_legs": 6, "planned_points": 6,
            "median_residual_seconds": median(residuals) if residuals else None,
            "median_absolute_error_seconds": median(map(abs, residuals)) if residuals else None,
            "reference_map_sha256": plan["reference_map_sha256"], "observations": observations,
            "calibration": None, "scope": "declared_independent_records_not_external_certification"}


def write_csv(path, keys, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=keys, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_plan(plan, out):
    out.mkdir(exist_ok=False)
    public = out / "observer"
    private = out / "analyst-only"
    public.mkdir()
    private.mkdir()
    sheet = plan["sheet"]
    write_csv(public / "blind-field-sheet.csv", tuple(sheet[0]), sheet)
    write_csv(public / "observations.csv", FORM, ({k: row[k] for k in BIND} for row in sheet))
    (public / "field-geometry.geojson").write_bytes(encode(plan["geometry"]) + b"\n")
    for filename, rows, fields in [
        ("matching.csv", plan["private_matching"], ("task_id", "kind", "expected_walk_seconds", "geometry_sha256", "reference_map_sha256")),
        ("candidates-outside-12.csv", plan["separate_candidates"], ("city", "osm_id", "name", "status")),
    ]:
        write_csv(private / filename, fields, rows)
    (public / "Инструкция.txt").write_text(OBS_INSTRUCTIONS, encoding="utf-8-sig")
    (private / "review-empty.json").write_bytes(encode(review_field(plan, [])) + b"\n")


OBS_INSTRUCTIONS = """Полевой лист: 12 заданий. Наблюдений пока нет.
Откройте field-geometry.geojson в ГИС: координаты WGS84, [долгота, широта].
Код PR или LP и буквы плеча или точки соответствуют task_id в обоих CSV.
Точки указывают место поиска, не доказанный вход. Идите по направлению линии,
только где разрешено и безопасно. Не пересекайте закрытый участок.
Внесите факт в observations.csv, сохранив UTF-8, запятые, заголовок и первые три поля.
Не заполняйте неизвестные числовые величины нулями. Непосещённую строку оставьте пустой.
observed_at — точные местные дата и время со смещением UTC (ISO 8601).
evidence_ref — ссылка или код записи собственного журнала; independent — yes при независимой проверке.
actual_location — фактические входы, точки или границы разрыва; conditions — погода, препятствия, примечания.
Для плеча finding: walked_as_planned (вся линия в заданном направлении от нужного начала до конца),
impassable (непроходимо), other_entrance (другой вход), deviation (отклонение), unknown (не установлено).
Только для полного прохода запишите walk_seconds (только ходьба) и wait_seconds
(ожидание отдельно, 0 только если его не было); approach и service оставьте пустыми.
Обход/повтор опишите в отдельном журнале, не добавляйте в исходную выборку.
Для точки finding: identified, other_entrance или unknown. Отдельно запишите approach
(физический доступ) и service (A — рейс, B — допуск, C — обслуживание): yes, no или unknown.
Допустимы и русские значения finding: «участок непроходим», «вход иной», «отклонение»,
«не установлено», «пройден по заданию», «идентифицировано». Укажите основание в первичном журнале. Если точку не установили, оба ответа unknown.
Не записывайте длительность для точки. Отсутствие доказательств не означает отказ.
"""


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", required=True, type=Path, help="frozen six-city evidence ZIP")
    p.add_argument("--out", required=True, type=Path, help="new directory for plan or new JSON file for review")
    p.add_argument("--observations", type=Path, help="review observer CSV instead of exporting the kit")
    a = p.parse_args(argv)
    plan = load_reference(a.archive)
    if a.observations:
        journal_bytes = a.observations.read_bytes()
        with io.StringIO(journal_bytes.decode("utf-8-sig"), newline="") as f:
            reader = csv.DictReader(f)
            require(reader.fieldnames is not None and tuple(reader.fieldnames) == FORM, "Wrong journal header")
            result = review_field(plan, reader)
            result["input_journal_sha256"] = sha256(journal_bytes).hexdigest()
        with a.out.open("xb") as f:
            f.write(encode(result) + b"\n")
    else:
        write_plan(plan, a.out)


if __name__ == "__main__":
    main()
