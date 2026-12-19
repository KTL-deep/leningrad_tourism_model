import copy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from export_regional import make_html, pack, proxy_sensitivity, regional_section, timetable_section

PBF, METHOD, NETWORK = ("a"*64, "b"*64, "c"*64)
NOW = "2026-12-18T21:21:19Z"


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        rows = []
        self.locations = {"test_one": [28, 60], "test_two": [30, 61]}
        for index, (id_, location) in enumerate(self.locations.items()):
            city = ["Город один", "Город два <b>"][index]
            run = str(index + 1) * 32
            x, y = location
            raw = dict(city=city, input_kind="archived_osm_pbf", source_run_id=run,
                       schema_version=3, as_of=NOW, area_id=str(index + 1)*64, methodology=dict(code_sha256=METHOD),
                       sources=dict(pbf=dict(sha256=PBF, osm_timestamp=NOW), network=dict(sha256=NETWORK)),
                       boundary=dict(id=f"relation/{index+1}", geometry=dict(type="Polygon", coordinates=[
                           [[x-.1,y-.1],[x-.1,y+.1],[x+.1,y+.1],[x+.1,y-.1],[x-.1,y-.1]]])),
                       city_development=dict(thresholds={"minutes":15,"speed_m_s":1.25,"snap_m":50},
                           osm_inventory={"attraction":{"records":4,"attached":3}},
                           point_assessment={"good":2,"gap":1,"unknown":1},
                           metrics=[{"id":"arrival_covered","value":2},{"id":"food_covered","value":3}],
                           scenarios=[{"id":"S0"},{"id":"S1"}]))
            path = self.root / (id_ + ".json")
            digest = self.save(path, raw)
            rows.append(dict(slug=id_.replace("_","-"), city=city, report=path.name, run_id=run,
                             sha256=digest, pbf_sha256=PBF))
        self.config = self.root / "manifest.json"
        self.save(self.config, dict(cities=rows, method_url="https://example.test/method"))
        self.bundle = pack(self.config)
        self.ids = {r["id"]:r for r in self.bundle["cities"]}

    def save(self, path, value):
        raw = json.dumps(value, ensure_ascii=False).encode()
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def fixture_road(self):
        a,b = list(self.ids)
        x,y = self.locations[a],self.locations[b]
        v = dict(schema_version=1, as_of=NOW, status="completed",
                 sources=dict(pbf_sha256=PBF, city_input_sha256={k:c["report_sha256"] for k,c in self.ids.items()}),
                 methodology=dict(city_methodology_sha256=METHOD),
                 regional_road_network=dict(ordered_pair_count=2, modeled_path_count=1, gateways=[
                     dict(city=a,id="node/1",coords=x), dict(city=b,id="node/2",coords=y)], pairs=[
                         dict(origin=a,destination=b,status="modeled_physical_path",distance_m=2000,edge_count=2,
                              origin_gateway_id="node/1",destination_gateway_id="node/2",
                              geometry=dict(type="LineString",coordinates=[x,[29,60],y])),
                         dict(origin=b,destination=a,status="no_path_in_model",distance_m=None,geometry=None)]))
        return v

    def test_baseline_unavailable_and_embedded_data_safe(self):
        self.assertEqual(self.bundle["regional"]["pairs"],[])
        self.assertEqual(self.bundle["timetable"]["status"],"unavailable")
        self.assertEqual(self.bundle["portfolios"]["status"],"unavailable")
        self.assertEqual(self.bundle["cities"][1]["cohort"]["unknown"],1)
        html = make_html(self.bundle)
        self.assertIn("Город два &lt;b&gt;", html)
        self.assertIn(r"Город два \u003cb\u003e", html)
        self.assertIn("default-src 'none'", html)
        self.assertIn("../cities/test-two.html", html)
        self.assertNotIn("/* REGIONAL_APP */", html)

    def test_integrity_rejects_modified_pinned_city_report(self):
        root = self.root / "test_one.json"
        root.write_bytes(root.read_bytes()+b" ")
        with self.assertRaisesRegex(ValueError,"Digest mismatch"):
            pack(self.config)

    def test_pinned_road_shape_and_direction_only(self):
        raw = self.fixture_road()
        p = self.root / "regional.json"
        sha = self.save(p, raw)
        section = pack(self.config, [("regional",(str(p),sha))])["regional"]
        self.assertEqual(section["pairs"][0]["geometry"]["coordinates"][1],[29,60])
        self.assertIsNone(section["pairs"][1]["geometry"])
        wrong = copy.deepcopy(raw)
        wrong["regional_road_network"]["pairs"][0]["geometry"]["coordinates"].reverse()
        with self.assertRaisesRegex(ValueError,"endpoints"):
            regional_section(wrong,self.ids,NOW,PBF)
        wrong = copy.deepcopy(raw)
        wrong["sources"]["city_input_sha256"]["test_one"] = "0"*64
        with self.assertRaisesRegex(ValueError,"individual city reports"):
            regional_section(wrong,self.ids,NOW,PBF)
        wrong = copy.deepcopy(raw)
        wrong["sources"]["pbf_sha256"] = "0"*64
        with self.assertRaisesRegex(ValueError,"approved OSM"):
            regional_section(wrong,self.ids,NOW,PBF)

    def test_missing_gateway_cannot_look_like_route(self):
        d = self.fixture_road()
        nw = d["regional_road_network"]
        nw["gateways"][1].update(id=None,coords=None)
        nw["pairs"][0].update(status="unknown_gateway",geometry=None,distance_m=None)
        nw["pairs"][1].update(status="unknown_gateway")
        nw["modeled_path_count"]=0
        section = regional_section(d,self.ids,NOW,PBF)
        self.assertIsNone(section["gateways"][1]["coords"])
        self.assertTrue(all(x["geometry"] is None for x in section["pairs"]))

    def test_proxy_sensitivity_only_for_the_frozen_selected_graph(self):
        road = self.fixture_road()
        road["snapshot_mode"] = "archive"
        road["sources"]["derivative_sha256"] = NETWORK
        raw = dict(schema_version=1,kind="regional_proxy_choice_sensitivity_not_project_impact",
                   as_of=NOW,snapshot_mode="archive",initial_modeled_path_count=0,
                   selected_modeled_path_count=1,ordered_pair_count=2,selected_report_sha256="e"*64,
                   initial_report_sha256="d"*64,same_road_derivative_sha256=NETWORK)
        self.assertEqual(proxy_sensitivity(raw,road,"e"*64,NOW),{"initial":0,"selected":1,"total":2})
        with self.assertRaisesRegex(ValueError,"final pinned"):
            proxy_sensitivity(raw,road,"d"*64,NOW)
        with self.assertRaisesRegex(ValueError,"final pinned"):
            proxy_sensitivity(raw | {"same_road_derivative_sha256": "f"*64},road,"e"*64,NOW)

    def test_timetable_only_dated_explicit_source(self):
        a,b = list(self.ids)
        raw = dict(schema_version=1,status="scheduled_only", service_date="2026-12-19",source_authority="Проверка",
                   timezone="Europe/Moscow",source_url="https://example.test/schedule",sha256="f"*64,
                   observed_service=None, connections=[dict(from_city_id=a,to_city_id=b,scheduled_trip_count=1)])
        self.assertEqual(len(timetable_section(raw,self.ids)["connections"]),1)
        with self.assertRaisesRegex(ValueError,"dated GTFS"):
            timetable_section(raw|{"source_url":"javascript:alert(1)"},self.ids)
        with self.assertRaisesRegex(ValueError,"observational claim"):
            timetable_section(raw|{"observed_service":True},self.ids)

    def test_portfolio_coverage_is_pinned_and_arithmetic(self):
        c = self.ids["test_one"]
        data = dict(schema_version=1, city=c["name"], source_report_sha256=c["report_sha256"],
                    source_code_sha256=METHOD,source_run_id=c["run_id"],area_id=c["area_id"],
                    network_sha256=NETWORK,pbf_sha256=PBF,as_of=NOW,threshold_minutes=15,
                    fixed_landmark_count=4,transit_services_modeled=False,
                    packages=[dict(id="navigation",kind="existing_walk_choices",coverage={
                        k: dict(before=v,after=v,delta=0) for k,v in (
                        ("arrival_within",2),("food_within",3),("both_within",2),("modeled_gap",1),("overall_unknown",1))})])
        p = self.root / "portfolio.json"
        digest = self.save(p,data)
        result = pack(self.config,portfolio_specs=[(p,digest)])
        self.assertEqual(result["portfolios"]["cities"][0]["packages"][0]["coverage"]["overall_unknown"]["before"],1)
        data["packages"][0]["coverage"]["both_within"]["delta"]=1
        with self.assertRaisesRegex(ValueError,"Invalid portfolio delta"):
            pack(self.config,portfolio_specs=[(p,self.save(p,data))])
        data["source_report_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"approved city report"):
            pack(self.config,portfolio_specs=[(p,self.save(p,data))])


if __name__ == "__main__":
    unittest.main()
