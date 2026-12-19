"""Read-only Streamlit presenter for a city's V3 diagnosis, scenario and effects.

The caller supplies Streamlit to keep presentation transforms testable without it.
This module does not compute anything about the city or operate the map.
"""

from collections.abc import Mapping
from math import isfinite


UNKNOWN = "Нет данных"
ACTION_ORDER = (
    ("add", "Добавляет"),
    ("retain", "Оставляет"),
    ("exclude", "Исключает"),
)
_STATUS = {
    "observed": "Наблюдение",
    "osm_observation": "Наблюдение OSM",
    "observed_strength": "Подтверждённое преимущество",
    "confirmed_strength": "Подтверждённое преимущество",
    "observed_problem": "Подтверждённая проблема",
    "confirmed_problem": "Подтверждённая проблема",
    "calculated": "Рассчитано",
    "network_calculated": "Расчёт по сети",
    "calculated_on_network": "Расчёт по сети",
    "structural_hypothesis": "Гипотеза по структуре",
    "structural_bottleneck": "Структурное узкое место",
    "estimated": "Оценка модели",
    "partial": "Частично",
    "conditional": "Условная оценка",
    "conditional_experiment": "Условная модель",
    "proposal": "Предложение",
    "proposed": "Предложено",
    "retained": "Оставлено",
    "excluded": "Исключено",
    "proposals_available": "Сформированы предложения",
    "baseline": "Исходное состояние",
    "confirmed": "Подтверждено",
    "verified": "Проверено",
    "reviewed": "Проверено",
    "verified_binding": "Привязка проверена",
    "not_observed": "Не обнаружено в проверенных данных",
    "unknown": UNKNOWN,
    "no_data": UNKNOWN,
    "missing": UNKNOWN,
    "data_unavailable": UNKNOWN,
    "failed": "Источник недоступен",
    "unverified": "Не подтверждено",
    "not_formed": "Не сформирован",
    "not_calculated": "Не рассчитано",
    "not_computed": "Не рассчитано",
    "not_evaluated": "Не оценено",
    "requires_review": "Требуется проверка",
    "not_applicable": "Неприменимо",
    "diagnostic_only": "Только диагностика",
    "network_comparison": "Сравнение сети",
    "no_path": "Путь не найден в проверенной сети",
    "blocked": "Проход закрыт",
}
_UNKNOWN_STATES = {
    "unknown", "no_data", "missing", "data_unavailable", "failed", "unverified",
    "not_formed", "not_computed", "not_calculated", "not_evaluated", "not_applicable",
    "requires_review", "no_path", "blocked", "нет_данных", "неизвестно", "не_оценено",
    "не_рассчитано", "неприменимо", "не_подтверждено",
}
_STRENGTH = {"strength", "good", "observed_strength", "confirmed_strength", "positive", "works"}
_CATEGORY = {
    "access": "Доступность",
    "accessibility": "Доступность",
    "arrival": "Прибытие",
    "transit": "Общественный транспорт",
    "connectivity": "Связность сети",
    "bottleneck": "Узкое место сети",
    "structural_bottleneck": "Узкое место сети",
    "structural_gap": "Разрыв сети",
    "disconnected": "Разрыв сети",
    "unreachable": "Недостижимость в модели",
    "unlinked": "Нет привязки к сети",
    "detour": "Обход",
    "barrier": "Барьер",
    "closure": "Эксплуатационное ограничение",
    "legal": "Правовые ограничения",
    "resources": "Ресурсы",
    "resource": "Ресурсы",
    "services": "Услуги",
    "service": "Услуги",
    "service_gap": "Непокрытая зона услуг в модели",
    "food": "Питание",
    "data": "Качество исходных данных",
    "data_gap": "Недостающие данные",
    "strength": "Преимущество",
}


def _items(value):
    return value if isinstance(value, (list, tuple)) else ()


def _records(value):
    return (item for item in _items(value) if isinstance(item, Mapping))


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _code(value):
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _title(value, fallback):
    if isinstance(value, Mapping):
        value = next((_text(value.get(k)) for k in ("label", "title", "name", "summary")
                      if _text(value.get(k))), "")
    return _text(value) or fallback


def _number(value):
    # bool is an int in Python, but a Boolean is not a measured zero or one.
    return type(value) is int or (type(value) is float and isfinite(value))


