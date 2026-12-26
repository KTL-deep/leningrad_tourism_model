"""One local entry point: calculate from PBF, or rebuild from approved frozen reports."""
from pathlib import Path
import argparse
import csv
import hashlib
from html.parser import HTMLParser
import json
import re
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
for directory in (ROOT / "autonomous", ROOT / "autonomous/viewer", ROOT):
    sys.path.insert(0, str(directory))
from regional_workflow import CITIES, CITY_IDS, SITE_METHOD_URL, canon, validate_city, verify_portfolio, main as regional_main
from site_summary import build as build_summary
from development.presentation import render
from development.report_export import deliver

REFERENCE = json.loads((ROOT / "release/reference-manifest.json").read_bytes())
EXPERIMENT = json.loads((ROOT / "configs/experiment-v1.json").read_bytes())

def require(flag, message):
    if not flag:
        raise ValueError(message)

def check_experiment(city,trip):
    require(tuple(EXPERIMENT["cities"])==tuple(CITIES), "Experiment and CLI cohort differ")
    s=EXPERIMENT["spatial"]; t=city["city_development"]["thresholds"]; m=city["methodology"]
    require(t["minutes"]==m["threshold_minutes"]==s["threshold_minutes"] and
            t["snap_m"]==m["attachment_limit_m"]==s["attachment_limit_m"] and
            t["speed_m_s"]==m["walking_speed_m_s"]==s["walking_speed_m_s"] and
            m["surrounding_m"]==s["buffer_m"],"Declared spatial experiment differs from calculated city")
    require(trip["profile"]==EXPERIMENT["trip_profile"],"Declared visit profile differs from calculated trip")

def sha(b):
    return hashlib.sha256(b).hexdigest()

def save(path, d):
    path.write_bytes(canon(d) + b"\n")

class Payload(HTMLParser):
    def __init__(self, selector):
        super().__init__(convert_charrefs=False)
        self.selector, self.blocks, self.active = selector, [], False
    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.active = dict(attrs).get("id") == self.selector
            if self.active:
                self.blocks.append([])
    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False
    def handle_data(self, data):
        if self.active:
            self.blocks[-1].append(data)

def payload(html, selector):
    p = Payload(selector)
    p.feed(html)
    require(len(p.blocks) == 1, "Missing or repeated map payload: " + selector)
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj)==len(pairs), "Duplicate JSON object key")
        return obj
    return json.loads("".join(p.blocks[0]), object_pairs_hook=unique)

def compare_pages(reference, new, selector, expected_hash):
    require(sha(reference)==expected_hash, "Unrecognized reference file")
    a,b=reference.decode("utf-8-sig"),new.decode("utf-8-sig")
    before,after=payload(a,selector),payload(b,selector)
    # Template and JS changes count too: ignore only serialization/order of JSON keys.
    def shell(s):
        marker=re.compile(r'(<script\b[^>]*\bid="'+re.escape(selector)+r'"[^>]*>).*?(</script>)',re.S)
        html, n=marker.subn(r'\1[PAYLOAD]\2', s)
        require(n==1,"Unexpected script structure")
        return html
    return {"reference_sha256":sha(reference),"new_sha256":sha(new),
            "byte_equal":reference==new,"all_payload_fields_equal":before==after,
            "template_and_scripts_equal":shell(a)==shell(b)}

def cohorts(city, portfolio):
    states=city["city_development"]["point_assessment"]
    n=portfolio["fixed_landmark_count"]
    require(n==sum(states.values())==len(set(portfolio["fixed_landmark_ids"])), "Unreconciled cohort")
    known=states["good"]+states["gap"]
    rows=[]
    for p in portfolio["packages"]:
        coverage=p["coverage"]
        joint, arrival, food=(coverage[k] for k in ("both_within","arrival_within","food_within"))
        for v in (joint,arrival,food):
            if None not in (v["before"],v["after"]):
                require(v["delta"]==v["after"]-v["before"],"Invalid delta")
        require(joint["before"]==states["good"], "Changed baseline")
        sites=p.get("site_ids", [])
        require(len(set(sites))==len(sites), "Duplicated proposed site")
        rows.append({"city":city["city"],"scenario":p["id"],"all_landmarks":n,"classified_baseline":known,
                     "unknown_baseline":states["unknown"],"site_count":len(sites),"site_ids":"|".join(sites),
                     "both_before":joint["before"],"both_after":joint["after"],"both_delta":joint["delta"],
                     "arrival_delta":arrival["delta"],"food_delta":food["delta"],
                     "outcome":("unknown" if joint["delta"] is None else "conditional_gain" if joint["delta"]>0
                                else "no_modeled_gain" if joint["delta"]==0 else "modeled_loss")})
    return rows

