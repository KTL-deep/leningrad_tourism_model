"""Synthetic source records exercise the validation logic; they are not field evidence."""
import copy
import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from development import blind_field as bf


def synthetic_source():
    prs, specs = [], {}
    for city, (prefix, slug, node_ids, _) in bf.SPEC.items():
        pts = [dict(id=f"node/{n}", node=n, xy=[31 + i / 10, 60], name=f"synthetic-{i}",
                    role=role, conditional=False) for i, (n, role) in
               enumerate(zip(node_ids, ("arrival", "attraction", "food"), strict=True))]
        legs = [dict(nodes=[p["node"], pts[(i+1) % 3]["node"]],
                     line=[p["xy"], pts[(i+1) % 3]["xy"]], walk_seconds=150 + i)
                for i, p in enumerate(pts)]
        sig = bf.digest({"points": pts, "legs": [{k: leg[k] for k in ("line", "walk_seconds")} for leg in legs]})
        specs[city] = (prefix, slug, node_ids, sig)
        prs.append({"passport": {"city": city, "preset_anchors": pts[:2]},
                    "comparison": {"S0": {"normal": {"legs": legs, "meal": pts[2], "uses_hypothetical_service": False}}},
                    "packages": {"S2": {"site": {"id": "test/private", "name": "synthetic site"}}}})
    return prs, specs


class BlindFieldTests(unittest.TestCase):
    def setUp(self):
        self.trips, spec = synthetic_source()
        self.addCleanup(patch.stopall)
        patch.object(bf, "SPEC", spec).start()
        self.plan = bf.build_blind_field(self.trips, bf.MAP)

    def form(self, i, **values):
        ref = self.plan["sheet"][i]
        return {k: values.get(k, ref[k] if k in bf.BIND else "") for k in bf.FORM}

    def obs(self, i, finding, **values):
        return self.form(i, finding=finding, independent="yes", evidence_ref="test/synthetic",
                         observed_at="2000-01-02T15:00:00+03:00", actual_location="synthetic",
                         conditions="synthetic", **values)

    def test_blind_six_and_six_without_outcomes(self):
        rows = self.plan["sheet"]
        self.assertEqual(len({r["task_id"] for r in rows}), 12)
        self.assertEqual([r["direction"] for r in rows], ["AB","BC","CA","A","B","C"] * 2)
        self.assertEqual([r["kind"] for r in rows].count("leg"), 6)
        for row, feature in zip(rows, self.plan["geometry"]["features"], strict=True):
            self.assertEqual(row["geometry_sha256"], bf.digest(feature["geometry"]["coordinates"]))
            self.assertEqual(row["task_id"], feature["id"])
        public = bf.encode([rows, self.plan["geometry"]])
        for leak in (b"walk_seconds", b"duration", b"synthetic site", b"conclusion", b"status"):
            self.assertNotIn(leak, public)
        self.assertEqual(len(self.plan["separate_candidates"]), 2)

    def test_wrong_map_geometry_time_and_direction(self):
        with self.assertRaises(ValueError):
            bf.build_blind_field(self.trips, "0" * 64)
        for key in ("line", "walk_seconds", "nodes"):
            with self.subTest(key=key):
                trips = copy.deepcopy(self.trips)
                leg = trips[0]["comparison"]["S0"]["normal"]["legs"][0]
                leg[key] = 151 if key == "walk_seconds" else leg[key][::-1]
                with self.assertRaises(ValueError):
                    bf.build_blind_field(trips, bf.MAP)

    def test_missing_duplicate_city_and_wrong_meal(self):
        for trips in ([self.trips[0]], self.trips + self.trips[:1]):
            with self.assertRaises(ValueError):
                bf.build_blind_field(trips, bf.MAP)
        r = self.trips[0]["comparison"]["S0"]["normal"]
        r["meal"]["id"] = "test/S2"
        with self.assertRaises(ValueError):
            bf.build_blind_field(self.trips, bf.MAP)

    def test_blank_or_unfilled_forms_are_not_unknown_observations(self):
        for inp in ([], [self.form(i) for i in range(12)]):
            r = bf.review_field(self.plan, inp)
            self.assertEqual((r["observed"], r["unobserved"], r["comparable_legs"]), (0, 12, 0))
            self.assertIsNone(r["median_absolute_error_seconds"])
            self.assertIsNone(r["median_residual_seconds"])

    def test_duplicate_task_wrong_hash_or_unknown_block(self):
        for bad in ([self.form(0)]*2, [self.form(0, task_id="other")],
                    [self.form(0, reference_map_sha256="wrong")], [self.form(0, geometry_sha256="wrong")]):
            with self.assertRaises(ValueError):
                bf.review_field(self.plan, bad)

    def test_noncomparable_evidence_does_not_invent_duration(self):
        cases = ["участок непроходим", "вход иной", "отклонение", "не установлено"]
        rows = [self.obs(i, f) for i, f in zip((0,1,2,6), cases, strict=True)]
        r = bf.review_field(self.plan, rows)
        self.assertEqual(r["observed"], 4)
        self.assertEqual(r["comparable_legs"], 0)
        self.assertIsNone(r["median_residual_seconds"])
        for row in rows:
            with self.assertRaises(ValueError):
                bf.review_field(self.plan, [row | {"walk_seconds": "0"}])

    def test_matching_direction_measurements_compare_walk_not_wait(self):
        rows = [self.obs(0, "walked_as_planned", walk_seconds="160", wait_seconds="5"),
                self.obs(1, "walked_as_planned", walk_seconds="146", wait_seconds="10")]
        r = bf.review_field(self.plan, rows)
        self.assertEqual(r["comparable_legs"], 2)
        self.assertEqual(r["median_residual_seconds"], 2.5)
        self.assertEqual(r["median_absolute_error_seconds"], 7.5)
        for change in ({"wait_seconds": ""}, {"walk_seconds": "nan"}, {"walk_seconds": "0"},
                       {"independent": ""}, {"observed_at": "2000-01-02"}, {"evidence_ref": ""}):
            with self.assertRaises(ValueError):
                bf.review_field(self.plan, [rows[0] | change])

    def test_approach_is_not_operation_or_duration(self):
        row = self.obs(3, "identified", approach="yes", service="unknown")
        r = bf.review_field(self.plan, [row])
        self.assertEqual(r["observations"][0]["service"], "unknown")
        self.assertEqual(r["comparable_legs"], 0)
        for change in ({"walk_seconds": "30"}, {"finding": "unknown"}, {"approach": ""}):
            with self.assertRaises(ValueError):
                bf.review_field(self.plan, [row | change])

    def test_export_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "kit"
            bf.write_plan(self.plan, root)
            forms = root / "observer" / "observations.csv"
            with forms.open(encoding="utf-8-sig", newline="") as f:
                self.assertEqual(bf.review_field(self.plan, csv.DictReader(f))["observed"], 0)
            self.assertTrue((root / "analyst-only" / "matching.csv").exists())
            self.assertFalse((root / "observer" / "matching.csv").exists())
            with self.assertRaises(FileExistsError):
                bf.write_plan(self.plan, root)

    def test_wrong_archive_rejected_before_use(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "synthetic.zip"
            path.write_bytes(b"not the frozen sample")
            with self.assertRaisesRegex(ValueError, "archive SHA"):
                bf.load_reference(path)
