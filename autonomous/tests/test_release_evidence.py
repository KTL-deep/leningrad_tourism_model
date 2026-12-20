import copy
from datetime import date
import unittest

from development.protocol import windows
from development.release_evidence import VERSION, baseline, desk_case, measure_gate, read_release, sha
from development.measure_review import review
from development.portfolio_control import evaluate


class ReleaseEvidenceTest(unittest.TestCase):
    def setUp(self):
        def p(x,y):
            return [x,y]
        a,b,c=p(30,60),p(30.01,60),p(30.02,60)
        from development.release_evidence import distance
        lines=[[a,p(30,60.025),b],[b,c],[c,a]]
        seconds=sum(distance(i,j) for line in lines for i,j in zip(line,line[1:]))/1.25
        row={"lines":lines,"walk_seconds":round(seconds,3)}
        self.city={"city":"Fixture","profile":{"start_min":600,"limit_min":240,"weekday":"Sa","meal_min":45,"visit_min":30},
                   "source_date":"2026-12-18T21:21:19Z","anchors":[{"id":"site", "role":"attraction",
                       "name":"Museum", "hours_tag":"Tu-Su 10:00-17:30"}],
                   "cases":{"S0":{"normal":row}}}
        self.record={"city":"Fixture","target_id":"site","identity":"documented_named_venue",
                     "kind":"published_sessions","weekday":"Sa","open_interval_min":[600,1020],
                     "visitor_sessions_min":[660,720,780],"booking":"required",
                     "sources":[{"url":"https://museum.example/info","title":"Museum hours"}],
                     "finding":"structured fixture","role_evidence":"fixture","follow_up":"fixture"}

    def test_strict_release_hash_and_paired_budget_test(self):
        fixture=b'<script id="trip-data" type="application/json">{"cities":[{"city":"Fixture"}]}</script>'
        self.assertEqual(read_release(fixture,sha(fixture))["cities"][0]["city"],"Fixture")
        with self.assertRaisesRegex(ValueError,"Unbound release"):
            read_release(fixture+b"x",sha(fixture))
        b=baseline(self.city,1.25,(120,300))
        self.assertGreater(b["graph_minutes_with_dwell"],b["straight_line_minutes_with_dwell"])
        self.assertTrue(b["cases"][0]["structural_optimism"])
        s=b["fixed_stops_speed_sensitivity"]
        self.assertEqual([x["walking_speed_m_s"] for x in s],[1.0,1.25,1.5])
        self.assertEqual(s[1]["graph_minutes_with_dwell"],b["graph_minutes_with_dwell"])
        self.assertGreater(s[0]["graph_minutes_with_dwell"],s[2]["graph_minutes_with_dwell"])

    def test_booking_not_confirmed_and_mismatched_address_not_promoted(self):
        b=baseline(self.city,1.25)
        o=desk_case(self.city,b,self.record,date(2026,12,20),1.25)["operational"]
        self.assertEqual(o["visit_test"],"published_slot_booking_required")
        self.assertFalse(o["confirmed_available"])
        self.assertEqual(o["candidate_visit_local"],720)
        other=self.record|{"identity":"address_or_branch_not_resolved"}
        with self.assertRaisesRegex(ValueError,"unmatched scheduled site"):
            desk_case(self.city,b,other,date(2026,12,20),1.25)

    def test_disparate_control_is_not_proof_and_scope_checks(self):
        desk={"operational":{"identity_is_open_question":False}}
        gate=measure_gate(desk,{"lines":[[[30,60],[31,60]]],"status":"one"},{"status":"two"},{"id":"node/23"})
        self.assertFalse(gate["wayfinding"]["increment_over_generic_replanning_proven"])
        result={"schema":VERSION,"report_sha256":"a"*64,"cities":[{"city":"Fixture","implementation_gates":gate}]}
        self.assertFalse(review(result)["approval_or_source_authenticity_asserted"])
        finding={"city":"Fixture","measure":"new_food_service","criterion":"permission_and_use",
                 "status":"blocking_conflict","source_ref":"https://authority.example/record",
                 "source_type":"competent_authority_record","independent_of_model":True,
                 "checked_on":"2025-01-01","object_or_geometry_ref":"site:node/999"}
        bundle={"schema":VERSION,"bound_report":"a"*64,"findings":[finding]}
        with self.assertRaisesRegex(ValueError,"exact checked"):
            review(result,bundle)
        finding["object_or_geometry_ref"]="site:node/23"
        self.assertEqual(review(result,bundle)["measures"][1]["state"],"excluded_blocking_conflict")

    def test_explicit_closed_day_doesnt_invalidate_other_days(self):
        self.assertEqual(windows("Tu-Su 10:00-18:00; Mo off","Sa"),[(600,1080)])
        self.assertEqual(windows("Tu-Su 10:00-18:00; Mo off","Mo"),[])
        self.assertIsNone(windows("Mo-Su 10:00-18:00; PH off","Sa"))

    def test_portfolio_independent_top_k_union_can_lose(self):
        sites=[("A",["1","2","3"]),("B",["1","2","4"]),("C",["5","6"])]
        doc={"schema_version":1,"city":"Fixture","source_run_id":"fixture",
             "map":{"features":[{"properties":{"id":i,"baseline_food":"beyond","baseline_arrival":"within"}}
                                for i in ("1","2","3","4","5","6")]},
             "candidate_sites":[{"id":i,"newly_reached_known_food_gaps":g,
                 "single_site_coverage":{"food_within":{"delta":len(g)},"both_within":{"delta":len(g)}}}
                                for i,g in sites],
             "packages":[{"kind":"hypothetical_food_service","id":"p2","site_ids":["A","C"],
                 "newly_reached_known_food_gaps":["1","2","3","5","6"],
                 "coverage":{"both_within":{"delta":5},"food_within":{"delta":5}}}]}
        res=evaluate(doc)["packages"][0]
        self.assertEqual(res["independent_ranking"]["site_ids"],["A","B"])
        self.assertEqual(res["joint_minus_independent_both"],1)
        bad=copy.deepcopy(doc)
        bad["packages"][0]["coverage"]["food_within"]["delta"]=6
        with self.assertRaisesRegex(ValueError,"overlap/coverage"):
            evaluate(bad)
