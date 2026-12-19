from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
import json
import sys

import live_pbf_city as live


class FreshBoundaryTest(TestCase):
    def test_header_timestamp_never_inferred_from_file_mtime(self):
        now = datetime(2026, 12, 19, 14, tzinfo=timezone.utc)
        checked = live.checked_freshness("2026-12-18T21:21:19Z", 7, now)
        self.assertEqual(checked["osm_timestamp"], "2026-12-18T21:21:19Z")
        for stamp in ("2026-11-18T12:00:00Z", "2026-12-19T15:00:00Z", "", None, "2026-12-18"):
            with self.subTest(stamp=stamp), self.assertRaises((ValueError, TypeError)):
                live.checked_freshness(stamp, 7, now)

    def test_archive_uses_exact_utc_reference_and_cannot_be_live(self):
        now=datetime(2026,12,19,14,tzinfo=timezone.utc)
        value="2024-02-29T00:00:00Z"
        ref=live.archive_reference(value,now)
        info=live.archived_freshness(value,ref)
        self.assertEqual(info["age_at_reference_seconds"],0)
        self.assertEqual(info["reference_as_of_utc"],value)
        self.assertFalse(info["live_freshness_checked"])
        with self.assertRaises(ValueError):
            live.checked_freshness(value,7,now)
        with self.assertRaises(ValueError):
            live.archived_freshness("2024-02-29T00:00:01Z",ref)
        for bad in ("2024-02-30T00:00:00Z","2024-02-29",
                    "2024-02-29T00:00:00+03:00","2026-12-19T14:00:01Z"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                live.archive_reference(bad,now)

    def test_archive_cli_refuses_mixed_live_age(self):
        with patch.object(live,"run") as run:
            self.assertEqual(live.main(["Test","--archive-as-of","2024-02-29T00:00:00Z",
                                       "--max-age-days","7"]),2)
            run.assert_not_called()

    def test_archive_must_pin_local_file_digest_before_access(self):
        with (TemporaryDirectory() as td,
              patch.object(live,"implementation_fingerprint",return_value=("c"*64,{})),
              patch.object(live,"get_default_pbf",side_effect=AssertionError("network unexpected")),
              patch.object(live,"pbf_header",side_effect=AssertionError("archive not verified"))):
            p=Path(td)/"test.pbf";p.write_bytes(b"fixture")
            base={"archive_as_of":"2024-02-29T00:00:00Z","archive_sha256":"a"*64}
            with self.assertRaisesRegex(ValueError,"SHA-256 архива"):
                live.run("Test",live.DEFAULT_REGION,Path(td),pbf=p,**base)
            with self.assertRaisesRegex(ValueError,"локальный"):
                live.run("Test",live.DEFAULT_REGION,Path(td),**base)

    def test_duplicate_features_refused_and_empty_poi_distinct_from_empty_network(self):
        with TemporaryDirectory() as td:
            path = Path(td)/"test.features"
            path.write_text("")
            poi, binding = live.read_features(path, "poi")
            self.assertEqual(poi["features"], [])
            self.assertEqual(binding["size"], 0)
            with self.assertRaises(ValueError):
                live.read_features(path, "network")
            feature = json.dumps({"id": "way/123", "type": "Feature"})
            path.write_text(feature + "\n" + feature)
            with self.assertRaises(ValueError):
                live.read_features(path, "network")

    def test_local_pbf_path_has_no_provider_or_geocoder(self):
        imported = SimpleNamespace(resolve_place=lambda p, c, region_name: SimpleNamespace(
            relation_id=11, region_relation_id=12, feature=lambda: {"type": "Feature"}))
        area = SimpleNamespace(area_id="a"*64, request_geometry={}, to_dict=lambda: {"name": "Выборг"})
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"test.pbf"
            p.write_bytes(b"fixture")
            contents = {"type": "FeatureCollection", "features": []}
            observed = {k: (contents, {"sha256": "a"*64, "size": 1}) for k in ("network", "poi")}
            with (patch.dict(sys.modules, {"pbf_place_resolver": imported}),
                  patch.object(live, "get_default_pbf", side_effect=AssertionError("network unexpected")),
                  patch.object(live, "study_area", return_value=area),
                  patch.object(live, "implementation_fingerprint", return_value=("c"*64, {"fixture":"d"*64})),
                  patch.object(live, "pbf_header", return_value=datetime.now(timezone.utc).isoformat()),
                  patch.object(live, "prepare_layers", return_value=("b"*64, observed, {"poi":0})),
                  patch.object(live.spatial, "analyze_spatial", return_value={"methodology": {}}) as engine):
                report = live.run("Выборг", live.DEFAULT_REGION, Path(tmp), pbf=p)
                self.assertEqual(report["input_kind"], "direct_osm_pbf")
                args = engine.call_args.kwargs
                self.assertEqual(args["raw"]["origin"], "local_pbf")
                self.assertIsNone(args["raw"]["source_url"])
                self.assertEqual(args["layers"]["boundary"]["kind"], "osm_relation_local")
                self.assertFalse(report["methodology"]["online_geocoder"])
                self.assertEqual(report["methodology"]["code_sha256"], "c"*64)

    def test_hash_bound_immutable_cache_and_corruption(self):
        from datetime import timedelta
        from hashlib import sha256
        with TemporaryDirectory() as td:
            root = Path(td)
            pbf = root / "v.osm.pbf"
            pbf.write_bytes(b"fixture bytes")
            extractor_path = root / "fixture_extractor.py"
            extractor_path.write_bytes(b"# implementation identity")
            source_sha = sha256(pbf.read_bytes()).hexdigest()
            stamp = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
            features = {r: json.dumps({"id": p, "type": "Feature"})+"\n"
                        for r,p in (("poi","node/7"),("network","way/8"))}

            def extractor(_pbf, _area, target, **kwargs):
                self.assertEqual(kwargs, {"include_relations":True,"way_bbox_prefilter":True})
                out = {r: target / (r+".features") for r in features}
                for r,path in out.items():
                    path.write_text(features[r])
                return out, {"network":1,"poi":1}, stamp

            name = "src.etl.osm_extract_parsing"
            om = SimpleNamespace(extract_layers=extractor, __file__=str(extractor_path))
            src_packages = {name: om} | {k: SimpleNamespace(__path__=[]) for k in ("src","src.etl")
                                         if k not in sys.modules}
            with patch.dict(sys.modules, src_packages):
                key, outputs, counts = live.prepare_layers(
                    pbf, SimpleNamespace(area_id="a"*64), root, source_sha, stamp,
                    {"boundary_relation":7,"region_relation":8})
                self.assertEqual(counts["poi"],1)
                self.assertEqual(outputs["network"][0]["features"][0]["id"],"way/8")
                with patch.object(om,"extract_layers",side_effect=AssertionError("cache regenerated")):
                    second = live.prepare_layers(pbf, SimpleNamespace(area_id="a"*64), root, source_sha, stamp,
                                                 {"boundary_relation":7,"region_relation":8})
                self.assertEqual(second[0],key)
                (root/"layers"/key/"network.features").write_text(features["poi"])
                with self.assertRaisesRegex(ValueError,"хеша"):
                    live.prepare_layers(pbf, SimpleNamespace(area_id="a"*64), root, source_sha, stamp,
                                        {"boundary_relation":7,"region_relation":8})

    def test_code_fingerprint_changes_with_actual_source_and_leaks_no_paths(self):
        with TemporaryDirectory() as td:
            path = Path(td)/"testfile.py"
            path.write_bytes(b"first bytes")
            with patch.object(live, "import_module", return_value=SimpleNamespace(__file__=str(path))):
                first, modules = live.implementation_fingerprint()
                path.write_bytes(b"changed bytes")
                second, _ = live.implementation_fingerprint()
            self.assertNotEqual(first, second)
            self.assertTrue(all("/" not in label for label in modules))
            self.assertTrue(all(len(item)==64 for item in modules.values()))
