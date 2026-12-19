"""Independently verify regional output lineage and real source-way/segment geometry."""
import argparse
from collections import defaultdict
import hashlib
import itertools
import json
import math
from pathlib import Path

from pyproj import Geod
from regional_road_extract import CITY_IDS, digest
from regional_road_network import directions, node_blocks, permitted, turn_rules

GEOD=Geod(ellps="WGS84")

def audit(result, derivative):
    r=json.loads(result.read_bytes())
    assert r["status"]=="completed"
    assert digest(derivative)==r["sources"]["derivative_sha256"]
    assert all(v["value"] is None for v in r["observations"].values())
    regional=r["regional_road_network"]
    gates={g["city"]:g for g in regional["gateways"]}
    assert set(gates)==set(CITY_IDS)
    scope=set(itertools.permutations(CITY_IDS,2))
    got=set()
    segments=defaultdict(set)
    feasible=0
    shortest=math.inf
    longest=0
    for p in regional["pairs"]:
        a,b=p["origin"],p["destination"]
        assert (a,b) not in got
        got.add((a,b))
        assert p["origin_gateway_id"]==gates[a]["id"] and p["destination_gateway_id"]==gates[b]["id"]
        if p["status"]!="modeled_physical_path":
            assert p["distance_m"] is None and p["geometry"] is None and not p["way_ids"]
            continue
        gids=p["osm_node_ids"]; wids=p["osm_way_chain"]; xy=p["geometry"]["coordinates"]
        assert len(xy)==len(gids)==len(wids)+1==p["edge_count"]+1
        assert p["way_ids"]==list(dict.fromkeys(wids))
        assert str(gids[0])==gates[a]["id"].split("/")[-1] and str(gids[-1])==gates[b]["id"].split("/")[-1]
        assert xy[0]==gates[a]["coords"] and xy[-1]==gates[b]["coords"]
        xs,ys=zip(*xy)
        _,_,leg=GEOD.inv(xs[:-1],ys[:-1],xs[1:],ys[1:])
        assert abs(sum(math.ceil(m*1000) for m in leg)/1000-p["distance_m"])<0.0001
        assert p["distance_m"]+0.001>=GEOD.inv(*xy[0],*xy[-1])[2]
        for wid,i,j,acoord,bcoord in zip(wids,gids,gids[1:],xy,xy[1:]):
            segments[wid].add((i,j,tuple(acoord),tuple(bcoord)))
        feasible+=1
        shortest=min(shortest,p["distance_m"])
        longest=max(longest,p["distance_m"])
    assert got==scope and len(got)==regional["ordered_pair_count"]==30
    assert feasible==regional["modeled_path_count"]
    idcount=len(segments)
    route_ways=set(segments)
    route_nodes={n for items in segments.values() for a,b,_,_ in items for n in (a,b)}
    turns=[]
    legcount=sum(map(len,segments.values()))
    with derivative.open("rb") as f:
        raw=json.loads(next(f))
        assert raw["city_input_sha256"]==r["sources"]["derivative_city_input_sha256"]
        assert raw["pbf_sha256"]==r["sources"]["pbf_sha256"] and raw["as_of"]==r["as_of"]
        for line in f:
            rec=json.loads(line)
            if not isinstance(rec,list):
                continue
            if rec[0]=="turn":
                turns.append(rec)
                continue
            if rec[0]=="node" and rec[1] in route_nodes:
                assert not node_blocks(rec[4])
            if rec[0]!="way" or rec[1] not in segments:
                continue
            _,wid,tags,row=rec
            truth=set()
            allow=directions(tags)
            for a,b in zip(row,row[1:]):
                i,xx,yy=a; j,xxs,yys=b
                if 1 in allow:
                    truth.add((i,j,(xx,yy),(xxs,yys)))
                if -1 in allow:
                    truth.add((j,i,(xxs,yys),(xx,yy)))
            assert segments.pop(wid)<=truth
    assert not segments
    rules,blocked,_=turn_rules(turns,route_ways)
    assert not blocked
    for p in regional["pairs"]:
        for last,via,nxt,frm,to in zip(p["osm_node_ids"],p["osm_node_ids"][1:],p["osm_node_ids"][2:],
                                       p["osm_way_chain"],p["osm_way_chain"][1:]):
            assert permitted(rules,via,last,frm,nxt,to)
    return {"report_sha256":hashlib.sha256(result.read_bytes()).hexdigest(),"physical_paths":feasible,
            "ordered_pairs":len(got),"verified_source_osm_ways":idcount,"verified_directed_source_segments":legcount,
            "minimum_distance_m":shortest if feasible else None,"maximum_distance_m":longest if feasible else None}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("result",type=Path); p.add_argument("derivative",type=Path)
    a=p.parse_args()
    print(json.dumps(audit(a.result,a.derivative),ensure_ascii=False,sort_keys=True))
