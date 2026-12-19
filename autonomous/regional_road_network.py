"""Model directional physical road connectivity of the six verified city scopes."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from heapq import heappop, heappush
import json
import math
from pathlib import Path
import tempfile

from pyproj import Geod
from shapely import contains_xy

from regional_road_extract import CITY_IDS, FORMAT, MAJOR, MODE_KEYS, canonical, clip_bounds, digest, inside, verified_reports

MODEL = "nw-regional-passenger-car-conservative-v1"
GEOD = Geod(ellps="WGS84")
SNAP_LIMIT_M = 1200
PROXY_ROAD_CLASSES=frozenset({"trunk","primary","secondary","tertiary","unclassified","residential","living_street"})
NOT_BLOCKING = {"no", "entrance", "kerb", "cattle_grid", "toll_booth", "border_control_disabled"}
CONTROLLED = {"gate", "lift_gate", "swing_gate"}
PASS_ACCESS = {"yes","designated","permissive","official"}
ONEWAY = {"yes":1, "true":1, "1":1, "-1":-1, "reverse":-1,"no":0,"false":0,"0":0}
MODE_TURNS = (":motorcar",":motor_vehicle",":vehicle","")
EXCLUDED_SERVICE = {"parking_aisle","driveway","drive-through","emergency_access"}

def _denial(t, direction=None):
    if any("conditional" in k.split(":") and k.split(":")[0] in (*MODE_KEYS,"oneway") for k in t):
        return True
    for mode in MODE_KEYS:
        value=t.get(f"{mode}:{direction}") if direction else None
        if value is None:
            value=t.get(mode)
        if value is not None:
            return value not in PASS_ACCESS
    return False

def directions(t):
    if (t.get("highway") not in MAJOR or t.get("area")=="yes" or t.get("route")=="ferry"
            or t.get("construction") not in (None,"no") or t.get("ford") not in (None,"no")
            or t.get("smoothness") in {"very_bad","horrible","very_horrible","impassable"}
            or t.get("impassable") not in (None,"no") or t.get("winter_road") not in (None,"no")
            or t.get("ice_road") not in (None,"no")
            or (t.get("highway")=="service" and t.get("service") in EXCLUDED_SERVICE)):
        return ()
    default = "yes" if t.get("highway")=="motorway" or t.get("junction")=="roundabout" else "no"
    if t.get("highway")=="motorway_link" or t.get("junction")=="circular":
        default=None  # Direction is ambiguous without a tag on these connectors.
    value=next((t[k] for k in ("oneway:motorcar","oneway:motor_vehicle","oneway:vehicle","oneway") if k in t),default)
    if value not in ONEWAY:
        return ()
    flow=ONEWAY[value]
    return tuple(
        d for d,label in ((1,"forward"),(-1,"backward"))
        if flow in (0,d) and not _denial(t,label)
    )

def node_blocks(t):
    if (t.get("ford") not in (None,"no") or t.get("highway")=="ford" or t.get("locked")=="yes"
            or any(_denial(t,d) for d in ("forward","backward"))):
        return True
    b=t.get("barrier")
    if b is None or b in NOT_BLOCKING:
        return False
    if b in CONTROLLED:
        return not any(t.get(key) in PASS_ACCESS for key in MODE_KEYS)
    return True  # Includes border checkpoints; do not model an operational border crossing.

def turn_rules(rows,way_ids):
    rules=defaultdict(list)
    blocked=set()
    stats=Counter()
    for _kind,rid,t,members in rows:
        mode=t.get("type","").split(":",1)[-1]
        exception={s.strip() for s in t.get("except","").replace(",",";").split(";")}
        if exception.intersection({"motorcar","motor_vehicle","vehicle"}):
            continue
        all_from={ref for typ,ref,role in members if role=="from" and typ=="w"}
        used=all_from & way_ids
        if not used:
            continue
        kind=next((t["restriction"+m] for m in MODE_TURNS if "restriction"+m in t),None)
        conditional=any("restriction"+m+":conditional" in t for m in MODE_TURNS)
        if kind is None and not conditional and "restriction" not in t and mode=="restriction":
            # A relation with no recognized applicable key cannot establish positive permission.
            # This also excludes some roads with only other-mode tags, conservatively.
            blocked.update(used)
            stats["unsupported_restrictions_conservative_exclusion"]+=1
            continue
        via=[(typ,ref) for typ,ref,role in members if role=="via"]
        to={ref for typ,ref,role in members if role=="to" and typ=="w"}
        can_use=(not conditional and kind is not None and kind.startswith(("no_","only_"))
                 and len(via)==1 and via[0][0]=="n" and bool(to))
        if not can_use:
            blocked.update(used)
            stats["unsupported_restrictions_conservative_exclusion"]+=1
            continue
        for frm in sorted(used):
            rules[(via[0][1],frm)].append((kind,frozenset(to),rid))
        stats["via_node_restrictions_loaded"]+=1
    stats["from_ways_excluded_for_uncertain_turns"]=len(blocked)
    return dict(rules),blocked,dict(stats)

def permitted(rules,node,prev,frm,next_node,to):
    for kind, allowed, _rid in rules.get((node,frm),()):
        if kind.startswith("only_"):
            if to not in allowed or (kind=="only_u_turn" and frm==to and next_node!=prev):
                return False
        elif to in allowed:
            if kind!="no_u_turn" or frm!=to or next_node==prev:
                return False
    return True

def read_graph(path,city_reports):
    reports,(stamp,pbf_sha,city_code,region)=verified_reports(city_reports)
    bounds=clip_bounds(reports)
    nodes={}
    links=defaultdict(list)
    attrs={}
    barrier=set()
    hub=defaultdict(list)
    turns=[]
    observed=Counter()
    stats=Counter()
    with path.open("rb") as f:
        first=f.readline(100_000)
        head=json.loads(first)
        if not (head["kind"]=="header" and head["format"]==FORMAT and list(bounds)==head["clip_bbox_wsen"]
          and head["as_of"]==stamp and head["pbf_sha256"]==pbf_sha and head["region_id"]==region
          and head["city_methodology_sha256"]==city_code
          and head["city_input_sha256"]=={k:r["report_sha256"] for k,r in reports.items()}):
            raise ValueError("road derivative and frozen reports do not match")
        complete=None
        for line in f:
            if len(line)>5_000_000 or complete is not None:
                raise ValueError("oversized or trailing derivative line")
            row=json.loads(line)
            if isinstance(row,dict):
                if row.get("kind")!="complete":
                    raise ValueError("unknown derivative record")
                complete=row
                continue
            key=row[0]
            if key=="node":
                _,nid,_x,_y,t=row
                observed["tagged_nodes"]+=1
                if node_blocks(t):
                    barrier.add(nid)
            elif key=="hub":
                _,city,nid,lon,lat,name,cls=row
                hub[city].append((0 if cls=="bus_station" else 1,nid,name,cls,(lon,lat)))
                observed["named_hub_nodes"]+=1
            elif key=="turn":
                turns.append(row)
                observed["raw_turn_relations"]+=1
            elif key=="way":
                _,wid,t,points=row
                observed["observed_ways"]+=1
                flow=directions(t)
                if not flow:
                    stats["excluded_ways_by_road_or_access_or_direction"]+=1
                    continue
                attrs[wid]={k:t[k] for k in ("highway","name","ref","junction") if k in t}
                # Geodetic distances vectorized per OSM way; use mm ceilings to preserve a lower bound against chords.
                x=[p[1] for p in points]
                y=[p[2] for p in points]
                _,_,dist=GEOD.inv(x[:-1],y[:-1],x[1:],y[1:])
                for a,b,meters in zip(points,points[1:],dist):
                    aid,ax,ay=a
                    bid,bx,by=b
                    if aid in barrier or bid in barrier:
                        stats["excluded_arc_segments_at_barrier"]+=1
                        continue
                    if aid==bid or not meters>0 or not (inside(ax,ay,bounds) and inside(bx,by,bounds)):
                        continue
                    m=math.ceil(meters*1000)
                    if aid in nodes and nodes[aid]!=(ax,ay) or bid in nodes and nodes[bid]!=(bx,by):
                        raise ValueError("inconsistent locations of shared OSM road nodes")
                    nodes[aid]=(ax,ay)
                    nodes[bid]=(bx,by)
                    for d in flow:
                        i,j=(aid,bid) if d==1 else (bid,aid)
                        links[i].append((j,wid,m))
            else:
                raise ValueError("unknown derivative line")
        if complete is None or observed!={k:v for k,v in complete["counts"].items() if k!="rejected_missing_way_coordinates"}:
            raise ValueError("regional road derivative incomplete or count mismatch")
    rules,blocked,turn_counts=turn_rules(turns,set(attrs))
    used=Counter()
    incoming=defaultdict(set)
    for n,arcs in links.items():
        filtered=sorted(set(e for e in arcs if e[1] not in blocked))
        links[n]=filtered
        for endpoint,wid,_ in filtered:
            used[wid]+=1
            incoming[endpoint].add(n)
    stats.update({"directed_edges":sum(used.values()),"retained_road_ways":len(used),
                  "road_nodes":len(set(incoming)|{k for k in links if links[k]}),
                  "blocking_road_nodes_in_extent":len(barrier)})
    if stats["directed_edges"]<=0:
        raise ValueError("empty physical road graph")
    return reports,head,dict(links),nodes,attrs,hub,dict(stats)|turn_counts,rules,incoming,complete["counts"]

def gateway(city,r,options,links,nodes,attrs,incoming):
    noun=r["name"]
    g=r["geometry"]
    if options:
        center=g.representative_point()
        # Prefer observed road passenger station; ties choose the nearest to the city contour's representative point.
        q=min(options,key=lambda o:(o[0],GEOD.inv(center.x,center.y,*o[4])[2],o[1]))
        _,hub_id,hub_name,hub_kind,hub_xy=q
    else:
        center=g.representative_point()
        hub_id=None
        hub_name=f"Геометрическая опорная точка контура: {noun}"
        hub_kind="city_outline_reference"
        hub_xy=(center.x,center.y)
    hx,hy=hub_xy
    candidates=[]
    for n,xy in nodes.items():
        x,y=xy
        if not(x-0.045<=hx<=x+0.045 and y-0.015<=hy<=y+0.015):
            continue
        if not (links.get(n) and incoming.get(n) and len(incoming[n] | {e[0] for e in links[n]})>=2):
            continue
        roads={wid for neighbor,wid,_ in links[n] if attrs[wid]["highway"] in PROXY_ROAD_CLASSES
               and any(v==n and w==wid for v,w,_ in links.get(neighbor,()))}
        if not roads or not contains_xy(g,x,y):
            continue
        d=GEOD.inv(hx,hy,x,y)[2]
        if d<=SNAP_LIMIT_M:
            candidates.append((d,n,sorted(roads)))
    result={"city":city,"city_name":noun,"source_hub":{
            "id":f"node/{hub_id}" if hub_id is not None else None,"name":hub_name,"kind":hub_kind,"coords":hub_xy}}
    if not candidates:
        return result|{"id":None,"kind":"no_verified_road_proxy","label":None,"coords":None,
                       "reference_way_ids":[],"reciprocal_public_way_ids":[],"snap_distance_m":None,
                       "candidate_count":0,"reason":"no_eligible_reciprocal_public_road_proxy_within_snap_limit"}
    dist,n,reciprocal=min(candidates)
    road_ids=sorted({e[1] for e in links[n]})
    named=sorted({attrs[w].get("name") or attrs[w].get("ref") for w in road_ids if attrs[w].get("name") or attrs[w].get("ref")})
    return result|{"id":f"node/{n}","kind":"road_junction_proxy",
                   "label":f"{noun}: дорожный узел около «{hub_name}»",
                   "coords":nodes[n],"reference_way_ids":road_ids,"reciprocal_public_way_ids":reciprocal,
                   "candidate_count":len(candidates),"road_labels":named,"snap_distance_m":round(dist,3),"reason":None}

def search(links,rules,origin,targets):
    relevant={k[0] for k in rules}
    start=(origin,0,0)
    todo=[(0,start)]
    best={start:0}
    prev={}
    found={}
    while todo:
        d,state=heappop(todo)
        if best[state]!=d:
            continue
        u,w,last=state
        if u in targets and u not in found:
            found[u]=(d,state)
            if len(found)==len(targets):
                break
        for v,wid,cost in links.get(u,()):
            if u in relevant and not permitted(rules,u,last,w,v,wid):
                continue
            next_state=(v,wid,u) if v in relevant else (v,0,0)
            nd=d+cost
            if nd<best.get(next_state,float("inf")):
                best[next_state]=nd
                prev[next_state]=(state,wid,cost)
                heappush(todo,(nd,next_state))
    result={}
    for target,(distance,state) in found.items():
        traces=[]
        while state!=start:
            prior,wid,cost=prev[state]
            traces.append((prior[0],state[0],wid,cost))
            state=prior
        result[target]=(distance,traces[::-1])
    return result

def route_rows(gates,graph,nodes,rules,progress):
    records=[]
    ids={g["city"]:int(g["id"].partition("/")[2]) if g["id"] else None for g in gates}
    known={n for n in ids.values() if n is not None}
    if len(known)!=sum(n is not None for n in ids.values()):
        raise ValueError("distinct city scopes share a gateway node")
    for a in gates:
        ai=ids[a["city"]]
        found={}
        if ai is not None:
            progress("route_origin:"+a["city"])
            found=search(graph,rules,ai,known-{ai})
        for b in gates:
            if a["city"]==b["city"]:
                continue
            bi=ids[b["city"]]
            r={"origin":a["city"],"destination":b["city"],"origin_name":a["city_name"],"destination_name":b["city_name"],
               "origin_gateway_id":a["id"],"destination_gateway_id":b["id"],"distance_m":None,
               "way_ids":[],"osm_node_ids":[],"osm_way_chain":[],"geometry":None,"edge_count":None}
            if ai is None or bi is None:
                records.append(r|{"status":"unknown_gateway","reason":"at_least_one_city_has_no_defined_proxy"})
                continue
            if bi not in found:
                records.append(r|{"status":"no_path_in_model","reason":"no_directed_path_under_spatial_and_access_rules"})
                continue
            mm,trace=found[bi]
            points=[ai]+[e[1] for e in trace]
            way_chain=[e[2] for e in trace]
            coordinates=[nodes[k] for k in points]
            chord=GEOD.inv(*coordinates[0],*coordinates[-1])[2]
            if len(points)<2 or trace[0][0]!=ai or points[-1]!=bi or mm/1000+0.01<chord:
                raise ValueError("route trace inconsistent with selected gateway topology")
            records.append(r|{"status":"modeled_physical_path","reason":None,"distance_m":mm/1000,
                 "way_ids":list(dict.fromkeys(way_chain)),"osm_node_ids":points,"osm_way_chain":way_chain,
                 "geometry":{"type":"LineString","coordinates":coordinates},"edge_count":len(trace)})
    return records

def run(city_dir,derivative,expected_sha=None,progress=lambda _t:None,*,extraction_city_dir=None,
        snapshot_mode="dated_snapshot"):
    if snapshot_mode not in {"archive","dated_snapshot"} or (extraction_city_dir is not None and snapshot_mode!="archive"):
        raise ValueError("archive profile required to bind a derivative extracted from a different report set")
    extraction_city_dir=extraction_city_dir or city_dir
    snap=digest(derivative)
    own=digest(Path(__file__))
    extract_code=digest(Path(__file__).with_name("regional_road_extract.py"))
    if expected_sha is not None and snap!=expected_sha:
        raise ValueError("road derivative hash differs from supplied evidence")
    progress("read_and_validate_regional_derivative")
    source_cities,head,graph,nodes,attrs,hub,counts,rules,incoming,extract_counts=read_graph(derivative,extraction_city_dir)
    cities,(stamp,pbf_sha,city_code,region)=verified_reports(city_dir)
    if (stamp,pbf_sha,region)!=(head["as_of"],head["pbf_sha256"],head["region_id"]):
        raise ValueError("archive reports do not share the verified geographic source")
    for key in CITY_IDS:
        a,b=source_cities[key],cities[key]
        if (a["relation_id"]!=b["relation_id"] or a["name"]!=b["name"] or not a["geometry"].equals(b["geometry"])):
            raise ValueError(f"archive city scope differs from the derivative: {key}")
    gates=[gateway(key,cities[key],hub[key],graph,nodes,attrs,incoming) for key in CITY_IDS]
    pairs=route_rows(gates,graph,nodes,rules,progress)
    count=sum(p["status"]=="modeled_physical_path" for p in pairs)
    if (digest(derivative)!=snap or digest(Path(__file__))!=own
        or digest(Path(__file__).with_name("regional_road_extract.py"))!=extract_code):
        raise ValueError("model or input changed during computation")
    return {"schema_version":1,"status":"completed","as_of":head["as_of"],"snapshot_mode":snapshot_mode,
      "sources":{"source_name":"OpenStreetMap / Geofabrik","pbf_sha256":head["pbf_sha256"],
                 "pbf_bytes":head["source_bytes"],"derivative_sha256":snap,
                 "city_input_sha256":{k:r["report_sha256"] for k,r in cities.items()},
                 "derivative_city_input_sha256":head["city_input_sha256"],
                 "license":"ODbL","attribution":"© OpenStreetMap contributors",
                 "provider":"https://download.geofabrik.de/russia/northwestern-fed-district.html"},
      "methodology":{"id":MODEL,"code_sha256":own,"extraction_code_sha256":extract_code,
         "city_methodology_sha256":city_code,"derivative_city_methodology_sha256":head["city_methodology_sha256"],
         "distance":"Minimum cumulative WGS84 geodesic local segment length on filtered directed OSM road graph, mm-ceiling per edge",
         "profile":"conservative public motorcar road topology; not executable navigation",
         "study_extent_bbox_wsen":head["clip_bbox_wsen"],"snap_limit_m":SNAP_LIMIT_M,
         "snap_rule":"Nearest in-contour eligible node by WGS84 distance then OSM ID; at least two mapped neighboring nodes and one verified reciprocal edge on the same eligible public road way",
         "snap_road_classes":sorted(PROXY_ROAD_CLASSES),
         "rules_sources":["https://wiki.openstreetmap.org/wiki/Relation:restriction",
                          "https://wiki.openstreetmap.org/wiki/Key:oneway","https://wiki.openstreetmap.org/wiki/Key:access"]},
      "regional_road_network":{"status":"all_pairs_modeled" if count==len(pairs) else "some_pairs_unresolved",
         "modeled_path_count":count,"ordered_pair_count":len(pairs),"gateways":gates,"pairs":pairs,
         "graph_counts":counts,"extraction_counts":extract_counts},
      "observations":{key:{"status":"unavailable","value":None,"reason":why} for key,why in (
        ("traffic_congestion","No dated traffic counts or observed speeds in OSM road geometry"),
        ("timetable","OSM car road geometry does not provide passenger transport timetables"),
        ("passenger_flow","Neither validated origin-destination counts nor mobility traces supplied"),
        ("actual_travel_time","Distance on mapped roads does not measure journey time"))},
      "limitations":[
        "Расчёт касается выбранных направленных дорожных связей между прокси-узлами, а не количества поездок, пропускной способности или качества обслуживания.",
        "Привязка точки к существующему узлу не подтверждает подход автобусом/машиной; длина привязки не входит в дорожное расстояние.",
        "Классы и ограничения OSM неполны; временные, неоднозначные и сложные ограничения намеренно создают консервативные исключения.",
        "Фиксированная прямоугольная область с запасом не доказывает глобально кратчайший маршрут за её пределами. Нет паромов, железных дорог или рекомендаций к поездке.",
        "Нет данных о динамическом движении, рейсах или потоках; отсутствие пути в графе не доказывает отсутствие дороги."
      ]}

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--city-reports",type=Path,required=True)
    ap.add_argument("--derivative",type=Path,required=True)
    ap.add_argument("--expected-derivative-sha256")
    ap.add_argument("--snapshot-mode",choices=("dated_snapshot","archive"),default="dated_snapshot")
    ap.add_argument("--extraction-city-reports",type=Path)
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--progress",action="store_true")
    args=ap.parse_args(argv)
    if args.out.exists():
        raise FileExistsError("will not overwrite a regional road report")
    import sys
    doc=run(args.city_reports,args.derivative,args.expected_derivative_sha256,
            progress=lambda t:print(t,file=sys.stderr,flush=True) if args.progress else None,
            extraction_city_dir=args.extraction_city_reports,snapshot_mode=args.snapshot_mode)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".regional-output-",dir=args.out.parent) as tmp:
        temp=Path(tmp)/"report.json"
        temp.write_bytes(canonical(doc)+b"\n")
        args.out.hardlink_to(temp)
    print(json.dumps({"status":doc["status"],"modeled_pairs":doc["regional_road_network"]["modeled_path_count"],
                      "sha256":digest(args.out)}),flush=True)

if __name__=="__main__":
    main()
