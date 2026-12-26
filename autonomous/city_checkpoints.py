"""Resume a completed city only in a new run with identical parameters and verified inputs."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile

def canonical(x):return json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode()
def checkpoint_path(root,city):return root/(sha256(city.encode("utf-8")).hexdigest()+".json")
def profile(city,region,pbf_sha,reference,method_sha,pairs,fragility):
    return {"schema":1,"city":city,"region":region,"pbf_sha256":pbf_sha,"reference":reference,
            "city_method_sha256":method_sha,"max_pairs":pairs,"max_fragility_edges":fragility}
def write(root,conditions,doc,raw):
    if canonical(doc)+b"\n"!=raw:raise ValueError("Invalid checkpoint bytes")
    root.mkdir(exist_ok=True)
    target=checkpoint_path(root,conditions["city"])
    encoded=canonical({"profile":conditions,"report_sha256":sha256(raw).hexdigest(),
                       "report_utf8":raw.decode("utf-8")})+b"\n"
    if target.exists():raise ValueError("Checkpoint is already present in the new run")
    with tempfile.NamedTemporaryFile(prefix=".pending-",dir=root,delete=False) as t:
        temp=Path(t.name);t.write(encoded)
    try:temp.replace(target)
    finally:temp.unlink(missing_ok=True)
def load(root,conditions):
    p=checkpoint_path(root,conditions["city"])
    if not p.exists():return None
    d=json.loads(p.read_bytes())
    if d["profile"]!=conditions:raise ValueError("Checkpoint profile differs")
    raw=d["report_utf8"].encode("utf-8")
    if sha256(raw).hexdigest()!=d["report_sha256"]:raise ValueError("Checkpoint digest differs")
    out=json.loads(raw)
    if (out["city"]!=conditions["city"] or out["sources"]["pbf"]["sha256"]!=conditions["pbf_sha256"]
        or out["methodology"]["code_sha256"]!=conditions["city_method_sha256"]):raise ValueError("Checkpoint input differs")
    return out,raw

