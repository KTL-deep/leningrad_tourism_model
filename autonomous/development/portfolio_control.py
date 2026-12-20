"""Same-cardinality independent ranking control for a validated city portfolio."""
from development.release_evidence import need


def evaluate(doc):
    need(doc.get("schema_version")==1 and isinstance(doc.get("candidate_sites"),list),
         "Expected a V3 portfolio artifact")
    candidates = doc["candidate_sites"]
    gains = {}
    for feature in doc["map"]["features"]:
        p=feature.get("properties",{})
        if "baseline_food" not in p:
            continue
        need(p.get("baseline_food") in {"beyond","no_path"} and p.get("baseline_arrival") in
             {"within","unknown","beyond","no_path"} and p["id"] not in gains,
             "Unexpected gain marker or alias")
        gains[p["id"]]=p["baseline_arrival"]=="within"
    sites={}
    for c in candidates:
        ident=c["id"]
        need(isinstance(ident,str) and ident not in sites and isinstance(c.get("newly_reached_known_food_gaps"),list),
             "Invalid or duplicate candidate")
        covered=set(c["newly_reached_known_food_gaps"])
        need(len(covered)==len(c["newly_reached_known_food_gaps"]) and covered<=gains.keys(),"Unbound candidate gain")
        scores=c["single_site_coverage"]
        need(scores["both_within"]["delta"]==sum(gains[p] for p in covered)
             and scores["food_within"]["delta"]==len(covered),"Candidate benefit disagrees with source markers")
        sites[ident]=covered
    ranked=sorted((i for i in sites if sites[i]),
                  key=lambda i:(-sum(gains[p] for p in sites[i]),-len(sites[i]),i))

    def measures(ids):
        selected=set().union(*(sites[i] for i in ids))
        return {"site_ids":list(ids),"both_within_delta":sum(gains[p] for p in selected),
                "food_within_delta":len(selected),"gains":selected}

    result=[]
    for p in doc["packages"]:
        if p["kind"]!="hypothetical_food_service":
            continue
        ids=p["site_ids"]
        need(isinstance(ids,list) and 0<len(ids)<=len(ranked)
             and len(ids)==len(set(ids)) and set(ids)<=sites.keys(),"Unexpected package sites")
        selected=measures(ids)
        independent=measures(ranked[:len(ids)])
        need(set(p["newly_reached_known_food_gaps"])==selected.pop("gains")
             and p["coverage"]["both_within"]["delta"]==selected["both_within_delta"]
             and p["coverage"]["food_within"]["delta"]==selected["food_within_delta"],"Package overlap/coverage is inconsistent")
        independent.pop("gains")
        result.append({"package":p["id"],"same_number_of_sites":len(ids),"joint":selected,
                       "independent_ranking":independent,
                       "joint_minus_independent_both":selected["both_within_delta"]-independent["both_within_delta"],
                       "joint_minus_independent_food":selected["food_within_delta"]-independent["food_within_delta"]})
    return {"city":doc["city"],"source_run_id":doc["source_run_id"],
            "scope":"same_count_not_same_financial_budget; independent ranking chooses once, then union recalculates overlap",
            "packages":result}
