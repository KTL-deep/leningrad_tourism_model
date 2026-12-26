import copy
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from development.cohort_registry import assess_on_graph, assess_selected, build_case_registry
from development.node_context import build_node_context, write_context
from development.poi_quality import quality_rows

CITY, SHA, REPORT, DATE = "Приозерск", "a"*64, "b"*64, "2026-12-18T21:21:19Z"


def point(i, role, name=None, xy=(30,60), node=100, **extra):
    return {"type":"Feature","geometry":{"type":"Point","coordinates":list(xy)},"properties": {
        "id":i,"role":role,"name":name or i, "node_id":node,
        "status":"conditional_nearby_node" if node else "unknown", **extra}}


def docs():
    a = point("node/1","arrival","Порт")
    b = point("node/2","attraction","Музей",assessment_from_arrival="within",assessment_to_food="within")
    c = point("way/3","attraction","Музей",node=None)
    d = point("way/4","attraction","Башня",assessment_from_arrival="unknown",assessment_to_food="within")
    boundary = {"type":"Polygon","coordinates":[[[29.,59.],[31.,59.],[31.,61.],[29.,61.],[29.,59.]]]}
    city = {"city":CITY,"as_of":DATE,"source_run_id":"run", "sources":{"pbf":{"sha256":SHA}},
            "boundary":{"id":"relation/999","geometry":boundary},
            "city_development":{"thresholds":{"minutes":15},"map":{"features":[a,b,c,d]}}}
    pp = {"city":CITY,"as_of":DATE,"pbf_sha256":SHA,"source_report_sha256":REPORT,"source_run_id":"run",
          "fixed_landmark_ids":["node/2","way/3","way/4"],"fixed_landmark_count":3,"baseline":{"both_within":1}}
    tt = {"osm_as_of":DATE,"source_pbf_sha256":SHA,"source_report_sha256":REPORT,"source_run_id":"run",
          "passport":{"city":CITY,"preset_anchors":[{"id":"node/1","role":"arrival","xy":[30,60]},
              {"id":"node/2","role":"attraction","hours_tag":"Mo-Fr 10:00-17:00"}]}}
    return city,pp,tt


