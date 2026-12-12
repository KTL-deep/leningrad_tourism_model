import json
from pathlib import Path

import streamlit as st

from src.pipeline.walking_accessibility import analyze_walking, read_walking_report
from src.presentation.product_ui import require_view
from src.presentation.views import map_spec


view = require_view()
run_id = view["run"]["run_id"]
store = Path(st.session_state.product_store)
key = "product_walking_result"
st.caption("Пешая сеть по сохранённому снимку OpenStreetMap. Расчёт выполняется без обновления источников.")
if st.button("Рассчитать пешие маршруты", type="primary"):
    st.session_state.pop(key, None)
    try:
        with st.spinner("Проверяем дорожные узлы и считаем время по сети…"):
            report = analyze_walking(store, run_id)
        st.session_state[key] = (str(store), run_id, report["snapshot_id"])
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        st.error("Пеший расчёт не выполнен. Исходный проект сохранён.")
        st.text(str(exc))

saved = st.session_state.get(key)
if not saved or saved[:2] != (str(store), run_id):
    st.info("Программа сама подберёт до трёх примеров: от вокзала или автостанции к ближайшим по прямой объектам посещения. Время оценит по дорожной сети.")
    st.stop()
try:
    report = read_walking_report(store, saved[2], run_id)
except (OSError, ValueError, TypeError, KeyError) as exc:
    st.error("Сохранённый расчёт не прошёл проверку.")
    st.text(str(exc))
    st.stop()

quality = report["quality"]
col1, col2, col3 = st.columns(3)
col1.metric("Узлы пешей сети", quality["graph_nodes"])
col2.metric("Направленные отрезки", quality["graph_directed_edges"])
col3.metric("Компоненты связности", quality["weak_components"])
st.caption(f"Скорость в модели: {report['profile']['speed_m_s'] * 3.6:.1f} км/ч. "
           f"Дата данных OSM: {report['osm_base_timestamp'] or 'неизвестна'}. {report['attribution']}.")
st.info("Время оценочное. Привязка к ближайшему дорожному узлу не подтверждает вход. "
        "Подход от такого узла, часы работы и достаточность охвата пока не проверены.")

routes = report["routes"]
if not routes:
    st.info("В пределах города не найдены пары с именованным вокзалом или автостанцией и объектом посещения в том же снимке.")
else:
    statuses = {"estimated": "Оценка по сети", "conditional_estimate": "Условная оценка",
                "unreachable_in_model": "Связь не найдена в модели", "unknown": "Неизвестно"}
    rows = []
    for route in routes:
        start, end = route["endpoints"]
        rows.append({"Откуда": start["name"], "Куда": end["name"],
                     "Результат": statuses[route["status"]],
                     "Длина по сети, м": round(route["length_m"]) if "length_m" in route else None,
                     "Время по сети, мин": round(route["time_s"] / 60, 1) if "time_s" in route else None})
    st.dataframe(rows, hide_index=True)
    spec = map_spec(view["collection"], view["network"], [], show_roads=False)
    features = [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": item["coordinates"]},
                 "properties": {"status": statuses[item["status"]],
                                "destination": item["endpoints"][1]["name"]}}
                for item in routes if len(item.get("coordinates", ())) >= 2]
    if features:
        spec["layer"].append({
            "data": {"values": features},
            "mark": {"type": "geoshape", "strokeWidth": 3},
            "encoding": {"stroke": {"field": "properties.status", "type": "nominal", "title": "Сетевой путь"},
                         "tooltip": {"field": "properties.destination", "type": "nominal", "title": "Назначение"}},
        })
        st.vega_lite_chart(spec=spec, width="stretch", theme=None,
                           alt="Расчётные пути между узлами пешей сети, без неподтверждённых подходов")
with st.expander("Качество сети и основания расчёта"):
    st.json(quality, expanded=False)
    st.json({"sources": report["sources"], "graph_sha256": report["graph_sha256"]}, expanded=False)
st.download_button("Скачать отчёт о пешем расчёте",
                   json.dumps(report, ensure_ascii=False, indent=2), "walking-accessibility.json", "application/json")
