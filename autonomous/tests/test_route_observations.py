import unittest
from datetime import datetime, timezone
from verify_route_observations import compare

REPORT={'schema_version':3,'stage':'spatial_city_assessment','source_run_id':'fixture',
        'city_development':{'scenarios':[{'id':'S1','metrics':[{'id':'travel_time_s','before':100}],
            'map':{'features':[{'geometry':{'type':'LineString','coordinates':[[30,59],[30.1,59.1]]},
                               'properties':{'role':'corridor'}}]}}]}}
SHA='a'*64

class Field(unittest.TestCase):
    def test_absence_remains_unknown(self):
        d=compare(REPORT,SHA)
        self.assertEqual(d['mode'],'unknown_no_observations')
        self.assertIsNone(d['routes'][0]['median_residual_seconds'])
        self.assertIsNone(d['calibration'])

    def test_matching_direction_duration_and_source(self):
        digest=compare(REPORT,SHA)['routes'][0]['route_sha256']
        observation={'id':'independent-1','scenario_id':'S1','route':'baseline','route_sha256':digest,
           'measurement_type':'independent_timed_full_walk','evidence_ref':'fixture field log',
           'direction_matches':True,'full_route_matches':True,'observed_at':'2024-12-19T13:00:00Z',
           'moving_seconds':123.5}
        args={'schema_version':1,'source_run_id':'fixture','report_sha256':SHA, 'observations':[observation]}
        measured=compare(REPORT,SHA,args,now=datetime(2024,12,19,14,tzinfo=timezone.utc))
        self.assertEqual(measured['routes'][0]['median_residual_seconds'],23.5)
        for key,value in [('direction_matches',False),('observed_at','2024-12-20T13:00:00Z'),('route_sha256','bad')]:
            with self.assertRaises(ValueError):
                compare(REPORT,SHA,dict(args,observations=[dict(observation,**{key:value})]),
                        now=datetime(2024,12,19,14,tzinfo=timezone.utc))
