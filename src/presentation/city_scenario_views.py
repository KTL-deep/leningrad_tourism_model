"""Presentation and export of verified city scenario reports."""

import json
from pathlib import Path

import streamlit as st

from src.pipeline.city_scenarios import analyze_city, latest_city_report, read_city_report
from src.presentation.product_ui import require_view
from src.presentation.views import map_spec


_ACTION_STATUS = {"baseline": "Исходное состояние", "conditional_experiment": "Условный сценарий",
                  "not_formed": "Не сформирован"}
_CHECK_STATUS = {"conditional_covered": "Доступно в модели", "not_covered_in_model": "Не покрыто в модели",
                 "unknown": "Неизвестно", "osm_candidates_only": "Наблюдения OSM",
                 "no_candidate_in_checked_network": "На проверенной сети не найдено",
                 "conditionally_feasible": "Условно осуществима",
                 "not_feasible_in_tested_chain": "Не проходит условия проверки"}
_ROLES = {"arrival": "Пункт прибытия", "museum": "Музей", "park_gate": "Парковый вход",
          "park_landmark": "Ориентир в парке", "detour_landmark": "Ориентир обхода",
          "service": "Парковый туалет", "closed_link": "Закрытый переход", "mapped_landmark": "Наблюдение OSM"}
_DIAGNOSIS = {"food": "Питание", "toilets": "Туалеты", "water": "Питьевая вода", "accommodation": "Размещение"}
_REASONS = {
    "unverified_network_connection": "Связь между привязками не подтверждена.",
    "unverified_opening_hours": "Часы работы не подтверждены.",
    "closed_in_profile": "Объект закрыт в рассматриваемом режиме.",
    "outside_visit_window": "Не укладывается в окно работы объекта.",
    "time_budget_exceeded": "Превышено модельное время поездки.",
}


def _time(value):
    h, m = divmod(int(value), 60)
    return f"{h:02d}:{m:02d}"


def _pretty_state(report, code):
    return next(s for s in report["scenarios"] if s["id"] == code)


def _scenario_rows(report):
    size = len(report["service_sample"]["anchors"]) * len(report["service_sample"]["minutes"])
    return [{"Вариант": s["id"], "Содержание": s["name"], "Меры": ", ".join(s.get("actions", ())) or "—",
             "Ситуации с доступом": f"{s['conditionally_covered']} из {size}" if "conditionally_covered" in s else "—",
             "Осуществимые цепочки": s.get("trip_count"),
             "Медиана пути среди покрытых, мин": s.get("median_walk_minute_among_covered"),
             "Доп. часы работы / сутки": s.get("added_staffed_hours_per_day"),
             "Статус": _ACTION_STATUS[s["status"]]} for s in report["scenarios"]]


def markdown_report(report):
    """Portable scientific result; details remain in the downloadable JSON."""
    area = report["area_name"].split(",")[0]
    lines = [f"# Сценарии развития: {area}", "",
             str(report["node_role"]), "",
             f"Дата условий: {report['identity']['reference_date']}; данные OSM: {report['osm_base_timestamp'] or 'неизвестно'}.",
             f"Снимок расчёта: `{report['snapshot_id']}`.", "",
             "| Вариант | Меры | Доступность | Цепочки | Доп. часы/сутки |",
             "| --- | --- | --- | --- | --- |"]
    for row in _scenario_rows(report):
        values = [row[key] for key in ("Вариант", "Меры", "Ситуации с доступом", "Осуществимые цепочки", "Доп. часы работы / сутки")]
        lines.append("| " + " | ".join("—" if value is None else str(value) for value in values) + " |")
    lines += ["", "## Мероприятия и условия", ""]
    for action in report["actions"]:
        lines += [f"- {action['id']}. {action['title']}. {action['legal_scope']}"]
    lines += ["", "## Источники и пределы", ""]
    for key, item in report["sources"].items():
        lines.append(f"- [{item.get('kind', key)}]({item['url']}): {item['status']}.")
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"


