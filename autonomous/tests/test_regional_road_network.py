from pathlib import Path
import json
import tempfile
import unittest

import osmium as o
from regional_road_extract import CITY_IDS, canonical, digest, extract
from regional_road_network import GEOD, directions, gateway, node_blocks, permitted, run, search, turn_rules

class NetworkTests(unittest.TestCase):
    def test_passenger_car_mode_and_conditional_deny(self):
        for tags,answer in (
            ({"highway":"residential"},(1,-1)),
            ({"highway":"motorway"},(1,)),
            ({"highway":"motorway_link"},()),
            ({"highway":"motorway_link","oneway":"no"},(1,-1)),
            ({"highway":"residential","junction":"roundabout","oneway":"no"},(1,-1)),
            ({"highway":"primary","oneway":"-1"},(-1,)),
            ({"highway":"primary","oneway":"reversible"},()),
            ({"highway":"residential","access":"private","motorcar":"yes"},(1,-1)),
            ({"highway":"residential","access":"yes","motorcar:forward":"no"},(-1,)),
            ({"highway":"residential","vehicle:conditional":"no @ (wet)"},()),
            ({"highway":"residential","construction":"primary"},()),
            ({"highway":"residential","route":"ferry"},()),
            ({"highway":"primary","ford":"yes"},()),
            ({"highway":"service","service":"driveway"},()),
        ):
            self.assertEqual(directions(tags),answer)
        self.assertTrue(node_blocks({"barrier":"border_control"}))
        self.assertTrue(node_blocks({"barrier":"gate"}))
        self.assertTrue(node_blocks({"motorcar":"no"}))
        self.assertFalse(node_blocks({"barrier":"gate","motorcar":"yes"}))

    def test_direction_topology_and_no_untagged_intersection(self):
        graph={1:[(2,30,500)],2:[(3,30,500)],7:[(8,31,20)]}
        self.assertEqual(search(graph,{},1,{3,8}),{3:(1000,[(1,2,30,500),(2,3,30,500)])})
        self.assertEqual(search(graph,{},3,{1}),{})

    def test_restrictions_only_no_and_uncertain_via_way(self):
        roads={1:[(2,10,5)],2:[(3,20,5),(4,21,6)],4:[(3,22,6)]}
        rows=[
         ["turn",50,{"type":"restriction","restriction":"no_left_turn"},[["w",10,"from"],["n",2,"via"],["w",20,"to"]]],
         ["turn",51,{"type":"restriction","restriction":"only_right_turn"},[["w",10,"from"],["w",99,"via"],["w",20,"to"]]],
         ["turn",52,{"type":"restriction","restriction":"no_left_turn","except":"motorcar"},[["w",90,"from"],["n",2,"via"],["w",20,"to"]]],
        ]
        rules,banned,counts=turn_rules(rows,{10,20,21,22,90})
        self.assertEqual(banned,{10})
        self.assertEqual(counts["via_node_restrictions_loaded"],1)
        self.assertEqual(search(roads,rules,1,{3})[3][0],17)
        uturn={(2,10):[("only_u_turn",{10},61)]}
        self.assertTrue(permitted(uturn,2,1,10,1,10))
        self.assertFalse(permitted(uturn,2,1,10,3,10))

    def test_snap_is_common_proximity_rule_not_a_target_reach_rule(self):
        from shapely.geometry import box
        nodes={1:(30.,60.),2:(30.0001,60.),3:(30.0002,60.),4:(30.0003,60.)}
        links={1:[(2,10,2)],2:[(3,10,2)],3:[(4,20,2)],4:[(3,20,2)]}
        incident={1:{4},2:{1},3:{2,4},4:{3}}
        tags={10:{"highway":"service"},20:{"highway":"residential"}}
        hub=[(0,800,"Bus station","bus_station",nodes[2])]
        g=gateway("test",{"name":"Test","geometry":box(29.99,59.99,30.01,60.01)},hub,links,nodes,tags,incident)
        self.assertEqual(g["id"],"node/3")
        self.assertEqual(g["source_hub"]["id"],"node/800")
        self.assertEqual(g["reciprocal_public_way_ids"],[20])
        self.assertGreater(g["snap_distance_m"],0.)

    def test_six_frozen_city_fixture_replay_pair_completeness_and_true_distance(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); p=d/"fixture.osm.pbf"; road=d/"roads.jsonl"
            date="2026-12-18T21:21:19Z"
            header=o.io.Header(); header.set("osmosis_replication_timestamp",date)
            coords=[(30.0+i*0.02,60.0) for i in range(8)]
            with o.SimpleWriter(str(p),header=header) as w:
                for i,xy in enumerate(coords):
                    w.add_node(o.osm.mutable.Node(id=i+1,location=xy,tags={"amenity":"bus_station","name":f"Hub {i}"}))
                w.add_way(o.osm.mutable.Way(id=100,nodes=list(range(1,9)),tags={"highway":"primary"}))
            for i,slug in enumerate(CITY_IDS,1):
                x,y=coords[i]; s=.002
                ring=[[x-s,y-s],[x+s,y-s],[x+s,y+s],[x-s,y+s],[x-s,y-s]]
                city={"as_of":date,"city":slug,"sources":{"pbf":{"sha256":digest(p)}},
                      "methodology":{"code_sha256":"a"*64},
                      "boundary":{"properties":{"region_relation_id":9,"relation_id":1000+i},
                                  "geometry":{"type":"Polygon","coordinates":[ring]}}}
                (d/(slug+".json")).write_bytes(canonical(city))
            evidence=extract(p,d,road,d/"scratch",progress=lambda _:None)
            a=run(d,road,evidence["derivative_sha256"])
            b=run(d,road,evidence["derivative_sha256"])
            self.assertEqual(canonical(a),canonical(b))
            r=a["regional_road_network"]; g={k["city"]:k for k in r["gateways"]}
            pairs=r["pairs"]
            self.assertEqual(len(pairs),30)
            self.assertEqual(len({(q["origin"],q["destination"]) for q in pairs}),30)
            self.assertEqual(r["modeled_path_count"],30)
            for pair in pairs:
                pts=pair["geometry"]["coordinates"]
                self.assertEqual(pts[0],g[pair["origin"]]["coords"])
                self.assertEqual(pts[-1],g[pair["destination"]]["coords"])
                self.assertTrue(pair["distance_m"] >= GEOD.inv(*pts[0],*pts[-1])[2]-0.01)
                self.assertEqual(pair["way_ids"],[100])
                self.assertEqual(len(pair["osm_way_chain"]),len(pts)-1)
            self.assertTrue(all(v["value"] is None for v in a["observations"].values()))
            with self.assertRaisesRegex(ValueError,"hash"):
                run(d,road,"3"*64)
            archive=d/"archive"; archive.mkdir()
            for slug in CITY_IDS:
                prior=json.loads((d/(slug+".json")).read_bytes())
                prior["methodology"]["code_sha256"]="b"*64
                (archive/(slug+".json")).write_bytes(canonical(prior))
            replay=run(archive,road,evidence["derivative_sha256"],extraction_city_dir=d,snapshot_mode="archive")
            self.assertEqual(replay["snapshot_mode"],"archive")
            self.assertEqual(replay["regional_road_network"],a["regional_road_network"])
            self.assertNotEqual(replay["sources"]["city_input_sha256"], replay["sources"]["derivative_city_input_sha256"])
            test_city=archive/(CITY_IDS[0]+".json")
            changed=json.loads(test_city.read_bytes())
            changed["boundary"]["properties"]["relation_id"]+=999
            test_city.write_bytes(canonical(changed))
            with self.assertRaisesRegex(ValueError,"scope"):
                run(archive,road,extraction_city_dir=d,snapshot_mode="archive")

if __name__=="__main__":
    unittest.main()
