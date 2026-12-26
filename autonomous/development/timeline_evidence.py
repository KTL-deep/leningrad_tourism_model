"""Keep model geometry, tagged/dated operating hypotheses and observed results distinct."""
from __future__ import annotations

KNOWN_SCHEDULE={"fits_reported_osm_hours","fits_dated_source_with_other_reported_hours"}
def operational(trip):
    status=trip.get("status")
    return {"lower_bound_seconds":trip.get("structural_min_seconds"),
            "model_seconds_under_assumptions":trip.get("total_seconds"),
            "declared_hours_model_seconds":trip.get("total_seconds") if status in KNOWN_SCHEDULE else None,
            "actual_visit_seconds":None,"field_verification":"not_supplied",
            "model_status":status,"unconfirmed_calendar_reason":None if status in KNOWN_SCHEDULE else status}

def timeline(trip):
    anchors={p["role"]:p for p in trip["passport"]["preset_anchors"]}
    def stage(p,role,window):
        p=p or {}
        evidence=[e for e in trip.get("dated_operating_conditions_applied",[]) if e.get("id")==p.get("id") or e.get("object_id")==p.get("id")]
        return {"role":role,"id":p.get("id"),"name":p.get("name"),"regular_osm_hours":p.get("hours_tag",p.get("hours")),
            "window_model":window,"dated_source_records":evidence,"admission_or_booking_confirmed":None,
            "independent_observed_visit":None}
    result=[]
    for scenario,modes in trip["comparison"].items():
        for network,r in modes.items():
            stages=[stage(anchors.get("arrival"),"A:прибытие",None),
                    stage(anchors.get("attraction"),"B:посещение",r.get("attraction_window")),
                    stage(r.get("meal"),"C:питание",r.get("meal_window")),
                    stage(anchors.get("arrival"),"A:возврат",None)]
            result.append({"scenario":scenario,"network":network,"case_id":trip["source_case_id"],**operational(r),
                 "stages":stages,"waiting_seconds_in_model":r.get("waiting_seconds"),
                 "modeled_times_local_seconds":r.get("schedule_seconds_from_local_midnight"),
                 "directed_legs_seconds":[l.get("walk_seconds") for l in r.get("legs",[])],
                 "booking_required_not_booked":r.get("booking_required_not_booked"),"arrival_service_confirmed":None})
    return {"city":trip["passport"]["city"],"source_pbf_sha256":trip["source_pbf_sha256"],"profile":trip["profile"],
        "as_of":trip["osm_as_of"],"results":result,
        "operating_source_note":"An opening_hours tag or a dated rule is not a reservation or independent confirmation of visit."}