def _map(view, report, selection):
    spec = map_spec(view["collection"], view["network"], [], show_roads=False)
    actions = set(selection.get("actions", ()))
    points = []
    for feature in report["map"]["features"]:
        if feature["geometry"]["type"] != "Point":
            continue
        props = feature["properties"]
        role = _ROLES[props["role"]]
        if any(a["facility"] == props["id"] and a["id"] in actions for a in report["actions"]):
            role = "Предложенная мера"
        points.append({"x": feature["geometry"]["coordinates"][0], "y": feature["geometry"]["coordinates"][1],
                       "name": props["name"], "role": role})
    paths = []
    for itinerary in selection.get("trips", ()):
        for leg in itinerary.get("legs", ()):
            if len(leg.get("coordinates", ())) >= 2:
                paths.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": leg["coordinates"]},
                              "properties": {"itinerary": itinerary["id"] + " · " + itinerary["name"]}})
    if paths:
        spec["layer"].append({"data": {"values": paths}, "mark": {"type": "geoshape", "strokeWidth": 2.4},
                              "encoding": {"stroke": {"field": "properties.itinerary", "type": "nominal", "title": "Условные маршруты"}}})
    blocked = [f for f in report["map"]["features"] if f["properties"]["role"] == "closed_link"]
    if blocked:
        spec["layer"].append({"data": {"values": blocked},
                              "mark": {"type": "geoshape", "stroke": "#c20f37", "strokeWidth": 3.8},
                              "encoding": {"tooltip": {"field": "properties.name", "type": "nominal"}}})
    spec["layer"].append({"data": {"values": points}, "mark": {"type": "circle", "size": 80},
                          "encoding": {"longitude": {"field": "x", "type": "quantitative"},
                                       "latitude": {"field": "y", "type": "quantitative"},
                                       "color": {"field": "role", "type": "nominal", "title": "Объекты города"},
                                       "tooltip": {"field": "name", "type": "nominal", "title": "Название"}}})
    # Frame the pilot anchors; the full-size city context remains in the source layers.
    if points:
        focus = {"type": "MultiPoint", "coordinates": [[p["x"], p["y"]] for p in points]}
        spec["projection"] = {"type": "mercator", "fit": {"type": "Feature", "geometry": focus, "properties": {}}}
        for layer in spec["layer"]:
            layer["mark"]["clip"] = True
    return spec


def _overview(view, report):
    st.write(report["node_role"])
    st.caption("Покрытие — число заданных сочетаний места и времени с доступом к работающему парковому туалету. "
               "Дополнительные часы — часы работы точки, не расходы в рублях.")
    st.dataframe(_scenario_rows(report), hide_index=True)
    by_budget = report["budget_comparison"]
    if by_budget and report["status"] == "research_pilot":
        first = by_budget[0]
        selected_measure = ", ".join(first["network"]["actions"]) or "без дополнительных мер"
        st.info(f"При лимите {first['limit_staffed_hours_per_day']} ч/сутки расчёт выбирает: {selected_measure}. "
                "Рабочий режим нужно согласовать с оператором.")
    selected = st.selectbox("Показать на карте", [s["id"] for s in report["scenarios"]
                                               if s["status"] != "not_formed"])
    scenario = _pretty_state(report, selected)
    st.vega_lite_chart(spec=_map(view, report, scenario), width="stretch", theme=None,
                       alt="Карта городского узла: меры, условные пути и закрытый переход")
    if scenario.get("sensitivity"):
        st.caption("Проверка порога пешего доступа: " + "; ".join(
            f"{minutes} мин → {count} ситуаций" for minutes, count in sorted(scenario["sensitivity"].items(), key=lambda p: int(p[0]))
        ))
    with st.expander("Бюджетные пределы и сравнение с расстоянием по прямой"):
        st.dataframe([{"Лимит часов": row["limit_staffed_hours_per_day"],
                       "По сети": ", ".join(row["network"]["actions"]) or "S0",
                       "Доступность по сети": row["network"]["conditionally_covered"],
                       "По прямой": ", ".join(row["straight_line_baseline_evaluated_on_network"]["actions"]) or "S0",
                       "Доступность этого выбора по сети": row["straight_line_baseline_evaluated_on_network"]["conditionally_covered"]}
                      for row in by_budget], hide_index=True)
    if by_budget:
        first = by_budget[0]
        st.caption("Выбор при минимальном ресурсе и разных порогах: " + "; ".join(
            f"{minutes} мин → {', '.join(measures) or 'S0'}"
            for minutes, measures in sorted(first["network_threshold_sensitivity"].items(), key=lambda p: int(p[0]))
        ))
    event = report.get("controlled_event")
    if event:
        st.write(f"**Контрольное событие.** Если временно закрыть «{report['points'][event['outage']]['name']}», "
                 f"исходный пакет покрывает {event['frozen']['conditionally_covered']} ситуаций, "
                 f"а пересчитанный — {event['recalculated']['conditionally_covered']} при том же лимите. "
                 "Это условие эксперимента, а не наблюдавшееся закрытие.")
    with st.expander("Источники и условия"):
        operator = report["operator_discovery"]
        if operator.get("url"):
            st.markdown(f"Сайт найден по объектам OSM: [{operator['host']}]({operator['url']}).")
        for item in report["sources"].values():
            st.markdown(f"- [{item['kind']}]({item['url']}): " +
                        ("разобрано" if item["status"] == "parsed" else "сведения неизвестны"))
        for item in report["limitations"]:
            st.write(item)
    st.download_button("Скачать отчёт для ВКР", markdown_report(report), "city-scenario-report.md", "text/markdown")
    st.download_button("Скачать полный расчёт", json.dumps(report, ensure_ascii=False, indent=2),
                       "city-scenario-report.json", "application/json")


