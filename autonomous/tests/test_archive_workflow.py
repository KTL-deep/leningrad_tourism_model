import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import compare_city_runs as audit
from test_compare_city_runs import fixture


class ArchiveComparatorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pbf = self.root / "source.pbf"
        self.pbf.write_bytes(b"synthetic PBF fixture for checksum only")
        self.sha = hashlib.sha256(self.pbf.read_bytes()).hexdigest()

    def archive(self, city="Выборг", index=1):
        d = fixture(city, index)
        d["input_kind"] = "archived_osm_pbf"
        d["cache_identity"] = str(index) * 64
        d["source_run_id"] = d["cache_identity"][:32]
        d["sources"]["pbf"].update(sha256=self.sha, size=self.pbf.stat().st_size, origin="local_pbf")
        d["sources"]["boundary"]["pbf_sha256"] = self.sha
        d["freshness"] = dict(osm_timestamp=d["as_of"], reference_as_of_utc=d["as_of"],
                              age_at_reference_seconds=0, status="archive_replay",
                              live_freshness_checked=False)
        d["methodology"].update(live_sources=[], archive_sources=["local"])
        d["archive_replay"] = dict(reference_as_of_utc=d["as_of"], expected_pbf_sha256=self.sha,
                                   network_io=False, cache_identity=d["cache_identity"],
                                   implementation_sha256=d["methodology"]["code_sha256"])
        return d

    def write(self, doc, name):
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_archive_passes_and_labels_itself(self):
        a = self.write(self.archive(), "archive.json")
        result = audit.assemble([a], pbf=self.pbf)
        self.assertEqual(result["shared_protocol"]["source_mode"], "archived_osm_pbf")
        self.assertIn("Текущая свежесть не проверялась", audit.markdown(result))

    def test_byte_check_required(self):
        a = self.write(self.archive(), "archive.json")
        with self.assertRaisesRegex(audit.AuditError, "original local PBF"):
            audit.assemble([a])
        self.pbf.write_bytes(b"x" * self.pbf.stat().st_size)
        with self.assertRaisesRegex(audit.AuditError, "bytes do not match"):
            audit.assemble([a], pbf=self.pbf)

    def test_reject_early_reference_and_mixed(self):
        good = self.archive()
        bad = copy.deepcopy(good)
        bad["archive_replay"]["reference_as_of_utc"] = "2024-01-01T00:00:00Z"
        with self.assertRaisesRegex(audit.AuditError, "Archive reference invalid"):
            audit.assemble([self.write(bad, "bad.json")], pbf=self.pbf)
        fresh = fixture("Приозерск", 2)
        with self.assertRaisesRegex(audit.AuditError, "source_mode"):
            audit.assemble([self.write(good, "archive.json"), self.write(fresh, "live.json")], pbf=self.pbf)


class WorkflowModeTest(unittest.TestCase):
    def test_explicit_mode_labels(self):
        from types import SimpleNamespace
        from regional_workflow import workflow_mode

        archival = {"input_kind": "archived_osm_pbf"}
        direct = {"input_kind": "direct_osm_pbf"}
        for label, opts, shared in (
            ("archive_city_calculation", SimpleNamespace(reuse_city_reports=None, archive_as_of="2026-12-19T00:00:00Z"), archival),
            ("archive_city_calculation", SimpleNamespace(reuse_city_reports=None, archive_as_of="2026-12-19T00:00:00Z"), None),
            ("fresh_city_calculation", SimpleNamespace(reuse_city_reports=None, archive_as_of=None), direct),
            ("verified_report_replay", SimpleNamespace(reuse_city_reports="/fixture", archive_as_of=None), archival),
            ("verified_report_replay", SimpleNamespace(reuse_city_reports="/fixture", archive_as_of=None), direct),
        ):
            with self.subTest(label=label, archive=shared):
                self.assertEqual(workflow_mode(opts, shared), label)