def replay(zpath, out, summary_reference=None):
    raw=zpath.read_bytes()
    require(sha(raw)==REFERENCE["input_zip_sha256"],"This is not the fixed six-city evidence archive")
    require(not out.exists(),"Choose a new output directory")
    out.mkdir(parents=True)
    diagnostics, trips, meta, portfolios, inputs=[],[],[],[],[]
    with zipfile.ZipFile(zpath) as z, tempfile.TemporaryDirectory() as temp:
        names=z.namelist()
        require(len(set(names))==len(names),"Duplicate ZIP entry")
        sums={}
        for ln in z.read("SHA256SUMS.txt").decode().splitlines():
            h,n=ln.split("  ",1)
            require(n not in sums and sha(z.read(n))==h,"Checksum mismatch: "+n)
            sums[n]=h
        require(set(names)-{"README.txt","SHA256SUMS.txt"}==set(sums),"Incomplete archive manifest")
        tmp=Path(temp); common=None
        for i,city in enumerate(CITIES,1):
            cid=CITY_IDS[city]
            cbytes=z.read(f"replay/city/city-{i}.json"); c=json.loads(cbytes)
            common=validate_city(city,c,common)
            pbytes=z.read(f"replay/portfolios/city-{i}.portfolios.json"); p=json.loads(pbytes)
            row={k:c[k] for k in ("city","area_id","source_run_id")}
            row.update(source_report_sha256=sha(cbytes),network_sha256=c["sources"]["network"]["sha256"])
            verify_portfolio(p,row,common)
            require(common["pbf"]["sha256"]==REFERENCE["pbf_sha256"],"Wrong source PBF")
            cp=tmp/f"city-{i}.json"; cp.write_bytes(cbytes)
            pp=tmp/f"portfolio-{i}.json"; pp.write_bytes(pbytes)
            portfolios.append((pp,sha(pbytes)))
            meta.append({"slug":cid.replace("_","-"),"city":city,"report":cp.name,"sha256":sha(cbytes),
                         "pbf_sha256":REFERENCE["pbf_sha256"],"run_id":c["source_run_id"]})
            t=json.loads(z.read("replay/replayed-map/"+cid+".json"))
            require(t["passport"]["city"]==city and t["source_report_sha256"]==sha(cbytes)
                    and t["source_pbf_sha256"]==REFERENCE["pbf_sha256"],"Trip bound to another baseline")
            check_experiment(c,t)
            trips.append(t); diagnostics+=cohorts(c,p); inputs.append((c,p,t))
        cfg=tmp/"inputs.json";save(cfg,{"cities":meta,"method_url":SITE_METHOD_URL})
        build_summary(cfg,out/"site",portfolios=portfolios)
        trip=render(trips).encode();(out/"trip.html").write_bytes(trip)
        trip_ref=z.read("replay/replayed-map/index.html")
        diffs={"trip":compare_pages(trip_ref,trip,"trip-data",REFERENCE["baseline"]["trip_after_hours_fix"])}
        short=(out/"site/index.html").read_bytes()
        diffs["summary"]=({"byte_equal":True,"all_payload_fields_equal":True,"template_and_scripts_equal":True,
                           "reference_sha256":sha(short),"new_sha256":sha(short)}
                          if sha(short)==REFERENCE["baseline"]["summary"] else
                          compare_pages(summary_reference.read_bytes(),short,"summary",REFERENCE["baseline"]["summary"])
                          if summary_reference else {"byte_equal":False,"all_payload_fields_equal":None,
                              "new_sha256":sha(short),"status":"needs_reference_bytes"})
    with (out/"scenarios.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,diagnostics[0].keys());writer.writeheader();writer.writerows(diagnostics)
    report={"mode":"offline_rebuild_from_frozen_reports_not_pbf_recalculation","cities":list(CITIES),
            "verified_zip_members":len(sums),"pbf_claim_from_bound_city_reports":REFERENCE["pbf_sha256"],
            "pbf_bytes_reparsed":False,"archive_sha256":sha(raw),"experiment_sha256":sha(canon(EXPERIMENT)),
            "source_city_reports":[r["sha256"] for r in meta],"reference_comparison":diffs,
            "private_sites_v6":REFERENCE["private_sites_v6_status"],"field_observations":"not_supplied"}
    deliver(inputs,out/"decision",report["mode"])
    from development.blind_field import load_reference, write_plan
    write_plan(load_reference(zpath),out/"field-protocol")
    save(out/"replay-manifest.json",report)
    return 0 if all(d.get("all_payload_fields_equal") and d.get("template_and_scripts_equal") for d in diffs.values()) else 2

def process_calculated_run(src,out,cache=None,graph_pbf=None):
    """Use only digest-bound inputs of an independent full calculation; never certify fresh PBF here."""
    from regional_workflow import proof
    from development_workflow import verify_manifest, checked, digest
    src=src.resolve(strict=True)
    m=verify_manifest(src)
    require(not any(r.get("status")=="not_calculated" for r in m["cities"]), "Incomplete city cohort")
    require((cache is None)==(graph_pbf is None),"Supply both --cache and --graph-pbf to rebuild physical graphs")
    if graph_pbf is not None:
        from development_workflow import runner
        require(proof(graph_pbf)=={k:m["common"]["pbf"][k] for k in ("sha256","size")},"Physical PBF differs from frozen run")
        require(runner.implementation_fingerprint()[0]==m["common"]["methodology"]["code_sha256"],"Graph method differs from frozen city")
    dev=src/"development"
    dm=json.loads((dev/"development-manifest.json").read_bytes())
    require(dm["run_id"]==digest({k:v for k,v in dm.items() if k!="run_id"})[:32] and dm["base_run_id"]==m["run_id"]
            and not dm["missing"],"Development manifest is not bound to complete base")
    inputs=[]
    for row in m["cities"]:
        c=checked(src,m,row["report"]);p=checked(src,m,row["portfolio"]["path"])
        verify_portfolio(p,row,m["common"]);fn=CITY_IDS[c["city"]]+".json"
        require(proof(dev/fn)==dm["artifacts"][fn],"Invalid trip bytes")
        t=json.loads((dev/fn).read_bytes())
        require(t["source_report_sha256"]==row["source_report_sha256"] and t["source_pbf_sha256"]==m["common"]["pbf"]["sha256"],"Trip source differs")
        check_experiment(c,t)
        inputs.append((c,p,t))
    road=checked(src,m,"regional-road-network.json") if "regional-road-network.json" in m["artifacts"] else None
    deliver(inputs,out,"decision_export_from_verified_calculation",road,cache=cache,pbf=graph_pbf)
    return 0

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument("--evidence-zip",type=Path);group.add_argument("--pbf",type=Path);group.add_argument("--latest",action="store_true");group.add_argument("--calculated-run",type=Path)
    p.add_argument("--out",type=Path,required=True);p.add_argument("--summary-reference",type=Path)
    p.add_argument("--graph-pbf",type=Path,help="Exact PBF for postprocessing an existing calculation and its cache");p.add_argument("--resume-checkpoints",type=Path);p.add_argument("--as-of");p.add_argument("--sha256");p.add_argument("--cache",type=Path)
    p.add_argument("--city",action="append",choices=CITIES)
    a=p.parse_args(argv)
    try:
        require(a.resume_checkpoints is None or a.pbf is not None,"Use resume only with pinned --pbf")
        require(a.graph_pbf is None or a.calculated_run is not None,"--graph-pbf is only for verified postprocessing")
        if a.latest:
            require(not (a.as_of or a.sha256 or a.summary_reference),"The latest run must not claim historical equality")
            target_cache=a.cache or Path("data/cache/direct-pbf")
            code=regional_main(["--develop","--out",str(a.out),"--cache",str(target_cache),
                *[v for c in (a.city or []) for v in ("--city",c)]])
            if code:return code
            h=json.loads((a.out/"provider.json").read_bytes())["sha256"]
            return process_calculated_run(a.out,a.out/"decision",target_cache,target_cache/"provider"/("northwestern-fed-district.osm.pbf."+h))
        if a.calculated_run:
            require(not (a.as_of or a.sha256 or a.city or a.summary_reference),"Select inputs from the calculation manifest")
            return process_calculated_run(a.calculated_run,a.out,a.cache,a.graph_pbf)
        if a.evidence_zip:
            require(not (a.as_of or a.sha256 or a.cache or a.city), "Archive output has a fixed input and cohort")
            return replay(a.evidence_zip,a.out,a.summary_reference)
        require(a.as_of and a.sha256 and a.cache and not a.summary_reference, "Use --sha256, --as-of and --cache with --pbf")
        code = regional_main(["--develop","--out",str(a.out),"--cache",str(a.cache),"--pbf",str(a.pbf),
            "--archive-as-of",a.as_of,"--archive-sha256",a.sha256,*(["--resume-checkpoints",str(a.resume_checkpoints)] if a.resume_checkpoints else []),*[v for c in (a.city or []) for v in ("--city",c)]])
        return code if code else process_calculated_run(a.out,a.out/"decision",a.cache,a.pbf)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print("Rejected:",error,file=sys.stderr);return 2

if __name__=="__main__":
    sys.exit(main())
