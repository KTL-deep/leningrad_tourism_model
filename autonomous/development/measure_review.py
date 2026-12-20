"""Conservative decision register for field and implementation evidence."""
from datetime import date
from urllib.parse import urlsplit

from development.release_evidence import VERSION, need

REQUIRED = {
    "wayfinding": ("actual_route_and_entrances","operator_or_public_owner","permitted_access","resource_and_maintenance","comparative_benefit"),
    "new_food_service": ("actual_site_and_entrance","site_operator","permission_and_use","known_cost","published_service_hours","comparative_benefit"),
}
STATES = {"verified","blocking_conflict","unknown"}
SOURCE_TYPES = {
    "actual_route_and_entrances":{"field_observation"},
    "operator_or_public_owner":{"operator_record","competent_authority_record"},
    "permitted_access":{"competent_authority_record"},
    "resource_and_maintenance":{"operator_record","cost_record"},
    "comparative_benefit":{"independent_comparison"},
    "actual_site_and_entrance":{"field_observation"},
    "site_operator":{"operator_record","competent_authority_record"},
    "permission_and_use":{"competent_authority_record"},
    "known_cost":{"cost_record"},
    "published_service_hours":{"operator_record","field_observation"},
}


def review(report, bundle=None):
    """Attach user-provided findings; never treat schema validity as source authenticity."""
    need(report.get("schema")==VERSION and isinstance(report.get("report_sha256"),str),"Unknown desk report")
    entries={}
    cohort={r["city"]:r for r in report["cities"]}
    if bundle is not None:
        need(bundle.get("schema")==VERSION and bundle.get("bound_report")==report["report_sha256"],
             "Measure records must bind the audited report")
        need(isinstance(bundle.get("findings"),list),"Findings must be a list")
        for r in bundle["findings"]:
            city, arm, check = r["city"],r["measure"],r["criterion"]
            need(city in cohort and arm in REQUIRED and check in REQUIRED[arm],"Unknown measure or criterion")
            need(r["status"] in STATES,"Unsupported finding state")
            t=(city,arm,check)
            need(t not in entries,"Duplicates require reconciliation before decision")
            need(len(r.get("source_ref","").strip())>0 and r.get("source_type") in SOURCE_TYPES[check]
                 and r.get("independent_of_model") is True,"Missing independent evidence reference")
            now=date.fromisoformat(r["checked_on"])
            need(now<=date.today(),"Future date cannot be a finding")
            if r["source_ref"].startswith(("http:","https:")):
                u=urlsplit(r["source_ref"])
                need(u.scheme=="https" and u.hostname and not u.username and not u.password,"Invalid source link")
            ref=cohort[city]["implementation_gates"][arm]["object_or_geometry_ref"]
            need(ref and r.get("object_or_geometry_ref")==ref,
                 "A finding must bind the exact checked site or route")
            entries[t]={k:r[k] for k in ("status","checked_on","source_ref","source_type","object_or_geometry_ref")}
    measures=[]
    for city,row in cohort.items():
        for arm, required in REQUIRED.items():
            items={c:entries.get((city,arm,c),{"status":"unknown"}) for c in required}
            states={r["status"] for r in items.values()}
            state=("no_bound_measure" if row["implementation_gates"][arm]["object_or_geometry_ref"] is None else
                   "excluded_blocking_conflict" if "blocking_conflict" in states else
                   "check_evidence_before_deciding" if "unknown" in states else
                   "all_required_findings_supplied_for_human_review")
            measures.append({"city":city,"measure":arm,"state":state,"criteria":items,
                             "desk_context":row["implementation_gates"][arm],"approval":False})
    return {"schema":VERSION,"bound_report":report["report_sha256"],"records_supplied":len(entries),
            "approval_or_source_authenticity_asserted":False,"measures":measures}
