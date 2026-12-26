import copy
import unittest

import networkx as nx

from development.fixed_sample import ABLATIONS, MODES, WINDOW_RELAXATIONS, evaluate_fixed_sample
from development.protocol import Profile


def fixture():
    g = nx.MultiDiGraph()
    for i in range(1,6):
        g.add_node(i,coordinate=(30+i/100,60))
    for a,b,s in [(1,2,100),(2,3,200),(3,1,300),(2,4,50),(4,1,50)]:
        g.add_edge(a,b,travel_time_s=s)

    def p(i,role,hours="24/7",attached=True):
        return {"role":role,"id":f"node/{i}","graph_node_id":i if attached else None,"attached":attached,
                "name":str(i),"xy":[30+i/100,60],"attachment":"conditional_nearby_node","hours_tag":hours}

    def c(i,attached=True):
        return {"id":f"node/1>node/{i}","origin_id":"node/1","destination_id":f"node/{i}",
                "origin_node":1,"destination_node":i if attached else None}
    base = {"city":"fixture","pbf_sha256":"a"*64,"source_run_id":"fixture"}
    context = {"passport":base, "case_registry":{"selected":[c(2),c(5,False)],"selected_count":2,"eligible_count":2},
               "poi_quality":{"rows":[p(1,"arrival"),p(2,"attraction"),p(3,"food"),p(5,"attraction",None,False)]}}
    portfolio = dict(base,packages=[{"kind":"hypothetical_food_service","site_ids":["node/4"]}],
                     candidate_sites=[{"id":"node/4","node_id":4,"mapped_point":[30.04,60]}])
    return context,g,portfolio,Profile()


class FixedSampleTest(unittest.TestCase):
    def test_comparison_keeps_all_ids_and_does_not_count_unknown_time_as_zero(self):
        args = fixture()
        frozen_context=copy.deepcopy(args[0])
        out = evaluate_fixed_sample(*args)
        self.assertEqual(args[0],frozen_context)
        self.assertEqual(out["selected_ids"],["node/1>node/2","node/1>node/5"])
        good,unbound=out["results"]
        base=good["models"]["S0"]
        self.assertEqual(base["status"],"fits_reported_osm_hours")
        self.assertEqual(base["walk_seconds"],600)
        self.assertEqual(base["leg_seconds"],[100,200,300])
        # Ordinary best_trip prefers known hours over faster hypothetical C.
        self.assertEqual(good["models"]["S2"]["meal_id"],"node/3")
        conditional=good["models"]["conditional_site_only_check"]
        self.assertEqual(conditional["meal_id"],"node/4")
        self.assertEqual(conditional["status"],"structural_only_unknown_hours")
        self.assertEqual(conditional["walk_seconds"],200)
        for mode in MODES:
            self.assertEqual(unbound["models"][mode]["status"],"insufficient_inputs")
            self.assertIsNone(unbound["models"][mode]["total_seconds"])
        self.assertEqual(out["summary"]["models"]["S0"]["n_total_seconds_reported"],1)

    def test_all_four_ablation_blocks_and_return_precondition(self):
        args=fixture()
        r=evaluate_fixed_sample(*args)["results"][0]["ablations"]
        self.assertEqual(set(r),set(ABLATIONS))
        for mode in ("unavailable_activity","no_eligible_food"):
            self.assertEqual(r[mode]["status"],"does_not_fit_reported_schedule")
            self.assertIsNone(r[mode]["total_seconds"])
        self.assertEqual(r["no_outbound_connection"]["reason"],"origin_to_attraction")
        self.assertEqual(r["no_return_path"]["reason"],"attraction_to_food_or_food_to_return")
        self.assertEqual(r["no_return_path"]["status"],"no_path")
        # A→B and B→C stay intact in a real directed dead end; the baseline is
        # not a complete trip and an ablation there is not additional evidence.
        args[1].remove_edge(3,1);args[1].remove_edge(4,1)
        bad=evaluate_fixed_sample(*args)["results"][0]
        self.assertEqual(bad["models"]["S0"]["status"],"no_path")
        self.assertTrue(all(v["status"]=="not_applicable" for v in bad["ablations"].values()))

    def test_relaxed_windows_are_not_opening_evidence_and_transport_is_only_lower_bound(self):
        ctx,g,p,profile=fixture()
        ctx["poi_quality"]["rows"][1]["hours_tag"]="Sa off"
        r=evaluate_fixed_sample(ctx,g,p,profile)["results"][0]
        self.assertEqual(r["models"]["S0"]["status"],"does_not_fit_reported_schedule")
        relax=r["window_relaxations"]
        self.assertEqual(set(relax),set(WINDOW_RELAXATIONS))
        self.assertEqual(relax["ignore_activity_hours"]["status"],"fits_assumed_relaxed_window")
        self.assertEqual(relax["ignore_activity_hours"]["attraction_window"],"assumed_open_for_contrast")
        self.assertEqual(relax["ignore_food_hours"]["status"],"does_not_fit_reported_schedule")
        self.assertEqual(relax["transport_only"]["walk_seconds"],600)
        self.assertEqual(relax["transport_only"]["status"],"structural_lower_bound")
        self.assertIsNone(relax["transport_only"]["total_seconds"])

    def test_missing_graph_and_no_candidate_are_distinct(self):
        ctx,g,p,profile=fixture()
        out=evaluate_fixed_sample(ctx,None,p,profile)
        self.assertIsNone(out["food_pool_ids"])
        self.assertEqual(out["summary"]["models"]["S0"]["status_counts"],{"not_computed":2})
        for r in out["results"]:
            self.assertTrue(all(v["total_seconds"] is None for v in r["models"].values()))
        p["packages"]=[]
        r=evaluate_fixed_sample(ctx,g,p,profile)["results"][0]
        self.assertEqual(r["models"]["S0"]["status"],"fits_reported_osm_hours")
        self.assertEqual(r["models"]["S2"]["status"],"not_applicable")

    def test_exact_poi_id_and_source_binding(self):
        ctx,g,p,profile=fixture()
        p["pbf_sha256"]="b"*64
        with self.assertRaisesRegex(ValueError,"Portfolio"):
            evaluate_fixed_sample(ctx,g,p,profile)
        ctx,g,p,profile=fixture()
        ctx["case_registry"]["selected"][0]["destination_node"]=3
        with self.assertRaisesRegex(ValueError,"identity"):
            evaluate_fixed_sample(ctx,g,p,profile)
