import copy
import unittest

import networkx as nx

from development.itinerary import best_trip
from development.operating_conditions import SCHEMA, validate


def source():
    return {"schema":SCHEMA,"scope":"published_for_exact_local_date","service_date":"2026-12-19","places":[{
        "city":"Case","role":"attraction","osm_id":"node/23","source":"https://museum.example/booking",
        "identity_checked":True,"reviewed_on":"2025-01-01","windows":[[600,1020]],
        "session_starts":[660,720],"booking_required":True,
    }]}


class OperatingTest(unittest.TestCase):
    def test_exact_record_rejects_regular_assumptions_and_wrong_day(self):
        for bad in (source() | {"scope":"regular_weekly"},source() | {"service_date":"2026-12-20"}):
            with self.assertRaises(ValueError):
                validate(bad,{"Case"})
        bad=copy.deepcopy(source())
        bad["places"][0]["session_starts"]=[1080]
        with self.assertRaisesRegex(ValueError,"lie in a window"):
            validate(bad,{"Case"})

    def test_booking_required_and_wait_propagate(self):
        g=nx.MultiDiGraph()
        for i in range(3):g.add_node(i,coordinate=(28+i/10,60))
        for a,b,sec in [(0,1,1700),(1,2,500),(2,0,500)]:
            g.add_edge(a,b,key=1,travel_time_s=sec)
        op=validate(source(),{"Case"})[("Case","attraction","node/23")]
        p=best_trip(g,{"node":0},{"id":"node/23","node":1,"dated_conditions":op},
                    [{"id":"node/24","node":2}])
        self.assertEqual(p["status"],"dated_slot_booking_required")
        self.assertEqual(p["schedule_seconds_from_local_midnight"]["start_visit"],660*60)
        self.assertEqual(p["waiting_seconds"],1900)
        self.assertTrue(p["booking_required_not_booked"])
        self.assertTrue(p["operating_window_unknown"])

    def test_select_unblocked_known_option_over_faster_required_booking(self):
        g=nx.MultiDiGraph()
        for i in range(4):g.add_node(i,coordinate=(28+i/10,60))
        for a,b,sec in [(0,1,100),(1,2,100),(2,0,100),(1,3,200),(3,0,200)]:
            g.add_edge(a,b,key=1,travel_time_s=sec)
        stop={"id":"node/23","node":1,"hours":"Sa 10:00-17:00"}
        booked={"id":"node/24","node":2,"dated_conditions":{
            "windows":[(600,1020)],"session_starts":None,"booking_required":True}}
        ordinary={"id":"node/25","node":3,"hours":"Sa 10:00-16:00"}
        p=best_trip(g,{"node":0},stop,[booked,ordinary])
        self.assertEqual(p["meal"]["id"],"node/25")
        self.assertFalse(p["booking_required_not_booked"])
