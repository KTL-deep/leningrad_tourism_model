"""Directed network diagnostics from one verified, already-built graph.

No routing service, AI, GIS downloads or assumptions about actual traffic.
Requires the NetworkX MultiDiGraph protocol, not an import of NetworkX.
"""
from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count
from math import isfinite, fsum
from collections.abc import Mapping


def _id(v):
    if isinstance(v, bool) or not isinstance(v, (int,str)):
        raise ValueError('Graph node IDs and edge keys must be integers or strings')
    return type(v).__name__, v


def _edge_id(v):
    if isinstance(v,tuple):
        if len(v)!=3 or any(isinstance(x,bool) or not isinstance(x,(int,str)) for x in v):
            raise ValueError('Compound edge keys must be (way, segment, direction) scalars')
        return 'tuple',tuple(map(_id,v))
    return _id(v)


def _json_edge_key(key):
    # JSON arrays round-trip the exact OSM identity components, preserving
    # directions and parallel keys; retain the raw tuple for graph operations.
    return list(key) if isinstance(key,tuple) else key


def _scalar(v, name):
    if not isinstance(v,(int,float)) or isinstance(v,bool) or not isfinite(v) or v<0:
        raise ValueError(f'Invalid or missing {name}; do not route on ambiguous weights')
    return float(v)


@dataclass(frozen=True)
class Edge:
    source: object
    target: object
    key: object
    length: float
    time: float
    stairs: bool
    osm_id: object
    segment: object

    @property
    def identity(self):
        return self.source,self.target,self.key

    def trace(self):
        return dict(source=self.source,target=self.target,key=_json_edge_key(self.key),
                    osm_id=self.osm_id,segment=self.segment,length_m=self.length,
                    travel_time_s=self.time,tagged_stairs=self.stairs)


def _adjacent(graph):
    if not graph.is_directed() or not graph.is_multigraph():
        raise ValueError('A verified directed MultiDiGraph is required')
    outgoing=defaultdict(list)
    nodes=set(graph.nodes)
    for n in nodes:
        _id(n)
    excluded=0
    for u,v,k,data in graph.edges(keys=True,data=True):
        _edge_id(k)
        tags=data.get('tags')
        if tags is None:
            tags={}
        if not isinstance(tags,Mapping):
            raise ValueError('Invalid OSM tags')
        def tag(key):
            return tags.get(key,data.get(key))
        if (tag('foot') in ('no','private') or tag('access') in ('no','private') and
              tag('foot') not in ('yes','designated','permissive') or
              tag('construction')=='yes' or tag('highway')=='construction'):
            excluded+=1
            continue
        outgoing[u].append(Edge(u,v,k,_scalar(data.get('length_m'),'length_m'),
                                _scalar(data.get('travel_time_s'),'travel_time_s'),
                                tag('highway')=='steps',data.get('osm_id'),data.get('segment')))
    for lst in outgoing.values():
        lst.sort(key=lambda e:(_id(e.target),_edge_id(e.key)))
    return nodes,outgoing,excluded


def _shortest(outgoing, origin, destination, *, fewer_stairs=False, omit=None):
    """Use a nonnegative lexicographic cost and canonical adjacency tie order."""
    sequence=count()
    zero=(0,0.,0.,0)
    queue=[(zero,next(sequence),origin)]
    best={origin:zero}
    previous={}
    while queue:
        cost,_,u=heappop(queue)
        if best[u]!=cost:
            continue
        if u==destination:
            path=[]
            while u!=origin:
                e=previous[u]
                path.append(e)
                u=e.source
            return list(reversed(path))
        for e in outgoing.get(u,()):
            if e.identity==omit:
                continue
            weight=(e.length if e.stairs else 0.,e.length,e.time,1) if fewer_stairs else (0,e.time,e.length,1)
            candidate=tuple(x+y for x,y in zip(cost,weight))
            if e.target not in best or candidate<best[e.target]:
                best[e.target]=candidate
                previous[e.target]=e
                heappush(queue,(candidate,next(sequence),e.target))
    return None


def _summary(path, trace=True):
    if path is None:
        return None
    d=dict(tagged_stair_segments=sum(e.stairs for e in path),
           tagged_stairs_m=round(fsum(e.length for e in path if e.stairs),3),
           length_m=round(fsum(e.length for e in path),3),
           travel_time_s=round(fsum(e.time for e in path),3))
    if trace:
        d['edges']=[e.trace() for e in path]
    return d


def _geometry(graph,path):
    points=[]
    for node in [path[0].source,*[e.target for e in path]]:
        try:
            p=graph.nodes[node].get('coordinate')
        except (KeyError,TypeError):
            return None
        if not isinstance(p,(tuple,list)) or len(p)<2 or any(
           not isinstance(x,(int,float)) or isinstance(x,bool) or not isfinite(x) for x in p[:2]):
            return None
        if abs(p[0])>180 or abs(p[1])>90:
            return None
        points.append([p[0],p[1]])
    return {'type':'LineString','coordinates':points}


def _difference(base, alt):
    return {'tagged_stair_segments':alt['tagged_stair_segments']-base['tagged_stair_segments'],
            'tagged_stairs_m':round(alt['tagged_stairs_m']-base['tagged_stairs_m'],3),
            'length_m':round(alt['length_m']-base['length_m'],3),
            'travel_time_s':round(alt['travel_time_s']-base['travel_time_s'],3)}