class RegistryTests(unittest.TestCase):
    def test_denominators_exact_ids_and_unknown_hours(self):
        out = build_node_context(*docs())
        m = out["metrics"]["coverage"]["both_within"]
        self.assertEqual([m[k] for k in ("n_all","n_attached","n_known","n_within")], [3,2,1,1])
        rr = {r["id"]:r for r in out["poi_quality"]["rows"]}
        self.assertEqual(rr["node/2"]["hours_tag"],"Mo-Fr 10:00-17:00")
        self.assertIsNone(rr["way/3"]["hours_tag"])
        self.assertEqual(out["poi_quality"]["possible_duplicate_groups"][0]["ids"],["node/2","way/3"])
        self.assertEqual(out["connections"]["records"],[])
        self.assertEqual(out["connections"]["evidence_by_kind"]["tourist_flow"],"not_supplied")

    def test_roles_strata_cap_and_unattached_do_not_select_for_success(self):
        city, *_ = docs()
        points=[point("node/1","arrival","Вокзал",tags={"railway":"station"})] + [
            point("way/"+str(i),"attraction","Музей",node=None if i == 10 else 1,
                  tags={"tourism":"museum" if i%2 else "gallery"}) for i in range(10,35)]
        city["city_development"]["map"]["features"]=points
        q = quality_rows(city)["rows"]
        out = build_case_registry(q)
        self.assertEqual((out["eligible_count"],out["selected_count"],out["excluded_by_limit"]), (25,24,1))
        self.assertEqual([s["selected_count"] for s in out["strata"]],[12,12])
        self.assertEqual(out,build_case_registry(list(reversed(q))))
        routed = assess_selected(out, route_lookup=lambda a,b:("unreachable_on_snapshot",None))
        self.assertEqual([x["id"] for x in out["selected"]],[x["id"] for x in routed["selected"]])
        self.assertEqual({x["routing_status"] for x in routed["selected"]},
                         {"unknown_attachment","unreachable_on_snapshot"})
        self.assertEqual(build_case_registry([])["empty_named_roles"],["arrival","attraction"])

    def test_directed_graph_dead_end_parallel_and_no_detour_preserve_ids(self):
        import networkx as nx
        g = nx.MultiDiGraph()
        g.add_edge(1,2,travel_time_s=25); g.add_edge(1,2,travel_time_s=5)
        registry = {"selected":[{"id":label,"origin_node":a,"destination_node":b,"routing_status":"not_computed"}
                                for a,b,label in [(1,2,"out"),(2,1,"return"),(1,3,"unbound")]]}
        out = assess_on_graph(registry,g)["selected"]
        self.assertEqual([(r["routing_status"],r["model_leg_seconds"]) for r in out],
                         [("modeled_on_snapshot",5),("unreachable_on_snapshot",None),("endpoint_not_attached",None)])
        g.add_edge(2,3)  # No implicit one-second walks.
        with self.assertRaisesRegex(ValueError,"walking time"):
            assess_on_graph(registry,g)

    def test_source_mismatch_fails_without_name_fallback(self):
        city,p,t = docs()
        for key in ("osm_as_of","source_pbf_sha256","source_run_id","source_report_sha256"):
            with self.assertRaises(ValueError):
                build_node_context(city,p,dict(t, **{key:"other"}))
        with self.assertRaises(ValueError):
            build_node_context(city,dict(p,fixed_landmark_ids=["node/2"]*3),t)
        bad = copy.deepcopy(t)
        bad["passport"]["preset_anchors"][1]["id"] = "way/1001"
        with self.assertRaises(ValueError):
            build_node_context(city,p,bad)

    def test_directed_road_proxy_is_not_a_passenger_transfer(self):
        city,p,t = docs()
        gate={"city":"priozersk","city_name":CITY,"id":"node/8",
              "source_hub":{"id":"node/9","coords":[30.05,60.02]}}
        regional={"sources":{"pbf_sha256":SHA,"city_input_sha256":{"priozersk":REPORT}},"as_of":DATE,
                  "regional_road_network":{"gateways":[gate],"pairs":[
                      {"origin":"priozersk","destination":"vyborg","origin_gateway_id":"node/8",
                       "destination_gateway_id":"node/19","status":"modeled_physical_path","distance_m":23000},
                      {"origin":"vyborg","destination":"priozersk","origin_gateway_id":"node/19",
                       "destination_gateway_id":"node/8","status":"no_path_in_model"}]}}
        conn=build_node_context(city,p,t,regional)["connections"]
        self.assertEqual([r["direction"] for r in conn["records"]],["outbound","inbound"])
        self.assertGreater(conn["transfer"]["hub_to_arrival_straight_m"],2000)
        self.assertEqual(conn["transfer"]["hub_to_arrival_identity"],"different_mapped_objects")
        self.assertEqual(conn["transfer"]["walking_transfer"],"not_verified")
        self.assertEqual(conn["evidence_by_kind"]["scheduled_service"],"not_supplied")
        gate["city_name"] = "Приозерский район"
        with self.assertRaises(ValueError):
            build_node_context(city,p,t,regional)

    def test_verified_layer_retains_external_services_without_inflating_denominator(self):
        city,p,t = docs()
        def f(oid, tags, xy):
            return {"id":oid,"type":"Feature","geometry":{"type":"Point","coordinates":xy},
                    "properties":{"tags":tags}}
        features = [f("node/1",{"public_transport":"stop_position"},[30,60]),
                    f("node/2",{"tourism":"museum"},[30,60]),f("way/3",{},[30,60]),f("way/4",{},[30,60]),
                    f("node/19",{"amenity":"cafe"},[31.0001,60]),
                    f("node/20",{"railway":"tram_stop"},[31.0001,60]),
                    f("node/21",{"tourism":"museum"},[31.0001,60])]
        raw=b"".join(json.dumps(x).encode()+b"\n" for x in features)
        city["sources"]["poi"]={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        with tempfile.TemporaryDirectory() as td:
            layer=Path(td)/"poi.features"
            layer.write_bytes(raw)
            out=build_node_context(city,p,t,poi_layer=layer)
            r=out["poi_quality"]["outer_service_and_arrival_rows"]
            self.assertEqual([(i["id"],i["role"]) for i in r],[("node/20","arrival"),("node/19","food")])
            self.assertEqual(out["case_registry"]["strata"][0]["arrival_kind"],"public_transport=stop_position")
            self.assertEqual(out["metrics"]["coverage"]["both_within"]["n_all"],3)
            layer.write_bytes(raw.replace(b"cafe",b"fake"))
            with self.assertRaisesRegex(ValueError,"SHA256"):
                build_node_context(city,p,t,poi_layer=layer)

    def test_output_is_readable_and_does_not_replace_a_previous_bundle(self):
        out = build_node_context(*docs())
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)/"узел"
            write_context(out,dest)
            self.assertEqual(json.loads((dest/"node-passport.json").read_bytes())["city"],CITY)
            with (dest/"poi-quality.csv").open(encoding="utf-8-sig",newline="") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))),4)
            self.assertTrue((dest/"case-registry.json").exists())
            with self.assertRaises(FileExistsError):
                write_context(out,dest)
