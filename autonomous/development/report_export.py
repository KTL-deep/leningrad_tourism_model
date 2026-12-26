"""Final offline decision workspace. Generated HTML, CSV and JSON; no remote tiles."""
import csv
import json
from pathlib import Path
from development.decision_dossier import dossier, digest

def write_json(p,value):
    p.write_bytes((json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,indent=2)+"\n").encode())
def write_csv(p,rows):
    if not rows:return
    keys=list(dict.fromkeys(k for row in rows for k in row))
    with p.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,keys);writer.writeheader()
        for row in rows:
            writer.writerow({k:json.dumps(v,ensure_ascii=False,separators=(",",":")) if isinstance(v,(dict,list)) else v for k,v in row.items()})

def deliver(inputs,out,mode,region=None):
    out.mkdir(exist_ok=False); docs=[]; ui=[]; scenarios=[]; transitions=[]; controls=[]; sensitivity=[]
    for city, p, trip in inputs:
        d=dossier(city,p,trip);docs.append(d)
        name=d["city"]
        for src,target in (("scenario_cards",scenarios),("transitions",transitions),("controls",controls),("threshold_sensitivity",sensitivity)):
            target.extend([{"city":name}|r for r in d[src]])
        streets=[]
        for f in city["city_development"]["map"]["features"]:
            if f["geometry"].get("type")=="LineString":
                streets.append(f["geometry"]["coordinates"])
        pts=[]
        for a in trip["passport"]["preset_anchors"]:
            pts.append({"id":a["id"],"xy":a["xy"],"name":a["name"],"role":a["role"]})
        site=trip["packages"]["S2"].get("site")
        if site:pts.append({"id":site["id"],"xy":site["xy"],"name":site.get("name") or site["id"],"role":"candidate"})
        cases={}
        for key,modes in trip["comparison"].items():
            cases[key]={}
            for mode_,v in modes.items():
                meal=v.get("meal"); m=None if not meal else {"id":meal["id"],"name":meal.get("name") or meal["id"],"xy":meal["xy"],"role":"meal"}
                cases[key][mode_]={"legs":[leg["line"] for leg in v.get("legs",[])],"meal":m,
                    "status":v["status"],"seconds":v.get("total_seconds"),"uses_site":v.get("uses_hypothetical_service")}
        ui.append({"name":name,"snapshot":city["as_of"],"cohort":len(p["fixed_landmark_ids"]),
           "unknown":p["baseline"]["overall_unknown"],"cards":d["scenario_cards"],"controls":d["controls"],
           "thresholds":d["threshold_sensitivity"],"session":d["hypothetical_session"],
           "cases":cases,"points":pts,"streets":streets,"profile":d["fixed_profile"]})
    write_json(out/"city-dossiers.json",docs);write_csv(out/"scenario-cards.csv",scenarios)
    write_csv(out/"transitions.csv",transitions);write_csv(out/"controls.csv",controls);write_csv(out/"threshold-sensitivity.csv",sensitivity)
    txt=json.dumps(ui,ensure_ascii=False,allow_nan=False,separators=(",",":")).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    page=Path(__file__).with_name("decision_page.html").read_text(encoding="utf-8")
    (out/"index.html").write_bytes(page.replace("DECISION_PAYLOAD",txt).encode())
    write_json(out/"decision-manifest.json",{"mode":mode,"cities":[d["city"] for d in docs],"dossier_sha256":digest(docs),
        "status":"model_results_only","independent_observations":None,"recommendations_approved":False})
    return docs
