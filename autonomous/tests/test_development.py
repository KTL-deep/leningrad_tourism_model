import copy
import unittest

import networkx as nx

from development.protocol import Profile, visit, windows
from development.itinerary import best_trip, compare, fixed_in_incident
from development_workflow import field_plan, digest, select_new
from development_field_review import review


def graph_fixture():
    g = nx.MultiDiGraph()
    x = {"hub":(30.0,60.0),"view":(30.02,60.0),"junction":(30.01,60.01),
         "food":(30.03,60.0),"new":(30.02,60.01)}
    for k, point in x.items():
        g.add_node(k,coordinate=point)
    for u,v,k,s in [("hub","view",1,500),("hub","view",5,2100),("hub","junction",2,300),
                    ("junction","view",3,300),("view","food",4,600),("food","hub",6,500),
                    ("view","new",7,100),("new","hub",8,100)]:
        g.add_edge(u,v,key=k,travel_time_s=s)
    def p(i,hours="24/7",conditional=False):
        return {"id":i,"name":i,"node":i,"xy":x[i],"hours":hours,"conditional":conditional}
    return g,p


class HoursTest(unittest.TestCase):
    def test_supported_and_unknown_hours(self):
        self.assertEqual(windows("Mo-Fr 10:00-17:00; Sa-Su 12:00-16:00","Sa"), [(720,960)])
        self.assertEqual(windows("Mo-Fr 10:00-17:00","Sa"), [])
        for raw in (None,"open","PH off","Fr 18:00-02:00","Mo-Su 09:00-18:00; Sa 12:00-16:00","Su-Mo 10:00-12:00"):
            self.assertIsNone(windows(raw,"Sa"))
        self.assertEqual(visit(600*60,1800,"Sa 11:00-12:00","Sa"),(660*60,690*60,"osm_declared_window"))
        self.assertEqual(visit(690*60,1800,"Sa 11:00-12:00","Sa")[1],720*60)


class ItineraryTest(unittest.TestCase):
    def test_actual_directed_return_and_wait(self):
        g,p=graph_fixture()
        q=best_trip(g,p("hub"),p("view","Sa 11:00-16:00"),[p("food")])
        self.assertEqual(q["status"],"fits_reported_osm_hours")
        self.assertEqual(q["walk_seconds"],1600)
        self.assertEqual(q["waiting_seconds"],3100)
        self.assertEqual(q["legs"][2]["nodes"],["food","hub"])
        g.remove_edge("food","hub",6)
        self.assertEqual(best_trip(g,p("hub"),p("view"),[p("food")])["status"],"no_path")

    def test_control_does_not_attribute_adaptive_routing_to_signs(self):
        g,p=graph_fixture()
        m=compare(g,p("hub"),p("view",None),[p("food")],p("new",None,True),("hub","view",1))
        self.assertEqual(m["S0"]["incident"]["status"],"fixed_route_interrupted")
        self.assertEqual(m["S1"]["incident"],m["simple_adaptive_control"]["incident"])
        self.assertEqual(m["S1"]["incident"]["legs"][0]["nodes"],["hub","junction","view"])
        self.assertEqual(m["S2"]["normal"]["status"],"structural_only_unknown_hours")
        self.assertTrue(m["S2"]["normal"]["uses_hypothetical_service"])
        self.assertGreater(m["S0"]["normal"]["walk_seconds"],m["S2"]["normal"]["walk_seconds"])
        self.assertEqual(len(fixed_in_incident(m["S0"]["normal"],("hub","view",5))["legs"]),3)

    def test_unknown_is_not_claimed_open_and_limit_is_controlling(self):
        g,p=graph_fixture()
        self.assertEqual(best_trip(g,p("hub"),p("view"),[p("food","Sa closed")])["status"],
                         "structural_only_unknown_hours")
        self.assertEqual(best_trip(g,p("hub"),p("view"),[p("food","Mo-Fr 09:00-22:00")])["status"],
                         "does_not_fit_reported_schedule")
        self.assertEqual(best_trip(g,p("hub"),p("view"),[p("food")],Profile(limit_min=80))["status"],
                         "exceeds_budget_even_without_waits")
        self.assertEqual(compare(g,p("hub"),p("view"),[p("food")],None,None)["S3"]["normal"]["status"],
                         "insufficient_inputs")

    def test_explicit_no_site_and_field_observation_binding(self):
        g,p=graph_fixture()
        self.assertEqual(select_new({"packages":[]},g),(None,None))
        r={"schema":"development-trip-v1","passport":{"city":"fixture","preset_anchors":[]},
           "packages":{"S2":{"site":None}},
           "comparison":compare(g,p("hub"),p("view"),[p("food")],None,None)}
        verify=field_plan(r)
        check=next(c for c in verify["checks"] if c["id"]=="S0:normal")
        data={"schema":"development-trip-v1","bound_development_report":digest(r),"observations":[{
              "id":"a","check_id":check["id"],"evidence_ref":"fixture-01","independent_of_model":True,
              "observed_at":"2020-01-01T10:00:00+03:00","route_sha256":check["route_sha256"],
              "same_direction_full_walk":True,"excludes_waiting_and_dwell":True,"walking_seconds":1700}]}
        rows=review(r,data)["checks"]
        self.assertEqual(next(x for x in rows if x["id"]=="S0:normal")["median_residual_seconds"],100)
        bad=copy.deepcopy(data)
        bad["observations"][0]["route_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"bound full route"):
            review(r,bad)
        self.assertTrue(all(x["state"]=="not_observed" for x in review(r)["checks"]))
