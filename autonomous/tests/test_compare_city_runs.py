import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import compare_city_runs as audit


def fixture(city="Выборг", index=1):
    snap = "1" * 64
    net = "2" * 64
    time = "2026-12-18T21:21:19Z"
    manifest = {"model": "3" * 64}
    mins = {"minutes":15,"snap_m":50.0,"speed_m_s":1.25}
    markers = [
        {"role":"arrival","id":"a","node_id":1},
        {"role":"food","id":"b","node_id":2},
        {"role":"attraction","id":"c","node_id":3,"assessment":"good",
         "arrival_status":"within","food_status":"within","assessment_from_arrival":"within",
         "assessment_to_food":"within","arrival_minutes":9.0,"food_minutes":12.0},
        {"role":"attraction","id":"d","node_id":None,"assessment":"unknown",
         "arrival_status":"unknown","food_status":"unknown","assessment_from_arrival":"unknown",
         "assessment_to_food":"unknown","arrival_minutes":None,"food_minutes":None}
    ]
    baseline_m = [{"id":"arrival_covered","value":1},{"id":"food_covered","value":1}]
    return {"schema_version":3,"stage":"spatial_city_assessment","input_kind":"direct_osm_pbf",
            "status":"partial","city":city,"area_id":f"{index:064x}","as_of":time,
            "freshness":{"status":"fresh","osm_timestamp":time,"max_age_days":14},
            "sources":{"pbf":{"sha256":snap,"osm_timestamp":time}, "network":{"sha256":net},
                       "boundary":{"sha256":"3"*64,"pbf_sha256":snap,"osm_id":index,"region_id":18},
                       "poi":{"sha256":"4"*64}},
            "boundary":{"properties":{"name":city,"relation_id":index,"region_relation_id":18}},
            "methodology":{"ai_runtime":False,"manual_review_runtime":False,"online_geocoder":False,
                           "code_components":manifest,
                           "code_sha256":hashlib.sha256(audit.canonical(manifest).encode()).hexdigest(),
                           "threshold_minutes":15,"attachment_limit_m":50.0,"walking_speed_m_s":1.25},
            "city_development":{"status":"diagnostic_only","thresholds":mins,
                                "point_assessment":{"good":1,"gap":0,"unknown":1},
                                "osm_inventory":{"arrival":{"records":1,"attached":1},
                                                 "attraction":{"records":2,"attached":1},
                                                 "food":{"records":1,"attached":1},"service":{"records":0,"attached":0}},
                                "metrics":baseline_m,"map":{"features":[{"properties":m} for m in markers]},
                                "scenarios":[{"id":"S0","status":"baseline","metrics":baseline_m}],
                                "network_diagnostics":{"source_snapshot":net,
                                  "coverage":{"evaluated_pairs":0,"evaluated_detour_probes":0,
                                              "pair_selection":"fixture","detour_probe_limit":24,"population_complete":False,
                                              "presentation_min_stair_reduction_m":5,
                                              "presentation_min_contingency_replaced_length_m":10,
                                              "presentation_deduplicates_same_edge_changes":True},
                                  "routes":[],"structural_fragility":[]},
                                **{k:{"status":"unknown","value":None,"reason":"no matched source"} for k in
                                   ("traffic_congestion","actual_visitation","transit_frequency")}}}


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def put(self, data, name="city.json"):
        path=self.path/name
        path.write_text(json.dumps(data),encoding="utf-8")
        return path

    def test_cli_and_declared_missing_city(self):
        seq = [str(self.put(fixture())), "--expected","Выборг","--expected","Тихвин",
               "--unavailable","Тихвин=Надёжный цифровой контур отсутствует.",
               "--out",str(self.path/"summary.json"),"--markdown",str(self.path/"compare.md")]
        self.assertEqual(audit.main(seq), 0)
        out=json.loads((self.path/"summary.json").read_text(encoding="utf-8"))
        self.assertEqual(out["scope"]["unavailable_cities"], 1)
        self.assertEqual(out["cities"][0]["assessment"]["share_percent"]["unknown"], 50.0)
        self.assertEqual(out["cities"][0]["scenario_status"], "no_modeled_pairs")
        self.assertEqual(out["unavailable"][0]["scenario_status"], "unavailable_input")
        self.assertIn("0 / 2 (0.00%)", (self.path/"compare.md").read_text(encoding="utf-8"))
        self.assertEqual(audit.main(seq), 2)  # refuses to overwrite

    def test_cohort_blocks_duplicate_and_incomplete(self):
        a,b = self.put(fixture()), self.put(fixture("выборг",2),"duplicate.json")
        with self.assertRaisesRegex(audit.AuditError,"repeated"):
            audit.assemble([a,b])
        with self.assertRaisesRegex(audit.AuditError,"cohort mismatch"):
            audit.assemble([a],expected=["Выборг","Приозерск"])

    def test_different_snapshot_and_protocol_are_not_comparable(self):
        a = self.put(fixture())
        other=fixture("Луга",2)
        other["sources"]["pbf"]["sha256"] = other["sources"]["boundary"]["pbf_sha256"] = "9"*64
        with self.assertRaisesRegex(audit.AuditError,"different pbf_sha256"):
            audit.assemble([a,self.put(other,"other.json")])
        other=fixture("Луга",2)
        other["city_development"]["thresholds"]["minutes"] = other["methodology"]["threshold_minutes"] = 20
        with self.assertRaisesRegex(audit.AuditError,"different methodology"):
            audit.assemble([a,self.put(other,"other.json")])

    def test_bookkeeping_and_false_zero_claim(self):
        data=fixture()
        data["city_development"]["osm_inventory"]["arrival"]["attached"]=0
        with self.assertRaisesRegex(audit.AuditError,"Inventory and map disagree"):
            audit.assemble([self.put(data)])
        data=fixture()
        data["city_development"]["traffic_congestion"]["value"]=0
        with self.assertRaisesRegex(audit.AuditError,"Unjustified current operating condition"):
            audit.assemble([self.put(data)])

    def test_prepatch_rounding_is_strict_except_explicit_forensic_mode(self):
        data=fixture()
        data["city_development"]["map"]["features"][2]["properties"].update(arrival_status="beyond",arrival_minutes=15.0)
        data["city_development"]["metrics"][0]["value"]=0
        with self.assertRaisesRegex(audit.AuditError,"Rounded marker"):
            audit.assemble([self.put(data)])
        out=audit.assemble([self.put(data)],allow_legacy_rounding=True)
        a=out["cities"][0]["assessment"]
        self.assertEqual(a["source_map_counts"]["good"],1)
        self.assertEqual(a["counts"],{"good":0,"gap":1,"unknown":1})
        self.assertEqual(a["threshold_rounding_differences"],{"arrival":1,"food":0,"combined":1})

    def test_zero_denominator_unknown_not_zero_percent(self):
        data=fixture()
        d=data["city_development"]
        d["map"]["features"]=d["map"]["features"][:2]
        d["point_assessment"]={"good":0,"gap":0,"unknown":0}
        d["osm_inventory"]["attraction"]={"records":0,"attached":0}
        for a in d["metrics"]:
            a["value"]=None
        out=audit.assemble([self.put(data)])
        self.assertEqual(out["cities"][0]["assessment"]["share_percent"],dict.fromkeys(audit.DISPOSITIONS))
        self.assertIn("нет знаменателя",audit.markdown(out))

    def test_raw_pbf_digest_consistency(self):
        path=self.path/"source.pbf"
        path.write_bytes(b"fixture")
        data=fixture()
        with self.assertRaisesRegex(audit.AuditError,"PBF bytes"):
            audit.assemble([self.put(data)],pbf=path)
        sh=audit.file_sha(path)
        data["sources"]["pbf"]["sha256"]=data["sources"]["boundary"]["pbf_sha256"]=sh
        self.assertTrue(audit.assemble([self.put(data)],pbf=path)["data_integrity"]["pbf_bytes_rehashed"])

    @unittest.skipUnless("VYBORG_AUDIT_REAL_JSON" in os.environ,"optional approved real export")
    def test_actual_scenario_arithmetic_geometry_and_related_same_edges(self):
        data=json.loads(Path(os.environ["VYBORG_AUDIT_REAL_JSON"]).read_text(encoding="utf-8"))
        out=audit.assemble([self.put(data)],allow_legacy_rounding=True)
        self.assertEqual(out["cities"][0]["name"],"Выборг")
        self.assertGreaterEqual(out["cities"][0]["scenario_counts"]["lower_tagged_stairs"],1)
        self.assertGreaterEqual(out["cities"][0]["scenario_counts"]["contingency_route"],1)
        self.assertEqual(out["cities"][0]["scenarios"][0]["representative_metrics"]["tagged_stairs_m"]["delta"], -18.271)
        corrupt = copy.deepcopy(data)
        corrupt["city_development"]["scenarios"][1]["metrics"][0]["delta"] += .001
        with self.assertRaisesRegex(audit.AuditError,"arithmetic"):
            audit.assemble([self.put(corrupt)],allow_legacy_rounding=True)
        corrupt=copy.deepcopy(data)
        e=corrupt["city_development"]["scenarios"][1]["evidence"]["also_for_modeled_pairs"][0]
        e["destination"]=corrupt["city_development"]["scenarios"][1]["evidence"]["destination"]
        with self.assertRaisesRegex(audit.AuditError,"Duplicate related"):
            audit.assemble([self.put(corrupt)],allow_legacy_rounding=True)


if __name__ == "__main__":
    unittest.main()
