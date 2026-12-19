import copy
import unittest

import networkx as nx

from city_portfolios import candidate_category, candidate_sites, check_input_kind, diagnose, fixed_population, portfolios


def instance():
    graph=nx.DiGraph()
    for i,edge in enumerate([("a","m1"),("b","m1"),("b","m2"),("c","m2"),("u","m1"),("m1","w")]):
        graph.add_edge(*edge,travel_time_s=3 if i<4 else 4)
    landmarks={x:{"food":"no_path","arrival":"within","node_id":x} for x in "abcw"}
    landmarks["c"]["arrival"]="beyond"
    landmarks["u"]={"food":"unknown","arrival":"unknown","node_id":"u"}
    landmarks["z"]={"food":"unknown","arrival":"unknown","node_id":None}
    candidate=[{"id":k,"node_id":k} for k in ("m1","m2")]
    return graph,landmarks,candidate


class PortfolioTests(unittest.TestCase):
    def test_coverage_direction_union_cost_and_fixed_population(self):
        graph,landmarks,sites=instance()
        edges=copy.deepcopy(list(graph.edges(data=True)))
        result=portfolios(graph,landmarks,sites,[],4,3)
        self.assertEqual(result["fixed_landmark_count"],6)
        self.assertEqual(result["food_portfolio_status"],"conditional_packages_available")
        a,b=result["candidate_sites"]
        self.assertEqual(a["newly_reached_known_food_gaps"],["a","b"])
        self.assertEqual(b["newly_reached_known_food_gaps"],["b","c"])
        self.assertEqual(a["unknown_baseline_near_candidate_not_counted"],["u"])
        self.assertNotIn("w",a["newly_reached_known_food_gaps"]) # wrong graph direction
        combo=result["packages"][-1]
        self.assertEqual(combo["site_ids"],["m1","m2"])
        self.assertEqual(combo["sum_individual_food_gains"],4)
        self.assertEqual(combo["union_food_gains"],3)
        self.assertEqual(combo["overlap_duplicate_gain_count"],1)
        self.assertEqual(combo["additional_food_gaps_vs_previous_package"],["c"])
        self.assertEqual(combo["coverage"]["arrival_within"]["delta"],0)
        self.assertEqual(combo["coverage"]["food_within"]["delta"],3)
        self.assertEqual(combo["coverage"]["both_within"]["delta"],2)
        self.assertEqual(combo["coverage"]["food_unknown"]["delta"],0)
        self.assertEqual(edges,list(graph.edges(data=True)))
        self.assertEqual(result["site_policy"]["candidate_count_cap"],None)

    def test_disconnected_gain_prioritizes_verification_before_service(self):
        graph=nx.DiGraph()
        graph.add_edge(12,20,travel_time_s=3)
        landmarks={k:{"node_id":12,"arrival":"no_path","food":"no_path",
                      "attachment_status":"conditional_nearby_node"} for k in ("node/a","way/b")}
        p=portfolios(graph,landmarks,[{"id":"site","node_id":20}],[],10)["packages"][1]
        a=p["affected_population"]
        self.assertEqual(a["landmark_records"],2)
        self.assertEqual(a["unique_walking_graph_nodes"],1)
        self.assertEqual(a["arrival_status_distribution"]["no_path"],2)
        self.assertEqual(a["attachment_status_distribution"],{"conditional_nearby_node":2})
        self.assertEqual(p["coverage"]["food_within"]["delta"],2)
        self.assertEqual(p["coverage"]["both_within"]["delta"],0)
        self.assertEqual(p["decision_status"],"verify_approaches_and_site_before_any_service_rollout")
        self.assertIn("запуск услуги сейчас не рекомендован",p["decision_note"])
        landmarks["node/a"]["arrival"]="within"
        q=portfolios(graph,landmarks,[{"id":"site","node_id":20}],[],10)["packages"][1]
        self.assertEqual(q["coverage"]["both_within"]["delta"],1)
        self.assertEqual(q["decision_status"],"conditional_candidate_independent_site_validation")
        self.assertEqual(q["affected_population"]["arrival_status_distribution"]["within"],1)

    def test_exact_package_can_replace_prior_sites_without_adding_effects(self):
        graph=nx.DiGraph()
        targets = {"A": "12347", "B": "125", "C": "346"}
        for ident, marked in targets.items():
            for node in marked:
                graph.add_edge(node, ident, travel_time_s=5)
        landmarks={k:{"node_id":k,"arrival":"within" if k!="7" else "beyond","food":"no_path"} for k in "1234567"}
        result=portfolios(graph,landmarks,[{"id":k,"node_id":k} for k in targets],[],10,2)
        self.assertEqual(result["site_policy"]["method"],"exact_enumeration")
        p1,p2=result["packages"][1:]
        self.assertEqual(p1["site_ids"],["A"])
        self.assertEqual(p2["site_ids"],["B","C"])
        self.assertEqual(p2["lost_food_gaps_vs_previous_package"],["7"])
        self.assertEqual(p2["additional_food_gaps_vs_previous_package"],["5","6"])
        self.assertEqual(p2["coverage"]["both_within"]["delta"],6)

    def test_link_deficit_measure_and_auditable_localization(self):
        g,landmarks,sites=instance()
        for ident, point in landmarks.items():
            point.update(name=ident,point=[30.0,60.0],attachment_status="conditional_nearby_node")
        result=portfolios(g,landmarks,sites,[],4,2)
        rows, geo=diagnose(landmarks,result,[])
        food=next(r for r in rows if r["id"]=="food_access_gap")
        self.assertEqual(food["baseline_count"],4)
        self.assertEqual(food["affected_osm_ids"],["a","b","c","w"])
        self.assertEqual(food["measure_ids"],["service_1","service_2"])
        self.assertEqual(result["packages"][1]["addresses_diagnosis_ids"],["food_access_gap"])
        arrival=next(r for r in rows if r["id"]=="arrival_access_gap")
        self.assertEqual(arrival["measure_ids"],[])
        self.assertTrue(arrival["verification"]["completion"])
        self.assertEqual(len(geo["features"]),len(landmarks))

    def test_archive_has_caller_pin_and_cannot_be_freshened(self):
        stamp, reference, sha="2026-12-18T21:21:19Z","2026-12-19T00:00:00Z","a"*64
        report={"input_kind":"archived_osm_pbf","as_of":stamp,"cache_identity":"bind",
                "archive_replay":{"reference_as_of_utc":reference,"expected_pbf_sha256":sha,
                                  "implementation_sha256":"impl","cache_identity":"bind","network_io":False},
                "methodology":{"code_sha256":"impl","live_sources":[]},
                "sources":{"pbf":{"sha256":sha,"origin":"local_pbf","source_url":None}},
                "freshness":{"osm_timestamp":stamp,"reference_as_of_utc":reference,
                             "status":"archive_replay","age_at_reference_seconds":9521.0,"live_freshness_checked":False}}
        original=check_input_kind(report,sha,reference,sha)
        self.assertEqual(original["archive_replay"],report["archive_replay"])
        self.assertEqual(original["input_kind"],"archived_osm_pbf")
        with self.assertRaisesRegex(ValueError,"explicit"):
            check_input_kind(report,sha,None,None)
        with self.assertRaisesRegex(ValueError,"reference mismatch"):
            check_input_kind(report,sha,"2026-12-20T00:00:00Z",sha)
        report["archive_replay"]["network_io"]=True
        with self.assertRaisesRegex(ValueError,"local I/O"):
            check_input_kind(report,sha,reference,sha)

    def test_existing_choices_do_not_change_fixed_coverage(self):
        graph,landmarks,sites=instance()
        reports=[dict(id="S1",kind="lower_tagged_stairs",title="same OD",metrics=[],
                      evidence={"origin":1,"destination":2}),
                 dict(id="S2",kind="contingency_route",title="same OD",metrics=[],
                      evidence={"origin":1,"destination":2})]
        nav=portfolios(graph,landmarks,sites,reports,4)["packages"][0]
        self.assertEqual(nav["status"],"route_choices_only")
        self.assertEqual(nav["unique_modeled_pairs_labeled"],1)
        self.assertEqual(nav["same_pair_overlaps"],[{"scenario":"S2","overlapping_modeled_pair_count":1}])
        self.assertTrue(all(v["delta"]==0 for v in nav["coverage"].values()))

    def test_zero_candidate_distinguished_from_zero_gain_and_unknown(self):
        graph,landmarks,sites=instance()
        self.assertEqual(portfolios(graph,landmarks,[],[],4)["food_portfolio_status"],"no_eligible_osm_premises")
        self.assertEqual(portfolios(graph,landmarks,sites,[],2)["food_portfolio_status"],"no_added_known_coverage_at_tested_premises")
        self.assertEqual(portfolios(graph,{"u":landmarks["u"]},sites,[],4)["food_portfolio_status"],"insufficient_comparable_baseline")
        capped=portfolios(graph,landmarks,sites,[],4,1)
        self.assertEqual(len(capped["candidate_sites"]),2)
        self.assertEqual(len(capped["packages"]),2)

    def test_mapped_not_operational_and_conditionally_attached_candidates(self):
        g=nx.DiGraph()
        g.add_node(1,coordinate=(1,1))
        boundary={"type":"Polygon","coordinates":[[[0,0],[2,0],[2,2],[0,2],[0,0]]]}
        def f(ident,point,tags,status="conditional_nearby_node"):
            return {"id":ident,"test_status":status,"geometry":{"type":"Point","coordinates":point},
                    "properties":{"tags":tags}}
        features={"features":[
            f("node/1",[1,1],{"tourism":"museum","name":"Музей"},"mapped_network_node"),
            f("node/2",[1,1],{"tourism":"gallery","name":"Галерея"}),
            f("node/3",[.5,.5],{"tourism":"information","information":"office","name":"Закрыто","access":"private"}),
            f("node/4",[1,1],{"tourism":"museum"}),
            f("node/5",[5,5],{"tourism":"museum","name":"Другой город"}),
        ]}
        def attach(feature):
            return {"node_id":1,"offset_m":0,"status":feature["test_status"]}
        sites,excluded=candidate_sites(features,boundary,attach,g)
        self.assertEqual(len(sites),1)
        self.assertEqual(sites[0]["id"],"node/1")
        self.assertEqual(sites[0]["equivalent_at_same_modeled_node"],[{"id":"node/2","name":"Галерея"}])
        self.assertEqual(sites[0]["operational_state"],"unverified")
        self.assertEqual(excluded,{"ineligible_tag_or_restricted":1,"no_named_place":1,"same_modeled_node":1})
        self.assertIsNone(candidate_category({"tourism":"museum","access:conditional":"yes @ 12:00-14:00"}))

    def test_baseline_status_requires_exact_cutoff_not_rounded(self):
        graph=nx.DiGraph()
        graph.add_edge(1,2,travel_time_s=900.001)
        graph.add_edge(2,3,travel_time_s=900)
        props=[
            {"role":"arrival","node_id":1},
            {"role":"attraction","id":"n/2","name":"Ориентир","node_id":2,"arrival_status":"beyond","food_status":"within"},
            {"role":"food","node_id":3},
        ]
        features=[{"properties":p,"geometry":{"coordinates":[30,60]}} for p in props]
        l,n=fixed_population(graph,features,900)
        self.assertEqual(l["n/2"]["arrival"],"beyond")
        props[1]["arrival_status"]="within"
        with self.assertRaisesRegex(ValueError,"Recomputed baseline differs"):
            fixed_population(graph,features,900)


if __name__=="__main__":
    unittest.main()
