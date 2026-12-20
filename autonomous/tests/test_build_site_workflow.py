from contextlib import redirect_stdout, redirect_stderr
import io
import unittest
from unittest.mock import patch

from regional_workflow import CITIES, main


class SiteProfileTest(unittest.TestCase):
    def run_profile(self, args):
        outcome = {"run_id": "test", "status": "succeeded", "mode": "fixture",
                   "cities": [], "review_entry_point": "site/index.html"}
        with patch("regional_workflow.orchestrate", return_value=outcome) as work:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = main(["--out", "never-created", *args])
        return code, work.call_args.args[0] if work.called else None

    def test_all_cities_run_real_portfolios_and_regional_by_default(self):
        code, options = self.run_profile(["--build-site"])
        self.assertEqual(code, 0)
        self.assertEqual(tuple(options.city or CITIES), CITIES)
        self.assertEqual(options.portfolio_runner.name, "city_portfolios.py")
        self.assertEqual(options.regional_runner.name, "regional_road_network.py")

    def test_subsections_omit_only_intercity_stage(self):
        code, options = self.run_profile(["--build-site", "--city", "Тихвин", "--city", "Выборг"])
        self.assertEqual(code, 0)
        self.assertEqual(options.city, ["Тихвин", "Выборг"])
        self.assertIsNone(options.regional_runner)
        self.assertEqual(options.portfolio_runner.name, "city_portfolios.py")

    def test_unknown_city_and_sidecars_without_site_fail_before_work(self):
        for args in (["--build-site", "--city", "Гатчина"], ["--timetable", "input.json", "a" * 64]):
            with self.subTest(args=args):
                self.assertEqual(self.run_profile(args), (2, None))
