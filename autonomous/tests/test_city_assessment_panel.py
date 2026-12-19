"""Standard-library panel tests; no Streamlit install or provider requests."""

from copy import deepcopy
import unittest

from src.presentation.city_assessment_panel import (
    assessment_model,
    has_city_assessment,
    render_city_assessment,
)


def sample():
    city = {
        "diagnostics": [
            {"id": "access", "title": "Доступность", "metrics": [
                {"id": "frequency", "label": "Частота рейсов", "value": None,
                 "unit": "рейсов/сутки", "status": "no_data", "reason": "Расписание не получено"},
                {"id": "isolated", "label": "Изолированные ориентиры", "value": 0,
                 "unit": "шт.", "status": "network_calculated"},
            ]},
        ],
        "hotspots": [
            {"label": "Станция связана с площадью", "category": "connectivity",
             "assessment": "good", "observed": True, "status": "confirmed_strength",
             "evidence": {"summary": "Есть последовательность связных рёбер."}},
            {"label": "Единственное связующее ребро", "category": "structural_bottleneck",
             "observed": False, "status": "structural_hypothesis", "reason": "Альтернатива не найдена в срезе."},
            {"label": "Реальный режим", "category": "data_gap", "observed": None,
             "status": "unknown", "evidence": "Полевых наблюдений нет."},
        ],
    }
    scenario = {
        "title": "Пешеходная навигация",
        "status": "proposal",
        "summary": "Сценарий не меняет физическую сеть.",
        "actions": {
            "add": [{"title": "Указатель", "status": "proposed", "legal_status": "requires_review"}],
            "retain": ["Основной проход"],
            "exclude": [],
        },
        "metrics": [
            {"label": "Длина модели", "before": 120, "after": 150, "delta": 30,
             "unit": "м", "status": "network_calculated"},
            {"label": "Время с учётом очередей", "before": 120, "after": 0, "delta": -120,
             "unit": "с", "status": "not_evaluated", "reason": "Нет полевых измерений"},
            {"label": "Изменение охвата", "before": 0, "after": 0, "delta": 0,
             "unit": "шт.", "status": "calculated"},
            {"label": "Разный охват", "before": 1, "after": 2, "delta": 1, "comparable": False},
            {"label": "Не дополнять расчёт", "before": 8, "after": 2, "delta": None},
        ],
    }
    city["scenarios"] = [scenario]
    return city, scenario


class StubUI:
    def __init__(self):
        self.events = []

    def __getattr__(self, kind):
        def show(value, **kwargs):
            self.events.append((kind, value))
        return show


class AssessmentPanelTests(unittest.TestCase):
    def test_v2_contract_remains_on_existing_entry(self):
        v2 = {"diagnostics": [], "scenarios": [{"id": "S1", "metrics": [{"baseline": 2, "value": 2}]}]}
        st = StubUI()
        self.assertFalse(has_city_assessment(v2))
        self.assertIsNone(assessment_model(v2))
        self.assertFalse(render_city_assessment(st, v2))
        self.assertEqual(st.events, [])

    def test_observed_mode_does_not_infer_realtime_or_promote_hypotheses(self):
        city, scenario = sample()
        original = deepcopy(city)
        model = assessment_model(city, scenario)
        self.assertEqual(city, original)
        self.assertEqual([x["Место или признак"] for x in model["strengths"]], ["Станция связана с площадью"])
        self.assertEqual(len(model["problems"]), 2)
        structural = model["problems"][0]
        self.assertEqual(structural["Статус"], "Гипотеза по структуре")
        self.assertEqual(structural["Наблюдалось"], "Нет подтверждения")
        self.assertEqual(model["problems"][1]["Наблюдалось"], "Нет данных")

    def test_only_known_comparable_supplied_metrics_have_deltas(self):
        city, scenario = sample()
        model = assessment_model(city, scenario)
        self.assertEqual([row["До"] for row in model["baseline"][0][2]], ["Нет данных", "0"])
        self.assertEqual([row["Изменение"] for row in model["effects"]], [
            "+30", "Нет данных", "0", "Нет данных", "Нет данных"
        ])
        self.assertEqual(model["effects"][1]["До"], "120")
        self.assertEqual(model["effects"][1]["После по модели"], "Нет данных")
        self.assertEqual(model["effects"][0]["Статус"], "Расчёт по сети")
        self.assertEqual(model["effects"][1]["Статус"], "Не оценено")

    def test_non_numeric_and_nonfinite_data_do_not_turn_to_zeros(self):
        model = assessment_model({"hotspots": []}, {"metrics": [
            {"before": True, "after": 1, "delta": 0},
            {"before": 1, "after": float("nan"), "delta": 0},
            {"before": 1, "after": float("inf"), "delta": 0},
            {"before": 1, "after": -0.0, "delta": -1},
            {"before": 2, "after": 0, "delta": -2, "after_status": "unknown"},
            {"before": 3, "after": 4, "delta": 1, "status": "Не рассчитано"},
        ]})
        self.assertEqual([row["Изменение"] for row in model["effects"]],
                         ["Нет данных", "Нет данных", "Нет данных", "-1", "Нет данных", "Нет данных"])
        self.assertEqual(model["effects"][3]["После по модели"], "0")

    def test_incomplete_or_unformed_scenario_preserves_baseline(self):
        city, _ = sample()
        st = StubUI()
        self.assertTrue(render_city_assessment(st, city))
        self.assertEqual([x for k, x in st.events if k == "subheader"],
                         ["До", "Что работает и где проблемы", "Сценарий", "Эффект"])
        self.assertTrue(any("Текущие пробки" in x for k, x in st.events if k == "caption"))
        self.assertTrue(any("не рассчитан" in x for k, x in st.events if k == "info"))
        model = assessment_model(city, {"status": "not_formed", "metrics": [
            {"before": 2, "after": 0, "delta": -2, "status": "calculated"},
        ]})
        self.assertEqual(model["effects"][0]["До"], "2")
        self.assertEqual(model["effects"][0]["После по модели"], "Нет данных")
        self.assertEqual(model["effects"][0]["Изменение"], "Нет данных")

    def test_empty_action_group_is_not_the_same_as_a_missing_one(self):
        city, scenario = sample()
        st = StubUI()
        self.assertTrue(render_city_assessment(st, city, scenario))
        action_headings = [value for kind, value in st.events if kind == "markdown"][-3:]
        self.assertEqual(action_headings, ["**Добавляет**", "**Оставляет**", "**Исключает**"])
        self.assertIn(("caption", "Действий в этой группе нет."), st.events)
        del scenario["actions"]["exclude"]
        st = StubUI()
        self.assertTrue(render_city_assessment(st, city, scenario))
        self.assertIn(("caption", "Сведения не указаны."), st.events)
        self.assertNotIn(("caption", "Действий в этой группе нет."), st.events)


if __name__ == "__main__":
    unittest.main()

