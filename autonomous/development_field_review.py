"""Bind independently collected observations to a specific frozen development report."""
import argparse
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from statistics import median

import regional_workflow as regional
from development_workflow import digest, field_plan, require
from development.protocol import VERSION


def review(report, observations=None):
    require(report.get("schema") == VERSION, "Unsupported development report")
    plan = field_plan(report)
    grouped = {item["id"]: [] for item in plan["checks"]}
    items = {item["id"]: item for item in plan["checks"]}
    if observations is not None:
        require(observations.get("schema") == VERSION
                and observations.get("bound_development_report") == digest(report),
                "Observations refer to a different version")
        require(isinstance(observations.get("observations"),list), "Observations must be an array")
        ids = set()
        for row in observations["observations"]:
            ident, check = row["id"], row["check_id"]
            require(isinstance(ident,str) and ident.strip() and ident not in ids and check in items,
                    "Duplicate observation or unknown control item")
            ids.add(ident)
            require(isinstance(row.get("evidence_ref"),str) and row["evidence_ref"].strip()
                    and row.get("independent_of_model") is True, "Independent collection/source not declared")
            date = datetime.fromisoformat(row["observed_at"].replace("Z","+00:00"))
            require(date.utcoffset() is not None and date <= datetime.now(timezone.utc), "Observation time needs a timezone and cannot be future")
            item = items[check]
            entry = {"id":ident,"evidence_ref":row["evidence_ref"],"observed_at":row["observed_at"]}
            if item["target"] == "directed_full_walk":
                seconds = row.get("walking_seconds")
                require(row.get("route_sha256") == item["route_sha256"]
                        and row.get("same_direction_full_walk") is True
                        and row.get("excludes_waiting_and_dwell") is True,
                        "Walk is not the bound full route or mixes travel and dwell")
                require(type(seconds) in (int,float) and isfinite(seconds) and seconds>0,
                        "Positive independent walking time is required")
                entry.update(walking_seconds=seconds,
                             residual_seconds=round(seconds-item["expected_walking_seconds"],3))
            else:
                finding = row.get("finding")
                require(finding in {"observed_available","observed_unavailable","not_verified"}
                        and isinstance(row.get("note"),str) and row["note"].strip(), "Missing qualitative observation")
                entry.update(finding=finding,note=row["note"])
            grouped[check].append(entry)
    checks=[]
    for item in plan["checks"]:
        observations = grouped[item["id"]]
        residuals = [x["residual_seconds"] for x in observations if "residual_seconds" in x]
        checks.append(item | {"state":"observations_attached" if observations else "not_observed",
                              "observations":observations,
                              "median_residual_seconds":median(residuals) if residuals else None})
    return {"schema":VERSION,"city":plan["city"],"bound_development_report":digest(report),
            "states":"checks_of_binding_and_declared_observations_not_independent_certification",
            "checks":checks,"calibration":None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",required=True,type=Path)
    parser.add_argument("--observations",type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    require(not args.out.exists() and not args.out.is_symlink(),"Do not overwrite a field review")
    d,_=regional.read(args.report)
    o=regional.read(args.observations)[0] if args.observations else None
    result=review(d,o)
    with args.out.open("xb") as f:
        f.write(regional.canon(result)+b"\n")


if __name__=="__main__":
    main()