def _pairs(records,limit):
    found={}
    for rec in records:
        if not isinstance(rec,Mapping):
            raise ValueError('Attached places must be mappings with role and node_id')
        role=rec.get('role')
        node=rec.get('node_id')
        if role in ('arrival','attraction','service','food') and node is not None:
            _id(node)
            found.setdefault(role,set()).add(node)
    start=sorted(found.get('arrival',()),key=_id)
    attractions=sorted(found.get('attraction',()),key=_id)
    services=sorted(found.get('service',set())|found.get('food',set()),key=_id)
    generated=[]
    seen=set()
    # Bound materialization separately from path execution, including a one-row
    # lookahead so a caller can distinguish complete coverage from truncation.
    for origins,targets in ((start,attractions),(attractions,services)):
        for a in origins:
            for b in targets:
                if a!=b and (a,b) not in seen:
                    seen.add((a,b))
                    generated.append((a,b))
                    if len(generated)>limit:
                        return generated
    return generated


def analyze_network(graph, records=(), *, pairs=None, source_snapshot, max_pairs=24, max_fragility_edges=16, max_detour_probes=48, include_detour_geometry=False):
    """Compare same-endpoint paths and one-edge failures on the same OSM snapshot.

    Explicit pairs take precedence. Otherwise use arrival→attraction then
    attraction→service directed pairs from records whose node_id is attached.
    """
    if not isinstance(source_snapshot,str) or not source_snapshot.strip():
        raise ValueError('Network snapshot identifier is required')
    if not isinstance(max_pairs,int) or max_pairs<1 or not isinstance(max_fragility_edges,int) or max_fragility_edges<0:
        raise ValueError('Invalid pair/edge limits')
    if not isinstance(max_detour_probes,int) or max_detour_probes<0:
        raise ValueError('Invalid detour probe limit')
    nodes,outgoing,excluded=_adjacent(graph)
    candidates=list(pairs) if pairs is not None else _pairs(records,max_pairs)
    identities=set()
    for pair in candidates:
        if not isinstance(pair,(tuple,list)) or len(pair)!=2:
            raise ValueError('Pairs must have an origin and destination')
        a,b=pair
        _id(a)
        _id(b)
        if a==b:
            raise ValueError('Do not compare identical route endpoints')
        identities.add((a,b))
    candidates=sorted(identities,key=lambda p:(_id(p[0]),_id(p[1]))) if pairs is not None else candidates
    routes=[]
    supports=defaultdict(list)
    for a,b in candidates[:max_pairs]:
        route={'origin':a,'destination':b,'baseline':None,'lower_tagged_stair_option':None,
               'actual_physical_access':None}
        routes.append(route)
        if a not in nodes or b not in nodes:
            route['status']='endpoint_not_attached'
            continue
        path=_shortest(outgoing,a,b)
        if path is None:
            route['status']='unreachable_on_snapshot'
            continue
        route['status']='modeled_on_snapshot'
        route['baseline']=base=_summary(path)
        base['geometry']=_geometry(graph,path)
        # When baseline has no tagged stairs there is no useful stair scenario.
        alt=_shortest(outgoing,a,b,fewer_stairs=True) if base['tagged_stairs_m']>0 else None
        if alt is not None:
            summary=_summary(alt)
            if summary['tagged_stairs_m']<base['tagged_stairs_m']:
                summary['geometry']=_geometry(graph,alt)
                route['lower_tagged_stair_option']={'route':summary,'difference':_difference(base,summary),
                    'interpretation':'Меньше метров на участках с тегом steps. Безбарьерность не проверялась.'}
        for e in path:
            supports[e].append(route)

    ordered=sorted(supports,key=lambda e:(-len(supports[e]),_id(e.source),_id(e.target),_edge_id(e.key)))
    fragile=[]
    probes=0
    possible_probes=sum(len(supports[e]) for e in ordered[:max_fragility_edges])
    for e in ordered[:max_fragility_edges]:
        impacts=[]
        for r in supports[e]:
            if probes>=max_detour_probes:
                break
            probes+=1
            replacement=_shortest(outgoing,r['origin'],r['destination'],omit=e.identity)
            path=_summary(replacement,trace=include_detour_geometry)
            if path is not None and include_detour_geometry:
                path['geometry']=_geometry(graph,replacement)
            impacts.append({'origin':r['origin'],'destination':r['destination'],
                            'status':'detour' if path is not None else 'no_directed_detour',
                            'replacement':path,'difference':_difference(r['baseline'],path) if path is not None else None})
        if impacts:
            fragile.append({'edge':e.trace(),'supported_baseline_pairs':len(supports[e]),
                            'evaluated_support_pairs':len(impacts),'directed_removal_impacts':impacts})

    return {'source_snapshot':source_snapshot,'routes':routes,'structural_fragility':fragile,
            'coverage':{'candidate_pairs_at_least':len(candidates),'evaluated_pairs':len(routes),
                        'pairs_truncated':len(candidates)>max_pairs,'candidate_baseline_edges':len(ordered),
                        'edge_tests_truncated':len(ordered)>max_fragility_edges or probes<possible_probes,
                        'evaluated_detour_probes':probes,'detour_probe_limit':max_detour_probes,'explicitly_restricted_edges_excluded':excluded},
            'traffic_congestion':None,'traffic_congestion_reason':'Нет наблюдений интенсивности движения и скоростей.',
            'actual_visitation':None,'actual_visitation_reason':'Нет сопоставимого потока наблюдений посещаемости.',
            'limitations':['Одно направленное ребро исключается только для теста связности, не как фактическое закрытие.',
                           'Поддержанные пары относятся к анализируемым маршрутам, а не ко всем поездкам жителей.',
                           'Время взято из весов графа; покрытие, уклон, доступность и фактическую скорость не проверяли.']}
