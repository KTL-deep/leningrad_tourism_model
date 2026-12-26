import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from src.analysis import walking_network as walking
from development.edge_policy_audit import audit_edge_policy, audit_verified_layer, evaluate_segment


def feature(i, refs, coords, **tags):
    return {"type":"Feature","id":f"way/{i}","geometry":{"type":"LineString","coordinates":[coords[x] for x in refs]},
            "properties":{"osm_type":"way","osm_id":i,"node_ids":refs,"tags":dict({"highway":"footway"},**tags)}}


def fixture():
    xy={1:[30,60],2:[30.01,60],3:[30.01,60.01],4:[30.02,60.01],5:[30.01,59.99],
        6:[30.01,60.02],7:[30.03,60],8:[30.04,60]}
    return {"type":"FeatureCollection","features":[
        feature(11,[1,2],xy,access="private",foot="official",oneway="yes"),
        feature(12,[1,2],xy,locked="yes",**{"oneway:foot":"yes"}),
        feature(13,[2,3],xy,highway="steps"),
        feature(14,[3,4],xy,highway="residential",construction="residential"),
        feature(15,[5,6],xy,bridge="yes"),
        feature(16,[7,8],xy,ford="yes")]}


class EdgePolicyTest(unittest.TestCase):
    def test_explicit_foot_permission_and_conditional_direction(self):
        for direction in (1,-1):
            a,b=evaluate_segment({"highway":"footway","access":"private","foot":"official"},{},{},direction)
            self.assertEqual(a["state"],"admitted_model")
            self.assertEqual(a,b)
        a,b=evaluate_segment({"highway":"footway","oneway:foot":"yes"},{},{},-1)
        self.assertEqual(a["reason"],"direction_disallowed")
        self.assertEqual(a,b)
        a,b=evaluate_segment({"highway":"footway","foot:conditional":"no @ (Sa)"},{},{},1)
        self.assertEqual(a["state"],"unknown")
        self.assertEqual(a,b)

    def test_shadow_only_removes_admitted_arcs_parallel_stairs_and_grade_crossing(self):
        net=fixture()
        out=audit_edge_policy(net)
        self.assertEqual(out["status"],"provisional_way_only_comparison")
        self.assertIsNone(out["tag_coverage"]["supplied_relevant_node_count"])
        self.assertEqual(out["potential_directions"],12)
        self.assertEqual(out["before"]["graph"]["graph_directed_edges"],9)
        self.assertEqual(out["after"]["graph"]["graph_directed_edges"],6)
        self.assertEqual(out["delta_graph"]["graph_directed_edges"],-3)
        self.assertEqual({(r["way_id"],r["direction"]) for r in out["changed_directions"]},
                         {(12,1),(14,1),(14,-1)})
        coords,ways=walking.way_records(net)
        graph,quality=walking.build_graph(coords,ways,{})
        self.assertEqual(len(graph[1][2]),2)
        self.assertFalse(graph.has_edge(2,5))
        self.assertEqual(quality["weak_components"],2)

    def test_ford_lock_and_construction_node_scope(self):
        for tags,reason in (({"highway":"ford"},"ford_unverified"),({"construction":"footway"},"construction_or_proposed")):
            before,after=evaluate_segment({"highway":"footway"},tags,{},1)
            self.assertEqual(before["state"],"admitted_model")
            self.assertEqual(after["location"],"origin_node")
            self.assertEqual(after["reason"],reason)
        # Existing scan already handles a locked gate even with explicit permission.
        before,after=evaluate_segment({"highway":"footway"},{"locked":"yes","foot":"official"},{},1)
        self.assertEqual(before["state"],"unknown")
        self.assertEqual(before,after)
        out=audit_edge_policy(fixture(),{3:{"highway":"ford"}})
        self.assertEqual(out["tag_coverage"]["supplied_relevant_node_count"],1)
        self.assertTrue(any(r["proposed"]["reason"]=="ford_unverified" for r in out["changed_directions"]))
        self.assertEqual(out["before"]["frozen_graph_quality"]["pbf_nodes_with_relevant_tags"],0)

    def test_raw_hash_fails_closed(self):
        net=fixture()
        raw=b"".join(json.dumps(f).encode()+b"\n" for f in net["features"])
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"network.features";path.write_bytes(raw)
            sha=hashlib.sha256(raw).hexdigest()
            self.assertEqual(audit_verified_layer(path,sha)["source"]["network_sha256"],sha)
            with self.assertRaisesRegex(ValueError,"SHA256"):
                audit_verified_layer(path,"0"*64)

    def test_unknown_node_tags_must_not_appear_to_be_verified(self):
        net=fixture()
        before=audit_edge_policy(net)
        with self.assertRaises(ValueError):
            audit_edge_policy(net,{999:{"barrier":"gate"}})
        after=audit_edge_policy(net,{})
        self.assertEqual(before["before"]["graph"],after["before"]["graph"])
        self.assertNotEqual(before["node_tag_scope"],after["node_tag_scope"])
