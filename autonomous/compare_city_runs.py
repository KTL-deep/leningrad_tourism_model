"""Audit and compare deterministic, same-snapshot V3 city exports (stdlib only)."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import unicodedata

SUMMARY_SCHEMA = 1
DISPOSITIONS = ("good", "gap", "unknown")
ROLES = ("arrival", "attraction", "food", "service")
SCENARIO_KINDS = ("lower_tagged_stairs", "contingency_route")
PATH_METRICS = {"tagged_stairs_m": "м", "tagged_stair_segments": "шт.", "length_m": "м", "travel_time_s": "с"}
PROBE_PROTOCOL = ("pair_selection", "detour_probe_limit", "population_complete",
                  "presentation_min_stair_reduction_m", "presentation_min_contingency_replaced_length_m",
                  "presentation_deduplicates_same_edge_changes")
LIMITATIONS = (
    "Положение, точки и сеть отражают один снимок OSM; это не полный реестр объектов или официальные границы города.",
    "Показатели описывают только размеченные ориентиры и расчётную пешеходную сеть; сопоставимость зависит от полноты разметки OSM.",
    "Точки прибытия — объекты разметки, в том числе посадочные точки; они не обозначают пересадочные узлы, обслуживаемые линии или движение транспорта.",
    "Посещаемость, фактические заторы, часы работы, частота рейсов, фактическая проходимость и безбарьерность не измерялись.",
    "Сравнение до/после — модель маршрута на том же снимке для одной пары, не динамика по датам и не прогноз роста турпотока.",
    "Число сценариев ограничено правилами отбора, бюджетом проб и схемой покрытия OSM; не служит рейтингом туристического потенциала.",
    "Это межгородское сравнение пешеходной структуры внутри границ. Вывод о туристическом каркасе области требует анализа связей и потоков между городами."
)


class AuditError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise AuditError(message)


def canonical(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha(value, field):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value), f"Invalid {field} fingerprint")
    return value


def count(value):
    return type(value) is int and value >= 0


def real(value):
    return type(value) in (float, int) and math.isfinite(value)


def norm(city):
    return " ".join(unicodedata.normalize("NFKC", city).casefold().replace("ё", "е").split())


def edge_key(edge):
    return canonical([edge["source"], edge["target"], edge["key"]])


def index_routes(rows):
    result = {}
    for row in rows:
        key = row["origin"], row["destination"]
        require(key not in result and key[0] != key[1], "Duplicate or identical route endpoints")
        result[key] = row
    return result


def same(a, b):
    # Source metrics are rounded to 0.001 units. Compare the stored values,
    # allowing only machine rounding noise, not one full output unit.
    return real(a) and real(b) and abs(a - b) <= 1e-8


def compare_trace(scenario, base, alt, diff, arc):
    metrics = {m["id"]: m for m in scenario["metrics"]}
    expected = PATH_METRICS | ({"dependence_on_tested_arc": "шт."} if arc else {})
    require(set(metrics) == set(expected) and len(metrics) == len(scenario["metrics"]), "Unexpected scenario metrics")
    before_keys = {edge_key(ed) for ed in base["edges"]}
    after_keys = {edge_key(ed) for ed in alt["edges"]}
    expectation = {"add": after_keys - before_keys, "retain": before_keys & after_keys,
                   "exclude": before_keys - after_keys}
    require(expectation["add"] and expectation["exclude"], "No changed route geometry")
    for action, keys in expectation.items():
        edges = [edge_key(x["edge"]) for x in scenario["actions"][action]]
        require(len(edges) == len(set(edges)) and set(edges) == keys, f"Contradictory action trace: {action}")
    for id_, unit in expected.items():
        m = metrics[id_]
        require(m["unit"] == unit and m["status"] == "network_calculated", f"Unexpected units/status: {id_}")
        if id_ == "dependence_on_tested_arc":
            require(edge_key(arc) in expectation["exclude"], "Tested directed arc was not avoided")
            left, right, delta = 1, 0, -1
        else:
            left, right, delta = base[id_], alt[id_], diff[id_]
            require(left >= 0 and right >= 0, f"Negative path magnitude: {id_}")
        require(all(same(m[k], x) for k, x in zip(("before", "after", "delta"), (left, right, delta)))
                and same(round(right-left, 3), delta), f"Scenario arithmetic / evidence mismatch: {id_}")
    geo = {f["properties"]["role"]: f["geometry"] for f in scenario["map"]["features"]}
    require(geo == {"corridor": base["geometry"], "alternative": alt["geometry"]} and
            len(scenario["map"]["features"]) == 2, "Scenario geometry does not match traced pair")
    return expectation, {id_: {k: m[k] for k in ("before", "after", "delta", "unit")} for id_, m in metrics.items()}


def audit_scenarios(data, network_sha):
    nd = data["network_diagnostics"]
    routes = index_routes(nd["routes"])
    require(nd["coverage"]["evaluated_pairs"] == len(routes), "Inconsistent modeled pair count")
    reserve = {}
    for f in nd["structural_fragility"]:
        for impact in f["directed_removal_impacts"]:
            key = ((impact["origin"], impact["destination"]), edge_key(f["edge"]))
            require(key not in reserve, "Duplicate directed-removal evidence")
            reserve[key] = impact
    def select(ev, kind):
        pair = tuple(ev[k] for k in ("origin", "destination"))
        require(pair in routes and routes[pair]["status"] == "modeled_on_snapshot", "Pair absent from modeled routes")
        base = routes[pair]["baseline"]
        arc = ev.get("tested_arc")
        if kind == "lower_tagged_stairs":
            require(arc is None, "Stair alternative cannot assert a closed arc")
            opt = routes[pair]["lower_tagged_stair_option"]
            require(opt is not None, "Missing stair alternative proof")
            alt, diff = opt["route"], opt["difference"]
            require(diff["tagged_stairs_m"] <= -nd["coverage"]["presentation_min_stair_reduction_m"],
                    "Stair option falls short of published display gate")
        else:
            require(arc is not None, "Reserve scenario lacks a tested arc")
            impact = reserve.get((pair, edge_key(arc)))
            require(impact is not None and impact["status"] == "detour", "Reserve pair/arc absent from probed detours")
            alt, diff = impact["replacement"], impact["difference"]
            before_by_key = {edge_key(e):e["length_m"] for e in base["edges"]}
            changed = before_by_key.keys() - {edge_key(e) for e in alt["edges"]}
            require(sum(before_by_key[k] for k in changed) >= nd["coverage"]["presentation_min_contingency_replaced_length_m"],
                    "Reserve option falls short of published display gate")
        for field in ("origin_name", "destination_name"):
            label = ev[field]
            require(isinstance(label, str) and label.strip() and
                    not re.fullmatch(r"(?:node|way|relation)/\d+", label), "Anonymous scenario endpoint")
        return pair, base, alt, diff, arc

    scenarios = data["scenarios"]
    require(scenarios and scenarios[0]["id"] == "S0" and scenarios[0]["status"] == "baseline"
            and scenarios[0]["metrics"] == data["metrics"], "Missing or inconsistent S0 baseline")
    require(data["status"] == ("proposals_available" if len(scenarios) > 1 else "diagnostic_only"), "Inconsistent result status")
    result, signatures, representative_pairs, overlap = [], set(), set(), []
    previous = []
    for order, s in enumerate(scenarios[1:], 1):
        kind, ev = s["kind"], s["evidence"]
        require(kind in SCENARIO_KINDS and s["status"] == "proposal" and s["id"] == f"S{order}",
                "Unexpected scenario labels/state")
        require(ev["source_snapshot"] == network_sha, "Scenario source SHA is not this city network")
        pair, base, alt, diff, arc = select(ev, kind)
        require(pair not in representative_pairs, "Repeated representative origin-destination pair")
        representative_pairs.add(pair)
        action, metrics = compare_trace(s, base, alt, diff, arc)
        signature = (kind, frozenset(action["add"]), frozenset(action["exclude"]))
        require(signature not in signatures, "Duplicate scenario intervention was not grouped")
        signatures.add(signature)
        linked = []
        covered_pairs = {pair}
        for e in ev.get("also_for_modeled_pairs", ()):
            key, b, a, _, extra_arc = select(e, kind)
            require(key not in covered_pairs, "Duplicate related modeled pair")
            covered_pairs.add(key)
            bkeys, akeys = ({edge_key(x) for x in path["edges"]} for path in (b, a))
            require(action["add"] == akeys-bkeys and action["exclude"] == bkeys-akeys,
                    "Grouped pair changes different directed edges")
            if extra_arc:
                require(edge_key(extra_arc) in action["exclude"], "Grouped reserve pair does not avoid tested arc")
            linked.append([e["origin_name"], e["destination_name"]])
        changed_keys = action["add"] | action["exclude"]
        for p_id, p_keys, p_pairs in previous:
            shared = changed_keys & p_keys
            shared_pairs = covered_pairs & p_pairs
            if shared or shared_pairs:
                overlap.append({"scenarios":[p_id, s["id"]],"same_directed_edges":len(shared),
                                "same_modeled_pairs":len(shared_pairs)})
        previous.append((s["id"], changed_keys, covered_pairs))
        result.append(dict(id=s["id"], kind=kind, pair=[ev["origin_name"], ev["destination_name"]],
                           representative_metrics=metrics, related_pairs=linked))
    return result, overlap


def utc_stamp(value):
    require(isinstance(value, str) and
            re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value),
            "Snapshot and reference must be exact UTC timestamps")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise AuditError("Invalid calendar date or clock time") from exc


def snapshot_protocol(raw):
    source, t, f = raw["sources"]["pbf"], raw["as_of"], raw["freshness"]
    header = utc_stamp(t)
    require(t == f["osm_timestamp"] == source["osm_timestamp"], "PBF timestamps disagree")
    if raw["input_kind"] == "direct_osm_pbf":
        require(f["status"] == "fresh" and "archive_replay" not in raw,
                "Input is not a coherent fresh snapshot for this recorded run")
        require(type(f["max_age_days"]) is int and f["max_age_days"] > 0, "Invalid freshness limit")
        return {"source_mode": "historically_recorded_fresh", "freshness_limit_days": f["max_age_days"]}
    require(raw["input_kind"] == "archived_osm_pbf", "Unsupported PBF input mode")
    a = raw["archive_replay"]
    reference = utc_stamp(a["reference_as_of_utc"])
    require(reference >= header and reference <= datetime.now(timezone.utc), "Archive reference invalid for PBF header")
    require(f["status"] == "archive_replay" and f["live_freshness_checked"] is False
            and "max_age_days" not in f
            and a["reference_as_of_utc"] == f["reference_as_of_utc"]
            and type(f["age_at_reference_seconds"]) in (int, float)
            and f["age_at_reference_seconds"] == (reference - header).total_seconds(),
            "Archive freshness evidence inconsistent")
    SHA = sha(source["sha256"], "PBF")
    require(a["network_io"] is False and source.get("origin") == "local_pbf"
            and SHA == a["expected_pbf_sha256"]
            and a["implementation_sha256"] == raw["methodology"]["code_sha256"]
            and a["cache_identity"] == raw["cache_identity"]
            and raw["source_run_id"] == sha(raw["cache_identity"], "archive cache")[:32]
            and raw["methodology"]["live_sources"] == []
            and raw["methodology"]["archive_sources"],
            "Archive report is not bound to its local PBF, runtime and cache")
    require(type(source["size"]) is int and source["size"] > 0, "Invalid archive PBF byte count")
    return {"source_mode": "archived_osm_pbf", "reference_as_of_utc": f["reference_as_of_utc"],
            "age_at_reference_seconds": f["age_at_reference_seconds"],
            "archive_expected_sha256": SHA, "archive_size": source["size"],
            "live_freshness_checked": False}


def city_summary(raw, digest, allow_legacy_rounding=False):
    require(raw["schema_version"] == 3 and raw["stage"] == "spatial_city_assessment" and raw["status"] == "partial"
            and raw["input_kind"] in {"direct_osm_pbf", "archived_osm_pbf"},
            "Input is not a V3 partial spatial assessment")
    city = raw["city"]
    require(isinstance(city, str) and bool(norm(city)), "No city name")
    d, m, source, t = (raw[k] for k in ("city_development", "methodology", "sources", "as_of"))
    ac = sha(raw["area_id"], "area id")
    for role in ("pbf", "network", "boundary", "poi"):
        sha(source[role]["sha256"], role)
    require(source["boundary"]["pbf_sha256"] == source["pbf"]["sha256"]
            and d["network_diagnostics"]["source_snapshot"] == source["network"]["sha256"], "Source bindings disagree")
    require(raw["boundary"]["properties"]["name"].casefold() == city.casefold()
            and source["boundary"]["osm_id"] == raw["boundary"]["properties"]["relation_id"]
            and source["boundary"]["region_id"] == raw["boundary"]["properties"]["region_relation_id"],
            "City boundary is not bound to reported identity")
    mode = snapshot_protocol(raw)
    require(all(m[k] is False for k in ("ai_runtime", "manual_review_runtime", "online_geocoder")), "Non-autonomous method")
    sha(m["code_sha256"], "code")
    require(m["code_components"], "Missing code component fingerprints")
    for module, key in m["code_components"].items():
        sha(key, module)
    require(hashlib.sha256(canonical(m["code_components"]).encode()).hexdigest() == m["code_sha256"],
            "Code SHA does not match component manifest")
    th = d["thresholds"]
    require(th == {"minutes":m["threshold_minutes"], "snap_m":m["attachment_limit_m"], "speed_m_s":m["walking_speed_m_s"]},
            "Mismatched methodology versus output thresholds")
    inventory = d["osm_inventory"]
    assessments = d["point_assessment"]
    require(set(inventory) == set(ROLES) and set(assessments) == set(DISPOSITIONS), "Unrecognized bookkeeping categories")
    totals = Counter()
    attached = Counter()
    states, exact_states, exact_within, rounding_diff = (Counter() for _ in range(4))
    identities = set()
    for feature in d["map"]["features"]:
        marker = feature["properties"]
        role = marker.get("role")
        if role not in ROLES:
            continue
        key = role, marker["id"]
        require(key not in identities, "Duplicate marker identity")
        identities.add(key)
        totals[role] += 1
        attached[role] += marker["node_id"] is not None
        if role == "attraction":
            state = marker["assessment"]
            require(state in DISPOSITIONS, "Unrecognized landmark status")
            states[state] += 1
            def combine(a, b):
                return ("gap" if a in {"beyond","no_path"} or b in {"beyond","no_path"}
                        else "good" if a == b == "within" else "unknown")
            exact = tuple(marker[k + "_status"] for k in ("arrival", "food"))
            displayed = marker["assessment_from_arrival"], marker["assessment_to_food"]
            require(state == combine(*displayed), "Displayed assessment contradicts its two indicators")
            for criterion, raw_status, displayed_status in zip(("arrival", "food"), exact, displayed):
                require(raw_status in {"within","beyond","no_path","unknown"}, "Unrecognized exact criterion status")
                exact_within[criterion] += raw_status == "within"
                if raw_status != displayed_status:
                    require(allow_legacy_rounding, "Rounded marker contradicts exact status; use corrected runs, or explicitly enable forensic audit")
                    require(raw_status == "beyond" and displayed_status == "within" and
                            marker[criterion+"_minutes"] == m["threshold_minutes"],
                            "Point indicator has contradiction unrelated to boundary rounding")
                    rounding_diff[criterion] += 1
            corrected = combine(*exact)
            exact_states[corrected] += 1
            rounding_diff["combined"] += state != corrected
    for role in ROLES:
        c = inventory[role]
        require(count(c["records"]) and count(c["attached"]) and c["records"] == totals[role]
                and c["attached"] == attached[role], f"Inventory and map disagree: {role}")
    require(all(count(assessments[k]) and assessments[k] == states[k] for k in DISPOSITIONS), "Point statuses don't add up")
    base = {r["id"]:r["value"] for r in d["metrics"]}
    for selector in ("arrival", "food"):
        expected = exact_within[selector] if attached[selector] and attached["attraction"] else None
        require(base[selector+"_covered"] == expected, f"Exact point status and modeled coverage differ: {selector}")
    for role in ("traffic_congestion", "actual_visitation", "transit_frequency"):
        require(d[role]["value"] is None and d[role]["status"] == "unknown" and bool(d[role]["reason"]),
                f"Unjustified current operating condition: {role}")
    scenarios, overlaps = audit_scenarios(d, source["network"]["sha256"])
    coverage = d["network_diagnostics"]["coverage"]
    require(coverage["population_complete"] is False, "Partial selection cannot assert citywide route coverage")
    modeled = sum(r["status"] == "modeled_on_snapshot" for r in d["network_diagnostics"]["routes"])
    denominator = inventory["attraction"]["records"]
    audited_counts = {k:exact_states[k] for k in DISPOSITIONS}
    status = ("proposals_found" if scenarios else
              "no_proposals_in_checked_pairs" if modeled else "no_modeled_pairs")
    return {
        "name":city, "area_id":ac, "boundary_relation":source["boundary"]["osm_id"],
        "input_sha256":digest, "network_sha256":source["network"]["sha256"],
        "inventory":inventory,
        "assessment":{"denominator":denominator,"counts":audited_counts,"source_map_counts":assessments,
                      "threshold_rounding_differences":{k:rounding_diff[k] for k in ("arrival","food","combined")},
                      "share_percent":{k:(round(v/denominator*100, 2) if denominator else None) for k,v in audited_counts.items()}},
        "route_pairs":{"evaluated":coverage["evaluated_pairs"],"modeled":modeled,
                       "detour_probes":coverage["evaluated_detour_probes"]},
        "scenario_status":status, "scenario_counts":dict(Counter(s["kind"] for s in scenarios)),
        "scenarios":scenarios, "within_city_scenario_overlaps":overlaps,
    }, {"as_of":t, "pbf_sha256":source["pbf"]["sha256"], "methodology":m, "thresholds":th,
        "probe_protocol":{k:coverage[k] for k in PROBE_PROTOCOL}, **mode,
        "boundary_region":source["boundary"]["region_id"]}


def file_sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def json_unique(pairs):
    record = dict(pairs)
    require(len(record) == len(pairs), "Duplicate JSON object key")
    return record


def assemble(paths, unavailable=(), expected=(), pbf=None, allow_legacy_rounding=False):
    rows, common, seen, area_ids, boundary_ids = [], None, set(), set(), set()
    for path in paths:
        try:
            content = Path(path).read_bytes()
            raw = json.loads(content, object_pairs_hook=json_unique)
            row, protocol = city_summary(raw, hashlib.sha256(content).hexdigest(), allow_legacy_rounding=allow_legacy_rounding)
            name = norm(row["name"])
            require(name not in seen and row["area_id"] not in area_ids and
                    row["boundary_relation"] not in boundary_ids, "City or authoritative area repeated")
            if common is not None:
                mismatch = sorted(key for key in common.keys() | protocol.keys()
                                  if key not in common or key not in protocol
                                  or canonical(common[key]) != canonical(protocol[key]))
                require(not mismatch, "Not comparable; different " + ", ".join(mismatch))
            else:
                common = protocol
            rows.append(row)
            seen.add(name)
            area_ids.add(row["area_id"])
            boundary_ids.add(row["boundary_relation"])
        except (AuditError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
            raise AuditError(f"{path}: {exc}") from exc
    require(bool(rows), "No audited runs supplied")
    missing = []
    for item in unavailable:
        city, sep, reason = item.partition("=")
        key = norm(city)
        require(bool(key and sep and reason.strip()) and key not in seen, f"Invalid/repeated unavailable city: {item}")
        missing.append(dict(name=city.strip(), reason=reason.strip(), scenario_status="unavailable_input"))
        seen.add(key)
    expected_keys = {norm(city) for city in expected}
    require(len(expected_keys) == len(expected) and "" not in expected_keys, "Invalid expected cities list")
    if expected_keys:
        missing_keys, unexpected = expected_keys - seen, seen - expected_keys
        require(not missing_keys and not unexpected, f"Declared cohort mismatch: absent={sorted(missing_keys)}, unexpected={sorted(unexpected)}")
    archived = common["source_mode"] == "archived_osm_pbf"
    if archived:
        require(pbf is not None, "Archived cohort requires supplying the original local PBF")
        require(Path(pbf).stat().st_size == common["archive_size"], "Archive PBF byte count differs")
    if pbf is not None:
        require(file_sha(pbf) == common["pbf_sha256"], "Supplied PBF bytes do not match the common source SHA-256")
    return {
        "schema_version":SUMMARY_SCHEMA,
        "comparison_status":"comparable_same_input_protocol" if len(rows) >= 2 else "single_audited_baseline",
        "scope":dict(audited_cities=len(rows), unavailable_cities=len(missing), expected=list(expected),
                     confidence="model_only", regional_topology_assessed=False),
        "data_integrity":dict(pbf_bytes_rehashed=pbf is not None,
                              city_layer_sha_checked="manifest_bindings_only", allow_legacy_rounding=allow_legacy_rounding,
                              coverage="output_arithmetic_and_existing_trace_consistency_not_independent_model_recalculation"),
        "shared_protocol":common, "cities":sorted(rows,key=lambda x:norm(x["name"])),
        "unavailable":sorted(missing,key=lambda x:norm(x["name"])), "limitations":list(LIMITATIONS),
    }


def md_cell(value):
    return str(value).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace("|","&#124;").replace("\n"," ").replace("\r"," ")


def markdown(result):
    protocol = result["shared_protocol"]
    mode_line = (f"Офлайн-повтор архивного PBF; контрольный момент UTC: {protocol['reference_as_of_utc']}. "
                 "Текущая свежесть не проверялась." if protocol["source_mode"] == "archived_osm_pbf" else
                 "Свежесть зафиксирована на момент исходного расчёта, не на сегодня.")
    lines = ["# Сопоставление городов: пешеходная структура и сценарии", "",
             mode_line,
             f"Срез OSM: **{protocol['as_of']}**. Рассчитано городов: **{len(result['cities'])}**; недоступно: **{len(result['unavailable'])}**.",
             f"Один PBF, одна версия расчёта. Порог **{protocol['thresholds']['minutes']} мин**, "
             f"скорость **{protocol['thresholds']['speed_m_s']} м/с**, привязка до **{protocol['thresholds']['snap_m']} м**.",
             f"SHA-256 снимка: `{protocol['pbf_sha256']}`.",
             f"Хеш исходного расчётного кода: `{protocol['methodology']['code_sha256']}`.",
             "Геометрия: © OpenStreetMap contributors (ODbL).",
             ("Хеш PBF пересчитан по файлу." if result["data_integrity"]["pbf_bytes_rehashed"]
              else "Хеши сопоставлены по манифестам расчёта; байты PBF не предоставлены."),
             "", "## Исходное состояние", "",
             "| Город | Ориентиров в OSM | Оба условия: прибытие и питание | Есть выявленный сетевой дефицит | Неизвестно | Узлы и посадочные точки: привязано / всего | Питание: привязано / всего | Пары: рассчитано / проверено |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    def fmt_share(a, k):
        v, n = a["counts"][k], a["denominator"]
        share = a["share_percent"][k]
        return f"{v} / {n} ({share:.2f}%)" if share is not None else "0 / 0 (нет знаменателя)"
    labels = {"lower_tagged_stairs":"Меньше лестничных метров", "contingency_route":"Резервный маршрут"}
    for c in result["cities"]:
        a, counts, pairs = c["assessment"], c["inventory"], c["route_pairs"]
        slots = [c["name"], a["denominator"], *(fmt_share(a,k) for k in DISPOSITIONS),
                 *(f"{counts[k]['attached']} / {counts[k]['records']}" for k in ("arrival", "food")),
                 f"{pairs['modeled']} / {pairs['evaluated']}"]
        lines += ["| " + " | ".join(map(md_cell,slots)) + " |"]
    for row in result["unavailable"]:
        lines += ["| " + md_cell(row["name"]) + " | нет данных | — | — | — | — | — | — |"]
    lines += ["", "Проценты используют все размеченные ориентиры города, включая неизвестные. "
              "Близость рассчитана по направленной пешеходной сети, а не по прямой. Для порога использованы "
              "исходные признаки сети до округления минут, а не подпись на карте. "
              "К сетевому дефициту относится хотя бы один рассчитанный путь за порогом или отсутствие пути в графе; "
              "неизвестный результат не считается отсутствием услуги."]
    for row in result["cities"]:
        differ = row["assessment"]["threshold_rounding_differences"]
        if any(differ.values()):
            lines += [f"- {md_cell(row['name'])}: округление изменило признак прибытия у {differ['arrival']} точек, "
                      f"питания у {differ['food']}; итоговую категорию у {differ['combined']}."]
    lines += ["", "## Сценарии: сравнение того же пункта отправления и назначения", "",
              "| Город / вариант | Откуда → куда | Вид | Лестницы, м: до → после (Δ) | Длина, м: до → после (Δ) | Время, с: до → после (Δ) | Проверяемый участок |",
              "|---|---|---|---|---|---|---|"]
    notes = []
    for c in result["cities"]:
        for s in c["scenarios"]:
            m = s["representative_metrics"]
            def change(k):
                row=m[k]
                return f"{row['before']:.3f} → {row['after']:.3f} ({row['delta']:+.3f})"
            slots = [f"{c['name']} / {s['id']}", " → ".join(s["pair"]), labels[s["kind"]],
                     *(change(k) for k in ("tagged_stairs_m","length_m","travel_time_s")),
                     "1 → 0 проходов" if s["kind"] == "contingency_route" else "—"]
            lines += ["| " + " | ".join(map(md_cell,slots)) + " |"]
            if s["related_pairs"]:
                other = "; ".join(" → ".join(pair) for pair in s["related_pairs"])
                notes.append(f"- {md_cell(c['name'])} / {s['id']}: те же изменения рёбер найдены также для {md_cell(other)}. "
                             "Таблица не переносит значения времени или длины на эти пары.")
        if c["scenario_status"] != "proposals_found":
            label = ("нет предложений среди проверенных пар" if c["scenario_status"] == "no_proposals_in_checked_pairs"
                     else "нет рассчитанных пар; сделать вывод о сценариях нельзя")
            notes.append(f"- {md_cell(c['name'])}: {label}.")
        for overlap in c["within_city_scenario_overlaps"]:
            a,b = overlap["scenarios"]
            notes.append(f"- {md_cell(c['name'])} / {a} и {b}: общих изменённых направленных рёбер "
                         f"{overlap['same_directed_edges']}, общих пар {overlap['same_modeled_pairs']}. Эффекты не складываются.")
    notes.extend(f"- {md_cell(c['name'])}: нет результата: {md_cell(c['reason'])}." for c in result["unavailable"])
    if notes:
        lines += ["", *notes]
    p = protocol["probe_protocol"]
    lines += ["", f"Пороги показа: уменьшение лестничной длины ≥ {p['presentation_min_stair_reduction_m']} м; "
              f"замена исходного участка в резерве ≥ {p['presentation_min_contingency_replaced_length_m']} м. "
              "Это правила отбора для отчёта, а не нормативы или подтверждённые в поле эффекты.", "",
              "## Ограничения для ВКР", "", *(f"- {line}" for line in result["limitations"]), ""]
    return "\n".join(lines)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--expected", action="append", default=[], metavar="ГОРОД")
    p.add_argument("--unavailable", action="append", default=[], metavar="ГОРОД=ПРИЧИНА")
    p.add_argument("--pbf", type=Path, help="Re-hash original PBF bytes against common provenance")
    p.add_argument("--allow-legacy-rounding", action="store_true", help="Forensic only: audit pre-fix rounding mismatch using exact statuses")
    p.add_argument("--out", type=Path, required=True, help="New structured JSON report")
    p.add_argument("--markdown", type=Path, required=True, help="New human-readable Markdown report")
    args=p.parse_args(argv)
    try:
        require(args.out.resolve() != args.markdown.resolve(), "Use two different report paths")
        require(not args.out.exists() and not args.markdown.exists(), "Refusing to overwrite existing output")
        require(args.out.parent.is_dir() and args.markdown.parent.is_dir(), "Output directory missing")
        report=assemble(args.runs,args.unavailable,args.expected,args.pbf,args.allow_legacy_rounding)
        outputs = (json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n", markdown(report))
        for path, buffer in zip((args.out, args.markdown), outputs):
            with path.open("x", encoding="utf-8") as f:
                f.write(buffer)
        return 0
    except (AuditError, OSError) as exc:
        print(f"Audit failed: {exc}",file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
