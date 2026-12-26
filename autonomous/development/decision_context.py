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

def extended_osm_nodes(pbf,coords,*,seconds_limit=360):
    """One bounded PBF scan for frozen and new policies; retain no unrelated nodes."""
    import time, osmium
    from development.edge_policy_audit import FOCUS
    deadline=time.monotonic()+seconds_limit;values={}
    source=osmium.FileProcessor(osmium.io.File(str(pbf),"pbf"),osmium.osm.NODE)
    for node in source.with_filter(osmium.filter.KeyFilter(*sorted(FOCUS))):
        if time.monotonic()>deadline:raise ValueError("Audit node tag scan exceeded limit")
        if node.id not in coords:continue
        if (node.location.lon,node.location.lat)!=coords[node.id] or node.id in values:raise ValueError("Audit node does not agree with frozen topology")
        values[node.id]={k:v for k,v in node.tags if k in FOCUS}
    if time.monotonic()>deadline:raise ValueError("Audit node tag scan exceeded limit")
    return values

def write_evidence(city,portfolio,trip,regional,path,*,cache=None,pbf=None):
    if (cache is None)!=(pbf is None): raise ValueError("Both input PBF and layer cache required")
    g=None
    edge={"status":"not_computed","reason":"original PBF/layer not supplied","delta_graph":None}
    if cache is not None:
        import development_workflow as dev
        layers=dev.portfolio.load_bound_layers(city,[cache],dev.runner)
        coords,ways=dev.walking.way_records(layers["network"])
        from development.edge_policy_audit import audit_edge_policy, FROZEN_NODE_KEYS, FOCUS
        tags=extended_osm_nodes(pbf,coords)
        edge=audit_edge_policy(layers["network"],tags,source={"pbf_sha256":city["sources"]["pbf"]["sha256"],
            "network_sha256":city["sources"]["network"]["sha256"],"city":city["city"],"node_scan_keys":sorted(FOCUS)})
        base_tags={i:{k:v for k,v in t.items() if k in FROZEN_NODE_KEYS} for i,t in tags.items() if set(t)&FROZEN_NODE_KEYS}
        g,quality=dev.walking.build_graph(coords,ways,base_tags)
        if edge["before"]["frozen_graph_quality"]!=quality:raise ValueError("Edge audit did not reproduce frozen graph")
        if quality!=city["graph_quality"]:raise ValueError("Frozen city graph invariants differ")
    ctx=build_node_context(city,portfolio,trip,regional,
        poi_layer=(cache/"layers"/city["cache_identity"]/"poi.features") if cache is not None else None)
    if g is not None:ctx["case_registry"]=assess_on_graph(ctx["case_registry"],g)
    write_context(ctx,path)
    from development.fixed_sample import evaluate_fixed_sample
    from development.protocol import Profile
    from development.report_export import write_json, write_csv
    from development.revision import site_registry
    write_json(path/"edge-policy-diff.json",edge)
    write_json(path/"site-registry.json",site_registry(city,portfolio))
    sample=evaluate_fixed_sample(ctx,g,portfolio,Profile(**trip["profile"]))
    if g is not None:
        removed={(r["origin"],r["destination"],(r["way_id"],r["segment"],r["direction"])) for r in edge["changed_directions"]}
        if removed:
            import networkx as nx
            strict=nx.subgraph_view(g,filter_edge=lambda u,v,k:(u,v,k) not in removed)
            strict_sample=evaluate_fixed_sample(ctx,strict,portfolio,Profile(**trip["profile"]))
        else:
            strict_sample=sample
        if strict_sample["selected_ids"]!=sample["selected_ids"]:raise ValueError("Policy changed registered case IDs")
        links=[{"case":a["id"],"old_status":a["models"]["S0"]["status"],"strict_status":b["models"]["S0"]["status"],
                "old_lower_bound_seconds":a["models"]["S0"]["structural_min_seconds"],
                "strict_lower_bound_seconds":b["models"]["S0"]["structural_min_seconds"]}
               for a,b in zip(sample["results"],strict_sample["results"],strict=True)]
        write_json(path/"edge-policy-trip-delta.json",{"status":"strict_shadow_not_adopted","fixed_pairs":links,
            "note":"Unchanged baseline POI attachment; no new entrances or resnapping. A retained isolated graph node may have no route."})
    else:
        write_json(path/"edge-policy-trip-delta.json",{"status":"not_computed","reason":"physical graph not supplied","fixed_pairs":None})
    from development.timeline_evidence import operational, timeline
    for row in sample["results"]:
        for group in ("models","ablations","window_relaxations"):
            for value in row[group].values():
                # Keep the original engine value and expose a separately named,
                # deliberately nullable claim about modeled operating time.
                value.update(operational(value))
    write_json(path/"trip-timeline.json",timeline(trip,city["methodology"]["walking_speed_m_s"]))
    write_json(path/"sample-trips.json",sample)
    write_csv(path/"sample-trips.csv", [dict(case_id=row["id"],a=row["origin_id"],b=row["destination_id"],group=group,mode=mode,**val)
        for row in sample["results"] for group in ("models","ablations","window_relaxations") for mode,val in row[group].items()])
    metrics=ctx["metrics"]
    mapped=sample["map_cases"] if g is not None else []
    return {"map_cases":mapped,"city":city["city"],"landmarks":len(metrics["all_ids"]),"attached":len(metrics["attached_ids"]),
            "direct":len(metrics["direct_ids"]),"conditional":len(metrics["conditional_ids"]),
            "known":metrics["coverage"]["both_within"]["n_known"],"both":metrics["coverage"]["both_within"]["n_within"],
            "directed_edges_removed_by_shadow":-edge["delta_graph"]["graph_directed_edges"] if edge["delta_graph"] is not None else None,
            "registered_cases":len(ctx["case_registry"]["selected"]),"physical_graph_rebuilt":g is not None,
            "known_road_records":len(ctx["connections"]["records"]),"outer_poi_inventory":ctx["poi_quality"]["external_belt_inventory"],
            "attachment_sensitivity":attach_sensitivity(ctx["poi_quality"]["rows"])}

