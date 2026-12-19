from pathlib import Path
import tempfile
import unittest

from pbf_place_resolver import PlaceResolutionError, resolve_place


class PBFPlaceTests(unittest.TestCase):
    def fixture(self, *, variant):
        import osmium as o
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fixture.osm.pbf"
        w = o.SimpleWriter(str(path))
        squares = {
            1: [(0, 0), (12, 0), (12, 12), (0, 12)],
            5: [(1, 1), (6, 1), (6, 6), (1, 6)],
            9: [(2, 2), (3, 2), (3, 3), (2, 3)],
            13: [(14, 14), (15, 14), (15, 15), (14, 15)],
            17: [(10, 10), (13, 10), (13, 13), (10, 13)],
        }
        try:
            for start, square in squares.items():
                for offset, xy in enumerate(square):
                    if variant == "incomplete" and start + offset == 8:
                        continue
                    w.add_node(o.osm.mutable.Node(id=start + offset, location=xy))
            w.add_node(o.osm.mutable.Node(id=21, location=(4, 4), tags={"name": "Выборг", "place": "city" if variant == "place_conflict" else "town"}))
            for id_, nodes in ((1, [1, 2, 3, 4, 1]), (2, [5, 6, 7]), (3, [5, 8, 7]),
                               (4, [9, 10, 11, 12, 9]), (5, [13, 14, 15, 16, 13]),
                               (6, [17, 18, 19, 20, 17])):
                w.add_way(o.osm.mutable.Way(id=id_, nodes=nodes))
            base = {"type": "boundary", "boundary": "administrative"}
            w.add_relation(o.osm.mutable.Relation(id=1, tags=base | {"name": "Ленинградская область"},
                                                members=[("w", 1, "outer")]))
            members = [("w", 2, "outer"), ("w", 3, "outer"), ("w", 4, "inner"), ("n", 21, "admin_centre")]
            if variant == "open":
                members.pop(1)
            kind = {"type": "multipolygon", "place": "town"} if variant in {"settlement", "place_conflict"} else base
            if variant.startswith("place_boundary"):
                kind = {"type": "boundary", "place": "town", "boundary": "place"}
                if variant == "place_boundary_no_label":
                    members.pop()
                else:
                    members[-1] = ("n", 21, "label")
            w.add_relation(o.osm.mutable.Relation(id=2, tags=kind | {"name:ru": "Выборг"},
                                                members=members))
            w.add_relation(o.osm.mutable.Relation(id=3, tags=base | {"name": "Выборг", "place": "town"},
                                                members=[("w", 5, "outer")]))
            if variant in {"ambiguous", "straddles", "unknown", "place_boundary_ambiguous"}:
                other_tags = {"name": "Выборг"}
                if variant != "unknown":
                    other_tags["place"] = "town"
                others = [("w", 6 if variant == "straddles" else 4, "outer")]
                w.add_relation(o.osm.mutable.Relation(id=4, tags=base | other_tags, members=others))
        finally:
            w.close()
        return path

    def test_select_contained_polygon_with_hole_and_reversed_way(self):
        p = resolve_place(self.fixture(variant="valid"), " ВЫБОРГ ")
        self.assertEqual((p.relation_id, p.region_relation_id, p.place_node_id, p.place), (2, 1, 21, "town"))
        self.assertAlmostEqual(p.geometry.area, 24)
        self.assertEqual(p.feature()["id"], "relation/2")
        self.assertEqual(p.feature()["geometry"]["type"], "Polygon")

    def test_mapped_settlement_outline_is_not_presented_as_legal_boundary(self):
        p = resolve_place(self.fixture(variant="settlement"), "Выборг")
        self.assertIsNone(p.boundary)
        self.assertEqual(p.feature()["properties"]["geometry_kind"], "osm_settlement_outline")

    def test_reject_ambiguous_or_unverified_geometry(self):
        for variant in ("ambiguous", "straddles", "unknown", "open", "incomplete"):
            with self.subTest(case=variant):
                with self.assertRaises(PlaceResolutionError) as exc:
                    resolve_place(self.fixture(variant=variant), "Выборг")
                self.assertTrue(exc.exception.candidates)

    def test_no_fuzzy_match_and_wrong_region(self):
        path = self.fixture(variant="valid")
        with self.assertRaisesRegex(PlaceResolutionError, "exact-name administrative city"):
            resolve_place(path, "Выбор")
        with self.assertRaisesRegex(PlaceResolutionError, "exact-name administrative region"):
            resolve_place(path, "Выборг", region_name="Другой регион")

    def test_classification_conflict_keeps_verified_geometry_and_provenance(self):
        p = resolve_place(self.fixture(variant="place_conflict"), "Выборг")
        tags = p.feature()["properties"]
        self.assertEqual(p.relation_id, 2)
        self.assertEqual(tags["classification_status"], "conflicting_city_town_tags")
        self.assertEqual(tags["relation_place_classification"], "town")
        self.assertEqual(tags["place_node_classification"], "city")
        self.assertEqual(tags["place_node_id"], 21)
        self.assertIsNone(tags["boundary"])

    def test_accepts_content_addressed_pbf_name(self):
        p = self.fixture(variant="valid")
        dest = p.with_name(p.name + "." + "a" * 64)
        p.rename(dest)
        self.assertEqual(resolve_place(dest, "Выборг").relation_id, 2)

    def test_place_boundary_encoding_is_not_legal_boundary(self):
        p = resolve_place(self.fixture(variant="place_boundary"), "Выборг")
        tags = p.feature()["properties"]
        self.assertEqual(p.relation_id, 2)
        self.assertEqual(tags["geometry_kind"], "osm_settlement_outline")
        self.assertEqual(tags["boundary"], "place")
        self.assertEqual(tags["place_node_id"], 21)

    def test_place_boundary_requires_unique_matching_contained_label(self):
        with self.assertRaises(PlaceResolutionError) as missing:
            resolve_place(self.fixture(variant="place_boundary_no_label"), "Выборг")
        self.assertTrue(any(x["status"] == "place_boundary_requires_exact_contained_linked_node"
                            for x in missing.exception.candidates))
        with self.assertRaises(PlaceResolutionError) as ambiguous:
            resolve_place(self.fixture(variant="place_boundary_ambiguous"), "Выборг")
        self.assertEqual(sum(r["status"] == "eligible" for r in ambiguous.exception.candidates), 2)

    def test_partial_download_refused(self):
        path = self.fixture(variant="valid").with_suffix(".pbf.partial")
        path.touch()
        with self.assertRaisesRegex(PlaceResolutionError, "complete local"):
            resolve_place(path, "Выборг")


if __name__ == "__main__":
    unittest.main()
