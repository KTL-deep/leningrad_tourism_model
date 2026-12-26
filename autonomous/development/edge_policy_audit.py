"""Shadow comparison of frozen pedestrian access and a conservative policy.

No access to a PBF or publishing path. CLI consumes a verified JSONL network layer.
A way-only audit is not proof of node-level or physical accessibility.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

import networkx as nx

from src.analysis import walking_network as walking

SCHEMA = "edge-policy-diff-v1"
FROZEN_NODE_KEYS = frozenset(("access","foot","barrier","locked","ford",
                              "access:conditional","foot:conditional","locked:conditional"))
FOCUS = frozenset(("access","foot","construction","ford","locked","barrier","highway",
                   "access:conditional","foot:conditional","locked:conditional","oneway:foot",
                   "foot:forward","foot:backward","oneway:foot:conditional","foot:forward:conditional",
                   "foot:backward:conditional"))


def shared_safety_gate(tags):
    """Mode-independent physical restrictions before mode-specific access.

    Returns (state, reason) or None; unknown does not mean safe to traverse.
    Kept separate from access permissions (foot=official may override access=private).
    """
    if tags.get("highway") in ("construction","proposed") or tags.get("construction") not in (None,"no",""):
        return "excluded", "construction_or_proposed"
    if tags.get("locked") in ("yes","true","1"):
        return "excluded", "locked"
    if tags.get("locked") not in (None,"no","false","0",""):
        return "unknown", "unknown_lock_state"
    if "locked:conditional" in tags:
        return "unknown", "conditional_lock_state"
    if tags.get("highway") == "ford" or tags.get("ford") not in (None,"no",""):
        return "unknown", "ford_unverified"
    return None


def _state(reason):
    if reason is None:
        return "admitted_model", "admitted_by_mode_rules"
    if reason == "restricted_access":
        return "excluded", reason
    if reason in ("unsupported_highway","degenerate_segment","direction_disallowed"):
        return "excluded", reason
    return "unknown", reason


def _frozen_way(tags, direction):
    reason = walking._way_access(tags)
    if reason is None:
        directions = walking._directions(tags)
        if directions is None:
            reason = "unknown_direction"
        elif not directions[0 if direction == 1 else 1]:
            reason = "direction_disallowed"
    return _state(reason)


def _frozen_node(tags):
    # The actual PBF scan in the existing workflow retained exactly these keys.
    return _state(walking._node_access({k:v for k,v in tags.items() if k in FROZEN_NODE_KEYS}))


def evaluate_segment(way_tags, origin_tags, destination_tags, direction, *, valid_length=True):
    """Two policy decisions with evidence location. No topology or cost changes."""
    if direction not in (1,-1):
        raise ValueError("Invalid directed segment")
    old_nodes = (_frozen_node(origin_tags), _frozen_node(destination_tags))
    old = _frozen_way(way_tags,direction)
    location = "way"
    if old[0] == "admitted_model":
        for loc, n in zip(("origin_node","destination_node"),old_nodes):
            if n[0] != "admitted_model":
                old,location=n,loc
                break
    if old[0] == "admitted_model" and not valid_length:
        old,location=("excluded","degenerate_segment"),"geometry"
    current={"state":old[0],"reason":old[1],"location":location}
    proposed = current.copy()
    # Only remove arcs actually admitted before. If already excluded/unknown,
    # preserve the frozen reason and avoid claiming a second effect from overlap.
    if old[0] == "admitted_model":
        for loc,tags in (("way",way_tags),("origin_node",origin_tags),("destination_node",destination_tags)):
            if (r := shared_safety_gate(tags)) is not None:
                proposed={"state":r[0],"reason":r[1],"location":loc}
                break
    return current,proposed


def _quality(graph):
    sizes = [len(c) for c in nx.weakly_connected_components(graph)]
    return {"graph_nodes":len(graph),"graph_directed_edges":graph.number_of_edges(),
            "weak_components":len(sizes),"largest_component_nodes":max(sizes,default=0)}


def audit_edge_policy(network, node_tags=None, *, source=None):
    """Compare potential directions and two immutable network representations.

    node_tags=None means unavailable. Supplied mapping must originate in the
    same verified snapshot; caller certifies scan coverage. No POI is reattached.
    """
    coords, ways = walking.way_records(network)
    if node_tags is not None:
        if not isinstance(node_tags, dict) or any(
            type(k) is not int or k not in coords or not isinstance(t,dict) or
            any(not isinstance(a,str) or not isinstance(b,str) for a,b in t.items()) for k,t in node_tags.items()):
            raise ValueError("Node tags must match extracted OSM network identities")
    supplied = node_tags or {}
    frozen_tags = {k:{a:b for a,b in t.items() if a in FROZEN_NODE_KEYS}
                   for k,t in supplied.items() if any(a in FROZEN_NODE_KEYS for a in t)}
    graph, historical = walking.build_graph(coords,ways,frozen_tags)
    before, after, transition = Counter(), Counter(), Counter()
    changes, removed, surviving_nodes = [], set(), set()
    for wid,(refs,tags) in sorted(ways.items()):
        for seq,(x,y) in enumerate(zip(refs,refs[1:])):
            # Only check length for cases which the actual graph omitted.
            length_valid = (graph.has_edge(x,y,(wid,seq,1)) or graph.has_edge(y,x,(wid,seq,-1)) or
                            walking.geodesic_distance_m(coords[x],coords[y]) > 0)
            for direction,u,v in ((1,x,y),(-1,y,x)):
                key=(wid,seq,direction)
                a,b=evaluate_segment(tags,supplied.get(u,{}),supplied.get(v,{}),direction,
                                     valid_length=length_valid)
                has=graph.has_edge(u,v,key)
                if (a["state"]=="admitted_model") != has:
                    # Do not silently diverge if raw graph semantics evolve.
                    raise ValueError(f"Frozen policy explanation disagrees with graph: {key}")
                before[(a["state"],a["reason"])] += 1
                after[(b["state"],b["reason"])] += 1
                transition[(a["state"],b["state"])] += 1
                if has and b["state"]=="admitted_model":
                    surviving_nodes.update((u,v))
                if a != b:
                    removed.add((u,v,key))
                    changes.append({"way_id":wid,"segment":seq,"direction":direction,"origin":u,"destination":v,
                                    "current":a,"proposed":b,"length_m":graph[u][v][key]["length_m"],
                                    "way_tags":{k:x for k,x in tags.items() if k in FOCUS},
                                    "origin_tags":{k:x for k,x in supplied.get(u,{}).items() if k in FOCUS},
                                    "destination_tags":{k:x for k,x in supplied.get(v,{}).items() if k in FOCUS}})
    strict=nx.subgraph_view(graph,filter_node=lambda u:u in surviving_nodes,
                            filter_edge=lambda u,v,key:(u,v,key) not in removed)
    baseline={k:historical[k] for k in ("graph_nodes","graph_directed_edges","weak_components","largest_component_nodes")}
    proposal=_quality(strict) if removed else baseline.copy()
    if proposal["graph_directed_edges"] != baseline["graph_directed_edges"]-len(removed):
        raise ValueError("Strict graph edge count mismatch")
    def counts(counter):
        return [{"state":s,"reason":r,"potential_directions":n} for (s,r),n in sorted(counter.items())]
    return {"schema":SCHEMA,"source":source,
            "scope":"supplied_network_nodes_and_ways" if node_tags is not None else "provisional_ways_only",
            "status":"modeled_comparison" if node_tags is not None else "provisional_way_only_comparison",
            "tag_coverage":{"network_way_count":len(ways),"network_node_count":len(coords),
                            "supplied_relevant_node_count":len(supplied) if node_tags is not None else None,
                            "ways_by_tag":{tag:sum(tag in t for _,t in ways.values()) for tag in sorted(FOCUS)},
                            "supplied_nodes_by_tag":({tag:sum(tag in t for t in supplied.values()) for tag in sorted(FOCUS)}
                                                      if node_tags is not None else None)},
            "node_tag_scope":"caller_supplied_same_snapshot_scan" if node_tags is not None else "not_supplied",
            "before":{"policy":walking.METHOD,"graph":baseline,"potential_direction_counts":counts(before),
                      "frozen_graph_quality":historical},
            "after":{"policy":"walking-shadow-physical-gate-v1","graph":proposal,"potential_direction_counts":counts(after)},
            "delta_graph":{k:proposal[k]-v for k,v in baseline.items()},
            "transitions":[{"before":a,"after":b,"potential_directions":n} for (a,b),n in sorted(transition.items())],
            "changed_directions":changes,
            "changed_directed_length_m":round(sum(x["length_m"] for x in changes),3),
            "potential_directions":2*sum(len(refs)-1 for refs,_ in ways.values()),
            "limitations":["Directed potential segments counted, not trips or distinct street length.",
                           "Unknown access excluded from model, not proven closed in reality.",
                           "No additive grade crossings, entrance links or field validation.",
                           "Frozen node scan does not include highway/construction; these new node restrictions apply only if supplied in an enhanced scan.",
                           "No regional car routing, turn rules, or timetable recomputation; shared physical gate is a prerequisite only.",
                           "No POI accessibility or whole-trip delta unless separately recalculated on a verified policy-specific graph."]}


def audit_verified_layer(path, expected_sha256, *, node_tags=None, source=None):
    path=Path(path)
    h=hashlib.sha256()
    features=[]
    with path.open("rb") as f:
        for line in f:
            h.update(line)
            features.append(json.loads(line))
    if h.hexdigest()!=expected_sha256:
        raise ValueError("Network layer SHA256 mismatch")
    evidence=dict(source or {},network_sha256=h.hexdigest())
    return audit_edge_policy({"type":"FeatureCollection","features":features},node_tags,source=evidence)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network",type=Path,required=True)
    parser.add_argument("--network-sha256",required=True)
    parser.add_argument("--out",type=Path,required=True)
    opts=parser.parse_args()
    result=audit_verified_layer(opts.network,opts.network_sha256)
    with opts.out.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(result,f,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)
        f.write("\n")


if __name__=="__main__":
    main()
