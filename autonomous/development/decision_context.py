"""Join the published node passport and the frozen directed sample to the UI evidence."""
from development.poi_quality import DIRECT, KNOWN_AXIS
from development.node_context import build_node_context, write_context
from development.cohort_registry import assess_on_graph

def attach_sensitivity(rows):
    """Filter baseline B attachments; not a new network snap or an entrance survey."""
    bs=[r for r in rows if r["role"]=="attraction"]
    results=[]
    for label,cap in (("original",None),("offset_le_50m",50),("offset_le_25m",25),("on_graph_node_only",0)):
        keep=[]
        for r in bs:
            direct=r["attachment"]==DIRECT
            accept=r["attached"] and (cap is None or (direct if cap==0 else
                            r["offset_m"] is not None and r["offset_m"]<=cap))
            if accept:keep.append(r)
        known=[r for r in keep if all(r[a] in KNOWN_AXIS for a in ("arrival_axis","food_axis"))]
        results.append({"attachment_filter":label,"denominator":len(bs),"retained":len(keep),"classified":len(known),
            "both_within":sum(r["arrival_axis"]==r["food_axis"]=="within" for r in known),"outside_or_unknown":len(bs)-len(known),
            "scope":"frozen B attachment filter only; A/C snapping not recalculated; not verified entrances"})
    return results

def write_evidence(city,portfolio,trip,regional,path,*,cache=None,pbf=None):
    if (cache is None)!=(pbf is None): raise ValueError("Both input PBF and layer cache required")
    g=None
    if cache is not None:
        import development_workflow as dev
        layers=dev.portfolio.load_bound_layers(city,[cache],dev.runner)
        coords,ways=dev.walking.way_records(layers["network"])
        g,quality=dev.walking.build_graph(coords,ways,dev.pipeline._node_tags(pbf,coords))
        if quality!=city["graph_quality"]:raise ValueError("Frozen city graph invariants differ")
    ctx=build_node_context(city,portfolio,trip,regional,
        poi_layer=(cache/"layers"/city["cache_identity"]/"poi.features") if cache is not None else None)
    if g is not None:ctx["case_registry"]=assess_on_graph(ctx["case_registry"],g)
    write_context(ctx,path)
    from development.fixed_sample import evaluate_fixed_sample
    from development.protocol import Profile
    from development.report_export import write_json, write_csv
    from development.revision import site_registry
    write_json(path/"site-registry.json",site_registry(city,portfolio))
    sample=evaluate_fixed_sample(ctx,g,portfolio,Profile(**trip["profile"]))
    from development.timeline_evidence import operational, timeline
    for row in sample["results"]:
        for group in ("models","ablations","window_relaxations"):
            for value in row[group].values():
                # Keep the original engine value and expose a separately named,
                # deliberately nullable claim about modeled operating time.
                value.update(operational(value))
    write_json(path/"trip-timeline.json",timeline(trip))
    write_json(path/"sample-trips.json",sample)
    write_csv(path/"sample-trips.csv", [dict(case_id=row["id"],a=row["origin_id"],b=row["destination_id"],group=group,mode=mode,**val)
        for row in sample["results"] for group in ("models","ablations","window_relaxations") for mode,val in row[group].items()])
    metrics=ctx["metrics"]
    return {"city":city["city"],"landmarks":len(metrics["all_ids"]),"attached":len(metrics["attached_ids"]),
            "direct":len(metrics["direct_ids"]),"conditional":len(metrics["conditional_ids"]),
            "known":metrics["coverage"]["both_within"]["n_known"],"both":metrics["coverage"]["both_within"]["n_within"],
            "registered_cases":len(ctx["case_registry"]["selected"]),"physical_graph_rebuilt":g is not None,
            "known_road_records":len(ctx["connections"]["records"]),"outer_poi_inventory":ctx["poi_quality"]["external_belt_inventory"],
            "attachment_sensitivity":attach_sensitivity(ctx["poi_quality"]["rows"])}

