"""Synthetic integration through the public CLI; never report these fixtures as real cities."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import osmium as o
import pytest

ROOT=Path(__file__).resolve().parents[2]
def fixture(root):
    p=root/"synthetic-not-research.osm.pbf"
    stamp="2026-12-18T21:21:19Z";hdr=o.io.Header();hdr.set("osmosis_replication_timestamp",stamp)
    def square(x,y,r):return [(x-r,y-r),(x+r,y-r),(x+r,y+r),(x-r,y+r)]
    nodes=[];ways=[];rel=[]
    def ring(start,xy,tags):
        for i,pt in enumerate(xy):nodes.append((start+i,pt,{}))
        ways.append((start,[*range(start,start+4),start],{}))
        rel.append((start,[("w",start,"outer")],tags))
    admin={"boundary":"administrative","type":"boundary"}
    ring(10,square(30,60,.5),dict(admin,name="Ленинградская область"))
    for j,name in enumerate(("Выборг","Тихвин"),1):
        x=30+(j-1)*.24;y=60; b=100*j
        ring(b,square(x,y,.035),dict(admin,name=name,place="town"))
        nodes.append((b+4,(x+.001,y+.001),dict(name=name,place="town")))
        rel[-1][1].append(("n",b+4,"admin_centre"))
        roles=[{"amenity":"bus_station","name":"Тестовый вход"},{"tourism":"museum","opening_hours":"24/7","name":"Тестовый музей"},
               {"amenity":"cafe","opening_hours":"24/7","name":"Тестовое кафе"},{"tourism":"attraction","name":"Тестовый парк"}]
        for k,r in enumerate(roles):nodes.append((b+10+k,(x+k*.003,y),r))
        nodes.append((b+15,(x+.006,y+.003),{"highway":"ford"}))
        ways.extend([(b+20,[b+10,b+11,b+12,b+13],{"highway":"footway"}),
                     (b+21,[b+11,b+15,b+13],{"highway":"footway"})])
    with o.SimpleWriter(str(p),header=hdr) as w:
        for i,xy,t in sorted(nodes):w.add_node(o.osm.mutable.Node(id=i,location=xy,tags=t))
        for i,rs,t in sorted(ways):w.add_way(o.osm.mutable.Way(id=i,nodes=rs,tags=t))
        for i,rs,t in sorted(rel):w.add_relation(o.osm.mutable.Relation(id=i,members=rs,tags=t))
    return p

def run(root, cities, name, resume=None):
    p=root/"synthetic-not-research.osm.pbf";out=root/name
    args=[sys.executable,"-B",str(ROOT/"thesis.py"),"--pbf",str(p),"--sha256",hashlib.sha256(p.read_bytes()).hexdigest(),
          "--as-of","2026-12-19T00:00:00Z","--cache",str(root/"cache"),"--out",str(out)]
    for c in cities:args+=["--city",c]
    if resume:args+=["--resume-checkpoints",str(resume)]
    import os
    guard=root/"offline-guard";guard.mkdir(exist_ok=True)
    (guard/"sitecustomize.py").write_text("import sys\ndef block(event,args):\n if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('Offline QA forbids outbound socket')\nsys.addaudithook(block)\n",encoding="utf-8")
    env=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONPATH=str(guard)+(os.pathsep+os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    cp=subprocess.run(args,cwd=ROOT,env=env,capture_output=True,encoding="utf-8",timeout=170)
    debug=[(str(log),log.read_text(encoding="utf-8",errors="replace")[-2000:]) for log in out.glob("*.log")]
    assert cp.returncode==0,(cp.stdout,cp.stderr,debug)
    assert (out/"decision/index.html").is_file() and not (out/"regional-road-network.json").exists()
    sample=json.loads(next((out/"decision/nodes").glob("*/sample-trips.json")).read_bytes())
    assert len(sample["map_cases"])==len(sample["results"]) and all(set(x["cases"])=={"S0","S2"} for x in sample["map_cases"])
    return out,json.loads((out/"decision/decision-manifest.json").read_bytes())

def test_synthetic_pbf_single_then_pair_resumes_only_completed_city(tmp_path):
    fixture(tmp_path)
    a,one=run(tmp_path,["Выборг"],"one")
    for layer in (tmp_path/"cache"/"layers").glob("*/*.features"):
        assert b"\r\n" not in layer.read_bytes(), "Derived observations must be byte-portable."
    assert one["cities"]==["Выборг"] and one["node_summary"][0]["physical_graph_rebuilt"]
    shadow=json.loads((a/"decision/nodes/vyborg/edge-policy-diff.json").read_bytes())
    assert shadow["delta_graph"]["graph_directed_edges"]<0
    b,two=run(tmp_path,["Выборг","Тихвин"],"two",a/"city-checkpoints")
    assert two["cities"]==["Выборг","Тихвин"]
    assert "resume_verified_city_and_layers" in (b/"city-01.log").read_text(encoding="utf-8")
    assert (b/"city-01.json").read_bytes()==(a/"city-01.json").read_bytes()


def test_sparse_index_bound_to_cache_volume_cleanup_and_windows_variant(tmp_path):
    from src.etl.osm_extract_parsing import _location_index
    with _location_index(tmp_path, "linux") as index:
        kind,value=index.split(",",1);target=Path(value);assert kind=="sparse_file_array" and target.parent.parent==tmp_path
        target.write_bytes(b"synthetic mapping")
    assert not target.parent.exists()
    with _location_index(tmp_path,"win32") as index:assert index=="sparse_file_array"
    bad=tmp_path/"invalid,location";bad.mkdir()
    with pytest.raises(ValueError):
        with _location_index(bad,"linux"):pass