def _fmt(value, *, delta=False, allow_text=False):
    if _number(value):
        if value == 0:
            return "0"
        prefix = "+" if delta and value > 0 else ""
        return prefix + (str(value) if type(value) is int else format(value, ".12g").replace(".", ","))
    if allow_text and _code(value) not in _UNKNOWN_STATES:
        return _text(value) or UNKNOWN
    return UNKNOWN


def _status(value, default="Статус не указан"):
    raw = _text(value)
    if not raw:
        return default
    if _code(raw) in _STATUS:
        return _STATUS[_code(raw)]
    if any("а" <= c <= "я" or c == "ё" for c in raw.lower()):
        return raw
    return "Статус не распознан"


def _brief_evidence(value):
    """Show only short, human-readable assertions; full source detail remains in the report."""
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, Mapping):
        return next((_text(value.get(key)) for key in ("reason", "summary", "description", "title", "label")
                     if _text(value.get(key))), "")
    if isinstance(value, (list, tuple)):
        return "; ".join(detail for detail in (_brief_evidence(row) for row in value[:3]) if detail)
    return ""


def _reason(item):
    return next((_brief_evidence(item.get(key)) for key in ("reason", "evidence", "description", "summary")
                 if _brief_evidence(item.get(key))), "")


def has_city_assessment(city):
    """Distinguish a valid V3 panel (including an honest empty assessment) from V2."""
    return isinstance(city, Mapping) and isinstance(city.get("hotspots"), (list, tuple))


def _baseline(city):
    blocks = []
    for block in _records(city.get("diagnostics")):
        rows = []
        for metric in _records(block.get("metrics")):
            metric_status = metric.get("status")
            value = (metric.get("value", metric.get("before"))
                     if _code(metric_status) not in _UNKNOWN_STATES else None)
            rows.append({
                "Показатель": _title(metric, "Показатель без названия"),
                "До": _fmt(value, allow_text=True),
                "Ед.": _text(metric.get("unit")),
                "Статус": _status(metric_status, UNKNOWN if value is None else "Статус не указан"),
                "Что известно": _reason(metric),
            })
        blocks.append((_title(block, "Диагностика"), _text(block.get("summary")), rows))
    return blocks


def _hotspot_row(item):
    category = _text(item.get("category") or item.get("kind"))
    category_label = _CATEGORY.get(_code(category))
    if not category_label and category:
        category_label = _status(category, "Другое")
        if category_label == "Статус не распознан":
            category_label = "Другое"
    observed = item.get("observed")
    observation = "Да" if observed is True else ("Нет подтверждения" if observed is False else UNKNOWN)
    default_status = (
        "Наблюдение" if observed is True else "Гипотеза по структуре" if observed is False else UNKNOWN
    )
    return {
        "Место или признак": _title(item, "Место не указано"),
        "Категория": category_label or "Не указана",
        "Наблюдалось": observation,
        "Статус": _status(item.get("status"), default_status),
        "Основание": _reason(item) or "Не указано",
    }


def _findings(city):
    strengths = []
    problems = []
    for item in _records(city.get("strengths")):
        strengths.append(_hotspot_row(item))
    for item in _records(city.get("hotspots")):
        slots = (_code(item.get(key)) for key in ("assessment", "polarity", "category", "status"))
        (strengths if set(slots) & _STRENGTH else problems).append(_hotspot_row(item))
    return strengths, problems


def _actions(scenario):
    values = scenario.get("actions")
    values = values if isinstance(values, Mapping) else {}
    groups = []
    for key, title in ACTION_ORDER:
        rows = []
        for item in _items(values.get(key)):
            if isinstance(item, str) and item.strip():
                rows.append({"Что": _text(item), "Статус": "По сценарию", "Условие и основание": ""})
            elif isinstance(item, Mapping):
                note = _reason(item)
                if _text(item.get("legal_status")):
                    legal = f"Правовая проверка: {_status(item['legal_status'])}"
                    note = f"{note} · {legal}" if note else legal
                rows.append({
                    "Что": _title(item, "Действие без названия"),
                    "Статус": _status(item.get("status"), "По сценарию"),
                    "Условие и основание": note,
                })
        # A missing class of actions isn't evidence that none is planned.
        groups.append((title, rows, key in values and isinstance(values[key], (list, tuple))))
    return groups


