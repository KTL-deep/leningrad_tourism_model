import json
import unittest

from network_diagnostics import analyze_network

class Fixture:
    def __init__(self, rows, reverse=False):
        self.rows=list(reversed(rows)) if reverse else rows
        self.nodes={n:{'coordinate':[28+(ord(n)-97)/100,60]} for a,b,_,_ in rows for n in (a,b)}
    def is_directed(self):
        return True
    def is_multigraph(self):
        return True
    def edges(self, *, keys, data):
        assert keys and data
        return iter(self.rows)

def edge(a,b,k,l,t,highway='footway',**tags):
    return a,b,k,{'length_m':l,'travel_time_s':t,'osm_id':k[0] if isinstance(k,tuple) else k,'segment':0,'tags':dict(tags,highway=highway)}

ROWS=[edge('a','c',1,20,10,'steps'),edge('a','c',2,45,24),
      edge('a','b',3,20,11),edge('b','c',4,24,12),
      edge('c','d',5,1,1,'footway',foot='private'),edge('c','d',6,10,5)]

class Network(unittest.TestCase):
    def run_graph(self, rows=ROWS, **kw):
        return analyze_network(Fixture(rows),pairs=[('a','d'),('d','a')],source_snapshot='fixture',**kw)
    def test_comparison_and_exact_multiedge_removal(self):
        result=self.run_graph()
        forward, reverse=result['routes']
        self.assertEqual(reverse['status'],'unreachable_on_snapshot')
        self.assertEqual([x['key'] for x in forward['baseline']['edges']],[1,6])
        option=forward['lower_tagged_stair_option']
        self.assertEqual([x['key'] for x in option['route']['edges']],[3,4,6])
        self.assertEqual(len(option['route']['geometry']['coordinates']),4)
        self.assertEqual(option['difference'],{'tagged_stair_segments':-1,'tagged_stairs_m':-20,'length_m':24,'travel_time_s':13})
        fragile=result['structural_fragility']
        self.assertEqual(fragile[0]['directed_removal_impacts'][0]['status'],'detour')
        self.assertEqual(fragile[1]['directed_removal_impacts'][0]['status'],'no_directed_detour')
        self.assertIsNone(result['traffic_congestion'])
    def test_ties_order_and_no_fictional_upgrade(self):
        rows=[edge('a','b',7,1,1),edge('a','b',2,1,1),edge('b','c',3,1,1)]
        kwargs=dict(pairs=[('a','c')],source_snapshot='fixture')
        a=analyze_network(Fixture(rows),**kwargs)
        b=analyze_network(Fixture(rows,True),**kwargs)
        self.assertEqual(a,b)
        self.assertEqual(a['routes'][0]['baseline']['edges'][0]['key'],2)
        self.assertIsNone(a['routes'][0]['lower_tagged_stair_option'])
    def test_real_tuple_keys_detour_trace_and_probe_budget(self):
        rows=[edge('a','b',(600,0,1),2,1),edge('a','b',(600,0,-1),4,2),
              edge('b','c',(601,0,1),6,3)]
        kwargs=dict(pairs=[('a','c')],source_snapshot='fixture',
                    max_detour_probes=1,include_detour_geometry=True)
        a=analyze_network(Fixture(rows),**kwargs)
        b=analyze_network(Fixture(rows,True),**kwargs)
        self.assertEqual(a,b)
        self.assertEqual(a['routes'][0]['baseline']['edges'][0]['key'],[600,0,1])
        detour=a['structural_fragility'][0]['directed_removal_impacts'][0]['replacement']
        self.assertEqual(detour['edges'][0]['key'],[600,0,-1])
        self.assertEqual(len(detour['geometry']['coordinates']),3)
        self.assertEqual(a['coverage']['evaluated_detour_probes'],1)
        self.assertTrue(a['coverage']['edge_tests_truncated'])
        self.assertEqual(json.loads(json.dumps(a)),a)

    def test_stair_segmentation_does_not_change_preferred_route(self):
        base=[edge('a','d',1,20,10,'steps'),edge('a','c',2,14,10,'steps'),
              edge('c','d',3,20,15)]
        reduced=[edge('a','b',4,7,5,'steps'),edge('b','c',5,7,5,'steps')]
        query=dict(source_snapshot='fixture',pairs=[('a','d')],max_fragility_edges=0)
        unsplit=analyze_network(Fixture(base),**query)['routes'][0]['lower_tagged_stair_option']
        split=analyze_network(Fixture([base[0],base[2],*reduced]),**query)['routes'][0]['lower_tagged_stair_option']
        for field in ('tagged_stairs_m','length_m','travel_time_s'):
            self.assertEqual(unsplit['route'][field],split['route'][field])
        self.assertEqual(split['route']['tagged_stairs_m'],14)
        self.assertEqual(split['route']['tagged_stair_segments'],2)
        self.assertEqual(split['difference']['tagged_stairs_m'],-6)
        self.assertEqual(split['difference']['tagged_stair_segments'],1)

    def test_unknown_and_invalid(self):
        result=analyze_network(Fixture(ROWS),pairs=[('x','d')],source_snapshot='fixture',max_fragility_edges=0)
        self.assertEqual(result['routes'][0]['status'],'endpoint_not_attached')
        malformed=ROWS+[('a','d',99,{'length_m':1})]
        with self.assertRaises(ValueError):
            self.run_graph(malformed)
    def test_derived_pairs_and_truncation(self):
        r=analyze_network(Fixture(ROWS),[{'role':'arrival','node_id':'a'},
          {'role':'attraction','node_id':'c'},{'role':'food','node_id':'d'}],
          source_snapshot='fixture',max_pairs=1,max_fragility_edges=0)
        self.assertEqual([(x['origin'],x['destination']) for x in r['routes']],[('a','c')])
        self.assertTrue(r['coverage']['pairs_truncated'])
        self.assertTrue(r['coverage']['edge_tests_truncated'])

if __name__=='__main__':
    unittest.main()
