"""Write a real reproducible OSM road derivative; no remote requests."""
from __future__ import annotations

import sys
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile

import osmium
from shapely.geometry import shape

CITY_IDS = ("vyborg", "priozersk", "kingisepp", "luga", "lodeynoye_pole", "tikhvin")
SOURCE_LIMIT = 4 * (2**30)
FORMAT = "nw-osm-regional-roads-v1"
MAJOR = frozenset(("motorway","motorway_link","trunk","trunk_link","primary","primary_link",
                   "secondary","secondary_link","tertiary","tertiary_link","unclassified","residential",
                   "living_street","service"))
MODE_KEYS = ("motorcar", "motor_vehicle", "vehicle", "access")
ROAD_KEYS = frozenset(
    ("highway","name","ref","junction","surface","service","construction","area","route","ice_road",
     "winter_road","ford","impassable","smoothness","motorroad","toll") + MODE_KEYS
    + tuple("oneway" + s for s in ("",":vehicle",":motor_vehicle",":motorcar"))
    + tuple(k + ":" + s for k in (*MODE_KEYS, "oneway", "oneway:vehicle", "oneway:motor_vehicle", "oneway:motorcar")
            for s in ("conditional","forward","backward"))
    + tuple(k + ":" + d + ":conditional" for k in MODE_KEYS for d in ("forward","backward"))
)
BARRIER_KEYS = frozenset(("barrier","highway","ford","crossing","locked") + MODE_KEYS
    + tuple(k + ":" + s for k in MODE_KEYS for s in ("conditional","forward","backward"))
    + tuple(k + ":" + d + ":conditional" for k in MODE_KEYS for d in ("forward","backward")))
TURN_MODES = ("",":motorcar",":motor_vehicle",":vehicle")
TURN_KEYS = frozenset(("type","except",) + tuple("restriction"+m+s for m in TURN_MODES for s in ("",":conditional")))

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

def digest(path,limit=SOURCE_LIMIT):
    size=path.stat().st_size
    if not 0 < size <= limit:
        raise ValueError(f"source size out of bounds: {size}")
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def verified_reports(directory):
    reports={}
    reference=set()
    for key in CITY_IDS:
        p=directory/(key+".json")
        raw=p.read_bytes()
        if len(raw)>32_000_000:
            raise ValueError("unexpected oversized city report")
        r=json.loads(raw)
        region=r["boundary"]["properties"]["region_relation_id"]
        reference.add((r["as_of"],r["sources"]["pbf"]["sha256"],r["methodology"]["code_sha256"],region))
        g=shape(r["boundary"]["geometry"])
        if not g.is_valid or g.is_empty or g.geom_type not in ("Polygon","MultiPolygon"):
            raise ValueError(f"invalid city boundary: {key}")
        reports[key]=dict(name=r["city"], geometry=g, relation_id=r["boundary"]["properties"]["relation_id"],
                          report_sha256=hashlib.sha256(raw).hexdigest())
    if len(reference)!=1:
        raise ValueError("city reports do not share one verified source, region and method")
    return reports, next(iter(reference))

def clip_bounds(reports):
    bounds=[r["geometry"].bounds for r in reports.values()]
    # Margin is a transparent study extent, not a proof of global shortest route.
    return (round(min(b[0] for b in bounds)-1.45,7),round(min(b[1] for b in bounds)-.72,7),
            round(max(b[2] for b in bounds)+1.45,7),round(max(b[3] for b in bounds)+.72,7))

def inside(lon,lat,b):
    return b[0]<=lon<=b[2] and b[1]<=lat<=b[3]

def _select(t,keys):
    return {k:v for k,v in t if k in keys}

