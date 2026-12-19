"""Contract and failure cases, no network/other cities."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import spatial_city_run as run

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
PREVIOUS = "2026-12-18T21:21:19Z"
AREA = "a"*64
RUN = "1"*32
CITY = "Тестовый город"
BOUNDARY = {"type":"Polygon", "coordinates":[[[30, 60], [31, 60], [31, 61], [30, 61], [30, 60]]]}
GRAPH_INPUT = {"type":"FeatureCollection", "features":[{"id":"way/1"}],
               "provenance":{"osm_base_timestamp":PREVIOUS}}
POI_INPUT = {"type":"FeatureCollection", "features":[
    {"id":"node/1","properties":{"tags":{"name":"Вокзал", "railway":"station", "train":"yes"}}},
    {"id":"node/2","properties":{"tags":{"name":"Музей", "tourism":"museum"}}}],
             "provenance":{"osm_base_timestamp":PREVIOUS}}
VIEW = {"run":{"run_id":RUN, "area_id":AREA, "status":"partial"},
        "collection":{"study_area":{"name":CITY+", регион", "area_id":AREA,
                                  "jurisdictions":[run.REGION], "request_geometry":BOUNDARY}},
        "network":GRAPH_INPUT, "poi":POI_INPUT}
LAYERS = {role:{"snapshot_id":"2"*64, "sha256":"3"*64} for role in ("network", "poi")}
RAW = {"snapshot_id":"4"*64, "content_hash":"5"*64}


class FakeGraph:
    def __init__(self):
        self.nodes = {1:{"coordinate": (30.10,60.10)}, 2:{"coordinate": (30.11,60.11)}, 3:{"coordinate": (30.10,60.11)}}
    def __len__(self): return len(self.nodes)
    def is_directed(self): return True
    def is_multigraph(self): return True
    def number_of_edges(self): return 3
    def edges(self, *, keys, data):
        def edge(u,v,k,length,highway):
            return u,v,k,dict(tags={"highway":highway}, travel_time_s=length/1.25,
                             length_m=length, osm_id=k[0], segment=k[1])
        return (edge(1,2,(1,0,1),10,"steps"), edge(1,3,(2,0,1),8,"footway"), edge(3,2,(3,0,1),8,"footway"))


class SpatialTest(unittest.TestCase):
    def setUp(self):
        self.pipeline = SimpleNamespace(_source_inputs=lambda view: (LAYERS, RAW))
        self.view = deepcopy(VIEW)

    def verify_view(self, live=True, date=NOW):
        return run.verified_view(self.view, RUN, CITY if live else None, self.pipeline, date, 30, live)

    def test_collection_contract_with_no_statistics_feed(self):
        events = []
        def fake(args, *, statistics_adapter, result_callback):
            self.assertEqual(args, [f"{CITY}, {run.REGION}, Россия", "--store", "store"])
            status = statistics_adapter.discover(object())
            self.assertEqual(status.status, "excluded")
            self.assertEqual(status.reason, "disabled_spatial_only")
            self.assertIsNone(status.candidate)
            self.assertEqual(status.snapshot_ids, ())
            events.append(True)
            result_callback(dict(collection_status="succeeded", required_spatial_inputs_collected=True,
                                 run_manifest_id=RUN))
            return 0
        self.assertEqual(run.collect_id(SimpleNamespace(main=fake), CITY, Path("store")), RUN)
        self.assertEqual(events, [True])

    def test_identity_validation(self):
        self.assertEqual(self.verify_view()[-1]["status"], "fresh")
        self.view["run"]["area_id"] = "b"*64
        with self.assertRaisesRegex(run.RunError, "boundary differ"):
            self.verify_view()
        self.view = deepcopy(VIEW)
        self.view["collection"]["study_area"]["name"] = "Другой город"
        with self.assertRaisesRegex(run.RunError, "Name mismatch"):
            self.verify_view()
        self.view["collection"]["study_area"]["jurisdictions"] = ["Не область"]
        with self.assertRaisesRegex(run.RunError, "outside the supported region"):
            self.verify_view(False)

    def test_clocks_and_stale_archive(self):
        far = datetime(2027, 2, 1, tzinfo=timezone.utc)
        self.assertEqual(self.verify_view(False, far)[-1]["status"], "stale_archive")
        with self.assertRaisesRegex(run.RunError, "older"):
            self.verify_view(True, far)
        self.view["network"]["provenance"].clear()
        with self.assertRaisesRegex(run.RunError, "timestamp"):
            self.verify_view()

    def test_mixed_input_dates_and_empty_network(self):
        self.view["poi"]["provenance"]["osm_base_timestamp"] = "2026-12-18T19:00:00Z"
        with self.assertRaisesRegex(run.RunError, "dates differ"):
            self.verify_view()
        self.view = deepcopy(VIEW)
        self.view["network"]["features"].clear()
        with self.assertRaisesRegex(run.RunError, "empty"):
            self.verify_view()

    def test_spatial_processing_with_exact_tuple_edges(self):
        graph = FakeGraph()
        coords = {k:v["coordinate"] for k,v in graph.nodes.items()}
        layer_tasks = []
        def tags(path, nodes):
            self.assertEqual(path, Path("origin.pbf"))
            self.assertEqual(nodes, coords)
            layer_tasks.append("local_pbf")
            return {}
        walking = SimpleNamespace(way_records=lambda _: (coords,{1:([1,2],{"name":"Тестовый путь"})}),
                                 build_graph=lambda *_: (graph,{}), SPEED_M_S=1.25, SNAP_LIMIT_M=50.0)
        data = {"metrics": [], "diagnostics": [], "map":{"type":"FeatureCollection", "features":[]}}
        groups = {"arrival":[{"id":"node/1","node_id":1,"name":"Вокзал"}],
                  "attraction":[{"id":"node/2","node_id":2,"name":"Музей"}],"food":[]}
        def develop(area, poi, graph, coords, minutes, *, attach):
            self.assertEqual(minutes, 15)
            layer_tasks.append("baseline")
            return deepcopy(data)
        v2 = SimpleNamespace(attachment_lookup=lambda *_: object(),
                             _inventory=lambda *_:([], groups), develop=develop)
        params = dict(run_id=RUN, layers=LAYERS,
                      raw={"snapshot_id":RAW["snapshot_id"], "sha256":RAW["content_hash"]},
                      freshness={"osm_timestamp":PREVIOUS, "status":"fresh"},
                      nearby_source="Local boundary",
                      walking=walking, walk_pipeline=SimpleNamespace(_node_tags=tags), v2=v2)
        a = run.analyze_spatial(VIEW["collection"]["study_area"], GRAPH_INPUT, POI_INPUT, Path("origin.pbf"), **params)
        b = run.analyze_spatial(VIEW["collection"]["study_area"], GRAPH_INPUT, POI_INPUT, Path("origin.pbf"), **params)
        self.assertEqual(run._deterministic_payload(a), run._deterministic_payload(b))
        self.assertEqual(layer_tasks, ["local_pbf","baseline","local_pbf","baseline"])
        result = a["city_development"]
        self.assertEqual(result["traffic_congestion"]["value"], None)
        self.assertEqual([x["id"] for x in result["scenarios"]], ["S0","S1"])
        self.assertEqual(result["scenarios"][1]["metrics"][0]["delta"], -10.0)
        self.assertEqual(len(result["scenarios"][1]["actions"]["exclude"]), 1)
        self.assertFalse(a["methodology"]["ai_runtime"])

    def test_named_visitor_routes_prefer_passenger_terminal_and_heritage(self):
        names = {
            1: {"name":"Тестоград","railway":"station","train":"yes"},
            2: {"name":"Тестоград","amenity":"bus_station"},
            3: {"name":"Городская","railway":"station","public_transport":"station"},
            4: {"name":"Музей ремёсел","tourism":"museum","wikidata":"Q1"},
            5: {"name":"Сад","leisure":"park","wikipedia":"ru:Сад"},
            6: {"name":"Завод «Север»","tourism":"attraction","historic":"yes"},
            7: {"tourism":"viewpoint"},
            8: {"name":"Грузовая","railway":"station","train":"yes","service":"yard"},
            9: {"name":"Лестница","historic":"yes"}
        }
        def records(*ids):
            return [{"id":f"node/{i}","node_id":i} for i in ids]
        groups = {"arrival":records(1,2,3,8),"attraction":records(4,5,6,7,9)}
        features = {f"node/{i}":{"properties":{"tags":t}} for i,t in names.items()}
        coords = {i:(30 + i * .001,60) for i in names}
        pairs, labels, ranks = run._ordered_pairs(groups, coords, 24, features, "Тестоград")
        self.assertEqual(pairs[:2], [(1,4),(1,5)])
        self.assertEqual(set(pairs), {(i,j) for i in (1,2,3) for j in (4,5)})
        self.assertEqual(labels[(1,4)], ("Ж/д станция «Тестоград»", "Музей ремёсел"))
        self.assertEqual(labels[(2,4)][0], "Автовокзал «Тестоград»")
        self.assertLess(ranks[(1,5)], ranks[(2,4)])
        small, _, _ = run._ordered_pairs(groups, coords, 1, features, "Тестоград")
        self.assertEqual(small, [(1,4)])

    def test_scenario_display_filters_tiny_gains_and_groups_same_action(self):
        net = run.network_diagnostics.analyze_network(
            FakeGraph(), pairs=[(1,2)], source_snapshot="s", max_fragility_edges=0)
        sample = net["routes"][0]
        self.assertEqual(sample["lower_tagged_stair_option"]["difference"]["tagged_stairs_m"], -10.0)
        duplicate = deepcopy(sample)
        duplicate["destination"] = 3
        tiny = deepcopy(sample)
        tiny["destination"] = 4
        tiny["lower_tagged_stair_option"]["difference"]["tagged_stairs_m"] = -.25
        net["routes"] += [duplicate, tiny]
        scenarios = run._scenarios(net, {
            (1,2):("Вокзал", "Художественный музей"),
            (1,3):("Вокзал", "Парк"),
            (1,4):("Вокзал", "Галерея")}, [])
        self.assertEqual(len(scenarios), 2)
        proof = scenarios[1]["evidence"]
        self.assertEqual(proof["destination_name"], "Художественный музей")
        self.assertEqual(proof["also_for_modeled_pairs"], [
            {"origin":1,"destination":3,"origin_name":"Вокзал","destination_name":"Парк"}])

    def test_context_priorities_bounds_and_budget(self):
        def road(ident, highway, name, geometry):
            return {"id":ident, "properties":{"tags":{"name":name,"highway":highway}},
                    "geometry":{"type":"LineString","coordinates":geometry}}
        underlay = {"features":[
            road("way/b", "residential", "Улица", [[30.5,60.5],[30.4,60.6]]),
            road("way/a", "primary", "Шоссе", [[30.7,60.7],[30.8,60.8]]),
            road("way/c", "primary", "Далеко", [[40.1,60.1],[40.2,60.2]]),
            road("way/d", "footway", "", [[30.2,60.2],[30.3,60.3]]),
        ]}
        paths, stats = run._road_context(underlay, BOUNDARY, max_lines=1)
        self.assertEqual(paths[0]["properties"]["id"], "way/a")
        self.assertEqual(paths[0]["properties"]["role"], "major_street_context")
        self.assertTrue(paths[0]["properties"]["contextual_only"])
        self.assertEqual(stats["candidates"],2)
        self.assertTrue(stats["truncated"])

    def test_navigable_reserve_route_is_not_congestion_or_closure(self):
        class NoStairs(FakeGraph):
            def edges(self,**kwargs):
                for a,b,k,data in super().edges(**kwargs):
                    yield a,b,k,data | {"tags":{"highway":"footway"}}
        net=run.network_diagnostics.analyze_network(NoStairs(), pairs=[(1,2)], source_snapshot="s",
                                                    include_detour_geometry=True)
        scenarios=run._scenarios(net,{1:"Узел",2:"Музей"},[])
        self.assertEqual(len(scenarios),2)
        s=scenarios[1]
        self.assertEqual(s["kind"],"contingency_route")
        self.assertIn("закрытие не утверждается",s["reason"])
        self.assertTrue(s["evidence"]["tested_arc"])
        self.assertEqual(s["metrics"][-1]["delta"],-1)
        self.assertEqual(len(s["actions"]["add"]),2)
        self.assertIsNone(net["traffic_congestion"])

    def test_point_assessment_preserves_partial_unknown(self):
        def p(a,b,s=None):
            return {"type":"Feature","properties":{"role":"attraction","arrival_minutes":a,
                                                   "food_minutes":b,"arrival_status":s}}
        records = [p(0,14.999),p(0,None),p(16,None),p(None,2,"no_path")]
        marks, stats = run._assessment_markers(records)
        self.assertEqual(stats, {"good":1,"gap":2,"unknown":1})
        self.assertEqual([x["properties"]["assessment"] for x in marks],
                         ["good","unknown","gap","gap"])
        self.assertNotIn("assessment",records[0]["properties"])

    def test_point_threshold_uses_unrounded_seconds(self):
        def marker(t, food):
            return {"type":"Feature","properties":{"role":"attraction",
                "arrival_minutes":round(t / 60,3),
                "arrival_status":run._coverage_status(t, comparable=True),
                "food_status":food}}
        rows=[marker(900,"within"), marker(900.01,"unknown"), marker(899.99,"within"),
              {"type":"Feature","properties":{"role":"attraction","arrival_minutes":15,"food_status":"within"}}]
        marks, stats=run._assessment_markers(rows)
        self.assertEqual([x["properties"]["assessment"] for x in marks],
                         ["good","gap","good","unknown"])
        self.assertEqual(stats, {"good":2,"gap":1,"unknown":1})
        self.assertEqual([x["properties"]["arrival_minutes"] for x in rows],[15,15,15,15])
        self.assertEqual(run._coverage_status(None, comparable=True),"no_path")
        self.assertEqual(run._coverage_status(None, comparable=False),"unknown")

    def test_cli_archive_does_not_invoke_collection(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)/"output.json"
            expected = {"source_run_id":RUN}
            with patch.object(run, "bound_repository"), patch.object(run, "collect_id") as c,                     patch.object(run, "analyze", return_value=expected) as analyze, patch("builtins.print"):
                self.assertEqual(run.main(["--run-id", RUN, "--store", td, "--out", str(out)]), 0)
                c.assert_not_called()
                analyze.assert_called_once_with(Path(td).resolve(),RUN,None,30)
                self.assertEqual(json.loads(out.read_text()),expected)
                self.assertEqual(run.main(["--run-id", RUN, "--store", td, "--out", str(out)]), 2)
                self.assertEqual(json.loads(out.read_text()),expected)


if __name__ == "__main__":
    unittest.main()
