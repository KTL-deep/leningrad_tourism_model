import copy
import json
import unittest

from compare_site import compare, read_page
from export_regional import make_html
from site_summary import build, food_map, walking_map
import test_export_regional


class SummaryTest(unittest.TestCase):
    def setUp(self):
        test_export_regional.ExportTest.setUp(self)

    save = test_export_regional.ExportTest.save

    def test_slim_site_measures_and_unknown(self):
        manifest = json.loads(self.config.read_text(encoding="utf-8"))
        entry = manifest["cities"][0]
        path = self.config.parent / entry["report"]
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["city_development"]["scenarios"][1] = {
            "id": "S1", "kind": "lower_tagged_stairs", "title": "</script> alternative",
            "reason": "A modeled route, not a new road",
            "metrics": [{"id": "tagged_stairs_m", "label": "Stairs", "unit": "m",
                         "before": 10, "after": 8, "delta": -2}]}
        entry["sha256"] = self.save(path, raw)
        self.save(self.config, manifest)
        out = self.root / "slim"
        build(self.config, out)
        data = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        html = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("Было", html)
        self.assertIn("Стало", html)
        self.assertIn('id="scenario-map"', html)
        self.assertNotIn("/* SITE_MAP */", html)
        self.assertNotIn("</script> alternative", html)
        self.assertIn(r"\u003c/script\u003e alternative", html)
        self.assertEqual(data["cities"][0]["options"][0]["rows"][0]["delta"], -2)
        self.assertEqual(data["cities"][1]["cohort"]["unknown"], 1)
        self.assertEqual(data["cities"][1]["options"], [])
        with self.assertRaisesRegex(ValueError, "fresh Site"):
            build(self.config, out)

    def test_comparison_detects_snapshot_and_results_separately(self):
        original = self.root / "original.html"
        original.write_text(make_html(self.bundle), encoding="utf-8")
        saved = read_page(original)
        self.assertFalse(compare(saved, self.bundle)["cities_changed"])
        new = copy.deepcopy(saved)
        new["pbf_sha256"] = "0"*64
        new["cities"][0]["cohort"]["unknown"] += 1
        result = compare(saved, new)
        self.assertFalse(result["same_source"]["pbf_sha256"])
        name = saved["cities"][0]["id"]
        self.assertEqual(result["cities_changed"][name]["cohort"]["new"]["unknown"], 2)

    def test_map_uses_only_recorded_routes_and_package_points(self):
        def feature(role, coords):
            return {"properties": {"role": role},
                    "geometry": {"type": "LineString", "coordinates": coords}}
        before = [[28, 60], [28.2, 60.2]]
        after = [[28, 60], [28.1, 60.18], [28.2, 60.2]]
        s = {"map": {"features": [feature("alternative", after), feature("corridor", before)]}}
        m = walking_map(s)
        self.assertEqual(m["before"], before)
        self.assertEqual(m["after"], after)
        self.assertIsNone(walking_map({"map": {"features": [feature("corridor", before)]}}))
        portfolio = {
            "candidate_sites": [{"id": "same", "mapped_point": [28, 60]},
                                {"id": "other", "mapped_point": [29, 61]}],
            "gains": [{"id": "same", "coords": [28.5, 60.5]},
                      {"id": "outside", "coords": [29, 61]}],
        }
        m = food_map({"site_ids": ["same"], "newly_reached_known_food_gaps": ["same"]}, portfolio)
        self.assertEqual([x["xy"] for x in m["added"]], [[28, 60]])
        self.assertEqual([x["xy"] for x in m["changed"]], [[28.5, 60.5]])