def extract(pbf,reports_dir,destination,scratch,progress=print):
    reports,(stamp,pbf_sha,city_code,region)=verified_reports(reports_dir)
    clip=clip_bounds(reports)
    stats=Counter()
    cap=1_000_000
    if destination.exists():
        raise FileExistsError("will not overwrite an existing derivative")
    if "," in str(scratch):
        raise ValueError("index directory name must be comma-free")
    destination.parent.mkdir(parents=True,exist_ok=True)
    scratch.mkdir(parents=True,exist_ok=True)
    progress("verify_frozen_reports_and_source")
    if digest(pbf)!=pbf_sha:
        raise ValueError("PBF does not match the six approved city reports")
    with osmium.io.Reader(osmium.io.File(str(pbf),"pbf")) as rd:
        if rd.header().get("osmosis_replication_timestamp")!=stamp:
            raise ValueError("PBF timestamp differs from frozen city reports")
    head={"kind":"header","format":FORMAT,"pbf_sha256":pbf_sha,"as_of":stamp,"region_id":region,
          "source_bytes":pbf.stat().st_size, "city_methodology_sha256":city_code,
          "clip_bbox_wsen":clip,"city_input_sha256":{k:r["report_sha256"] for k,r in reports.items()}}
    from shapely import contains_xy
    with tempfile.TemporaryDirectory(prefix="regional-index-",dir=scratch) as tmp, \
         tempfile.TemporaryDirectory(prefix=".regional-write-",dir=destination.parent) as temp_out:
        stage=Path(temp_out)/"roads.jsonl"
        with stage.open("wb") as w:
            def emit(row):
                w.write(canonical(row)+b"\n")
            emit(head)

            class RoadObservations(osmium.SimpleHandler):
                def node(self,n):
                    if not n.location.valid():
                        return
                    t=n.tags
                    station=(t.get("amenity")=="bus_station" or t.get("railway")=="station")
                    barrier=(t.get("barrier") is not None or any(t.get(k) is not None for k in BARRIER_KEYS
                             if k.startswith(("access","vehicle","motor_","motorcar"))) or t.get("ford") is not None)
                    if not station and not barrier:
                        return
                    lon,lat=n.location.lon,n.location.lat
                    if not inside(lon,lat,clip):
                        return
                    if barrier:
                        emit(["node",n.id,round(lon,7),round(lat,7),_select(t,BARRIER_KEYS)])
                        stats["tagged_nodes"]+=1
                    if station and (name:=t.get("name")) and len(name)<=300:
                        for key,city in reports.items():
                            if contains_xy(city["geometry"],lon,lat):
                                emit(["hub",key,n.id, round(lon,7),round(lat,7),name,
                                      "bus_station" if t.get("amenity")=="bus_station" else "railway_station"])
                                stats["named_hub_nodes"]+=1
                def way(self,way):
                    road=way.tags.get("highway")
                    if road not in MAJOR:
                        return
                    coords=[]
                    intersects=False
                    for n in way.nodes:
                        if not n.location.valid():
                            stats["rejected_missing_way_coordinates"]+=1
                            return
                        lon,lat=n.location.lon,n.location.lat
                        if not intersects:
                            intersects=inside(lon,lat,clip)
                        coords.append([n.ref,round(lon,7),round(lat,7)])
                    if not intersects or len(coords)<2:
                        return
                    stats["observed_ways"]+=1
                    if stats["observed_ways"]>cap:
                        raise ValueError("regional road derivative capacity exceeded; not a partial success")
                    emit(["way",way.id,_select(way.tags,ROAD_KEYS),coords])
                def relation(self,rel):
                    if rel.tags.get("type") not in {"restriction","restriction:motorcar","restriction:motor_vehicle","restriction:vehicle"}:
                        return
                    stats["raw_turn_relations"]+=1
                    if stats["raw_turn_relations"]>100_000:
                        raise ValueError("restriction relation limit exceeded")
                    emit(["turn",rel.id,_select(rel.tags,TURN_KEYS),
                          [[m.type,m.ref,m.role] for m in rel.members]])

            index=Path(tmp)/"source-node-locations"
            progress("cold_regional_osm_derivative")
            RoadObservations().apply_file(osmium.io.File(str(pbf),"pbf"), locations=True,
                                         idx=("sparse_file_array" if sys.platform=="win32" else "sparse_file_array,"+str(index)),
                                         filters=[osmium.filter.KeyFilter("barrier","access","vehicle","motorcar","motor_vehicle",
                                                                           "ford","amenity","railway","highway","type",*sorted(BARRIER_KEYS))])
            emit({"kind":"complete","counts":dict(stats)})
            w.flush()
        if digest(pbf)!=pbf_sha:
            raise ValueError("input PBF changed during extraction")
        if stats["observed_ways"]==0:
            raise ValueError("no regional road ways in extract")
        stage.rename(destination)
    return head | {"derivative_sha256":digest(destination),"counts":dict(stats)}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pbf",type=Path,required=True)
    ap.add_argument("--city-reports",type=Path,required=True)
    ap.add_argument("--derivative",type=Path,required=True)
    ap.add_argument("--scratch",type=Path,required=True)
    args=ap.parse_args()
    print(json.dumps(extract(args.pbf,args.city_reports,args.derivative,args.scratch,
                            progress=lambda step:print(step,flush=True)),ensure_ascii=False),flush=True)

if __name__=="__main__":
    main()
