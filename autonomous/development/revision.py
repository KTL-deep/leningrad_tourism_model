"""Cross-snapshot change: retain the old selected package before permitting reselection."""
def site_registry(city,portfolio):
    labels=[f["properties"] for f in city["city_development"]["map"]["features"] if f["properties"].get("role")=="attraction"]
    all_ids=sorted(portfolio["fixed_landmark_ids"]); population=set(all_ids)
    selected=next((x for x in portfolio["packages"] if x.get("kind")=="hypothetical_food_service" and len(x.get("site_ids",[]))==1),None)
    sets={c["id"]:sorted(c["newly_reached_known_food_gaps"]) for c in portfolio["candidate_sites"]}
    if any(not set(s)<=population for s in sets.values()):raise ValueError("Gain outside fixed population")
    return {"city":city["city"],"source_pbf_sha256":portfolio["pbf_sha256"],"all_ids":all_ids,
            "arrival_within_ids":sorted(f["id"] for f in labels if f["arrival_status"]=="within"),
            "baseline_both":portfolio["baseline"]["both_within"],"selected_site_ids":None if selected is None else selected["site_ids"],
            "food_gain_ids_by_site":sets}

def evaluate(registry, ids):
    if ids is None:return {"status":"no_selected_measure","joint_delta":None,"both_after":None,"ids":None}
    missing=sorted(set(ids)-registry["food_gain_ids_by_site"].keys())
    if missing:return {"status":"old_site_not_in_eligible_pool","unavailable_ids":missing,"joint_delta":None,"both_after":None,"ids":ids}
    gains=set().union(*(set(registry["food_gain_ids_by_site"][i]) for i in ids)) if ids else set()
    actual=sorted(gains&set(registry["arrival_within_ids"]))
    return {"status":"calculated_on_this_snapshot","joint_delta":len(actual),"both_after":registry["baseline_both"]+len(actual),
            "ids":ids,"joint_gain_ids":actual,"newly_food_ids":sorted(gains)}

def revise(old,new):
    if old["city"]!=new["city"]:raise ValueError("Use the same city")
    a,b=set(old["all_ids"]),set(new["all_ids"])
    def overlap(a,b):
        d=a|b
        return len(a&b)/len(d) if d else None
    return {"city":new["city"],"old_pbf":old["source_pbf_sha256"],"new_pbf":new["source_pbf_sha256"],
            "landmark_jaccard":overlap(a,b),"entered_ids":sorted(b-a),"left_ids":sorted(a-b),
            "old_on_old":evaluate(old,old["selected_site_ids"]),
            "old_on_new":evaluate(new,old["selected_site_ids"]),"new_on_new":evaluate(new,new["selected_site_ids"]),
            "scope":"Counterfactual model contrast. Changed cohort/snapshot can alter outcomes; not observed effect."}