def _effect_rows(scenario):
    rows = []
    scenario_unknown = _code(scenario.get("status")) in _UNKNOWN_STATES
    for row in _records(scenario.get("metrics")):
        status = row.get("status")
        status_code = _code(status)
        before = row.get("before")
        after = row.get("after")
        if _code(row.get("before_status")) in _UNKNOWN_STATES:
            before = None
        if scenario_unknown or status_code in _UNKNOWN_STATES or _code(row.get("after_status")) in _UNKNOWN_STATES:
            after = None
        delta = (row.get("delta") if _number(before) and _number(after) and row.get("comparable") is not False
                 and status_code not in _UNKNOWN_STATES else None)
        rows.append({
            "Показатель": _title(row, "Показатель без названия"),
            "До": _fmt(before),
            "После по модели": _fmt(after),
            "Изменение": _fmt(delta, delta=True),
            "Ед.": _text(row.get("unit")),
            "Статус": _status(status, UNKNOWN if after is None else "Статус не указан"),
            "Основание": _reason(row),
        })
    return rows


def assessment_model(city, scenario=None):
    """Format the provided data without filling values, deriving deltas or inferring causes."""
    if not has_city_assessment(city):
        return None
    selected = scenario if isinstance(scenario, Mapping) else None
    strengths, problems = _findings(city)
    return {
        "baseline": _baseline(city),
        "strengths": strengths,
        "problems": problems,
        "scenario": _title(selected, "Сценарий") if selected is not None else None,
        "scenario_status": _status(selected.get("status")) if selected is not None else None,
        "scenario_reason": _reason(selected) if selected is not None else "",
        "actions": _actions(selected) if selected is not None else [],
        "effects": _effect_rows(selected) if selected is not None else [],
    }


def render_city_assessment(st, city, scenario=None):
    """Render V3 and return True; return False without output for the caller's V2 fallback."""
    panel = assessment_model(city, scenario)
    if panel is None:
        return False

    st.subheader("До")
    if panel["baseline"]:
        for title, summary, rows in panel["baseline"]:
            st.text(title)
            if summary:
                st.text(summary)
            if rows:
                st.dataframe(rows, hide_index=True, width="stretch")
            else:
                st.caption("Показатели не рассчитаны или не сохранены.")
    else:
        st.info("Исходные показатели не получены. Это не означает, что объектов или услуг нет.")

    st.subheader("Что работает и где проблемы")
    st.caption("Узкие места относятся к структуре проверенной сети. Текущие пробки и загрузка здесь не измеряются.")
    for label, rows, empty in (
        ("Что работает", panel["strengths"], "Подтверждённые преимущества не выделены."),
        ("Где проблемы", panel["problems"], "Подтверждённые проблемы и гипотезы не сохранены."),
    ):
        st.markdown(f"**{label}**")
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        else:
            st.caption(empty)

    st.subheader("Сценарий")
    if panel["scenario"] is None:
        st.info("Сценарий не выбран или не сформирован. Исходная диагностика остаётся доступной.")
    else:
        st.text(panel["scenario"])
        st.text(f"Статус: {panel['scenario_status']}")
        if panel["scenario_reason"]:
            st.text(panel["scenario_reason"])
        evidence = scenario.get("evidence") if isinstance(scenario, Mapping) else None
        related = evidence.get("also_for_modeled_pairs") if isinstance(evidence, Mapping) else None
        if isinstance(related, list):
            labels = []
            for item in related[:5]:
                if isinstance(item, Mapping):
                    origin, destination = item.get("origin_name"), item.get("destination_name")
                    if isinstance(origin, str) and isinstance(destination, str) and origin and destination:
                        labels.append(f"{origin[:80]} → {destination[:80]}")
            if labels:
                st.caption("Те же изменённые участки: " + "; ".join(labels)
                           + ". Эффекты по связанным маршрутам не суммируются.")
        for label, rows, supplied in panel["actions"]:
            st.markdown(f"**{label}**")
            if rows:
                st.dataframe(rows, hide_index=True, width="stretch")
            else:
                st.caption("Действий в этой группе нет." if supplied else "Сведения не указаны.")

    st.subheader("Эффект")
    if panel["effects"]:
        st.dataframe(panel["effects"], hide_index=True, width="stretch")
        st.caption("Сравнение по модели, не наблюдаемый эффект. «Нет данных» не означает нулевое изменение.")
    else:
        st.info("Эффект не рассчитан или данных недостаточно.")
    return True