def _services(report):
    points = report["points"]
    st.caption("Парковые туалеты проверяются по опубликованному режиму. Данные OSM об остальных услугах — наблюдения.")
    period = report.get("published_schedule_period")
    if period:
        st.caption("Период подтверждённого графика: " + " — ".join(period))
    st.dataframe([{"Туалет": points[k]["name"], "Режим": "Неизвестно" if window is None else "Закрыт"
                   if not window else f"{_time(window[0])}–{_time(window[1])}",
                   "Есть привязка для проверки": points[k]["point"] is not None}
                  for k, window in report["published_toilet_windows"].items()], hide_index=True)
    s0 = _pretty_state(report, "S0")
    st.dataframe([{"Место": points[r["anchor"]]["name"], "Время": _time(r["minute"]),
                   "Доступность": _CHECK_STATUS[r["status"]],
                   "Пешком, мин": round(r["walk_s"] / 60, 1) if r["walk_s"] is not None else None}
                  for r in s0["coverage"]], hide_index=True)
    with st.expander("Городские услуги по картографическим наблюдениям"):
        st.dataframe([{"Точка": points[row["anchor"]]["name"], "Вид": _DIAGNOSIS[row["category"]],
                       "Статус": _CHECK_STATUS[row["status"]], "Наблюдения в пределах порога": row["mapped_candidates"]}
                      for row in report["city_service_diagnosis"]], hide_index=True)


def _restrictions(report):
    restrictions = report["operating_restrictions"]
    if not restrictions:
        st.info("Опубликованные закрытия на поддерживаемом источнике не найдены или источник недоступен.")
    for restriction in restrictions:
        if restriction["status"] == "blocked":
            st.warning(f"{restriction['name']}: исключён из туристических маршрутов по сообщению оператора.")
        else:
            st.info(f"{restriction['name']}: закрытие опубликовано, точная линия в OSM не установлена.")
        st.markdown(f"[Официальная информация]({restriction['source']['url']})")
    legal = report["legal"]
    st.write(legal["note"])
    st.write("Требуют проверки: " + "; ".join(legal["unknown"]) + ".")


def _trips(report):
    options = [s["id"] for s in report["scenarios"] if s.get("trips")]
    if not options:
        st.info("Не найдены исходные данные для проверяемых цепочек.")
        return
    scenario = st.selectbox("Сценарий", options)
    selected = _pretty_state(report, scenario)
    st.caption("Проверены заданные цепочки и окна посещения. Время в пути оценено по сети, без очередей и расписаний транспорта.")
    st.dataframe([{"Поездка": r["name"], "Статус": _CHECK_STATUS[r["status"]],
                   "Причина": _REASONS.get(r["reason"], ""), "Длительность, мин": r.get("elapsed_minute")}
                  for r in selected["trips"]], hide_index=True)


def _actions(report):
    for item in report.get("priority_checks", ()):
        st.info(f"До изменения инфраструктуры: {item['name']}. {item['measure']}")
    if not report["actions"]:
        st.info("Недостаточно проверенных данных для формирования мер.")
    for action in report["actions"]:
        with st.container(border=True):
            st.subheader(f"{action['id']} · {action['title']}")
            if action["eligible_for_experiment"]:
                st.write(f"Дополнительно {action['added_staffed_hours_per_day']:g} ч работы точки в сутки.")
            else:
                st.info("Недостаточно исходных сведений для проверки этого варианта.")
            st.write(action.get("diagnosis", ""))
            st.caption(f"Этап {action['phase']}. {action['legal_scope']}")
            st.write(action["owner_role"])


def render_city_report(page="overview"):
    view = require_view()
    store = Path(st.session_state.product_store)
    run_id = view["run"]["run_id"]
    key = "product_city_scenario"
    saved = st.session_state.get(key)
    valid = saved and saved[:2] == (str(store), run_id)
    if page == "overview":
        offline = st.checkbox("Только сохранённые источники", help="Не обновлять данные музея в сети.")
        if st.button("Рассчитать сценарии", type="primary"):
            try:
                with st.spinner("Проверяем источники, условия поездок и сочетания мер…"):
                    fresh = analyze_city(store, run_id, offline=offline)
                saved = (str(store), run_id, fresh["snapshot_id"])
                st.session_state[key] = saved
                valid = True
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                st.error("Сценарный расчёт не выполнен. Исходный проект сохранён.")
                st.text(str(exc))
    if not valid:
        archive = latest_city_report(store, run_id, view["run"]["area_id"])
        if archive is not None:
            saved = (str(store), run_id, archive["snapshot_id"])
            st.session_state[key] = saved
            valid = True
    if not valid:
        if page == "overview":
            st.info("Расчёт сам находит поддерживаемого оператора в данных территории и читает опубликованные документы.")
        else:
            st.info("Показатели появятся после расчёта для открытой версии территории.")
            st.page_link("app_pages/scenarios.py", label="Перейти к сценарию")
        return
    try:
        report = read_city_report(store, saved[2], run_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        st.error("Отчёт не прошёл проверку.")
        st.text(str(exc))
        return
    st.caption(f"Условия: {report['identity']['reference_date']} · {report['attribution']}")
    if page == "overview":
        _overview(view, report)
    else:
        {"services": _services, "trips": _trips, "restrictions": _restrictions, "actions": _actions}[page](report)
