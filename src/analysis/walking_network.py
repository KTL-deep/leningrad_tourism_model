"""E07: a conservative pedestrian graph over E03 OSM way/node observations."""

from collections import Counter
import math

import networkx as nx
from pyproj import Geod


METHOD = "e07-walking-v1"
SPEED_M_S = 1.25  # 4.5 km/h, model assumption; no traffic or elevation calibration.
SNAP_LIMIT_M = 50.0  # Conditional attachment only; this is not a measured approach.
_GEOD = Geod(ellps="WGS84")
_WALKABLE = frozenset({
    "footway", "pedestrian", "path", "steps", "track", "living_street", "residential",
    "service", "unclassified", "road", "tertiary", "tertiary_link", "secondary",
    "secondary_link", "primary", "primary_link", "cycleway", "bridleway", "corridor",
})
_EXPLICIT_ONLY = {"cycleway", "bridleway"}
_NEVER = {"motorway", "motorway_link", "construction", "proposed", "raceway", "busway"}
_ALLOW = {"yes", "designated", "permissive", "official"}
_DENY = {"no", "private", "customers", "permit", "destination", "delivery", "agricultural", "forestry"}
_BOTH = {"no", "false", "0"}
_FORWARD = {"yes", "true", "1"}
_OPEN_BARRIERS = {"bollard", "kerb"}


def _coordinate(point):
    if (not isinstance(point, (list, tuple)) or len(point) != 2 or
            any(type(value) not in (int, float) for value in point) or
            not -180 <= point[0] <= 180 or not -90 <= point[1] <= 90):
        raise ValueError("Invalid WGS84 network coordinate")
    return tuple(point)


def geodesic_distance_m(start, end):
    return _GEOD.inv(*start, *end)[2]


def _access(tags, default):
    if any(key in tags for key in ("access:conditional", "foot:conditional", "locked:conditional")):
        return "conditional_access"
    foot = tags.get("foot")
    access = tags.get("access")
    # Explicit pedestrian permission overrides the general access tag.
    if foot in _ALLOW:
        return None
    if foot in _DENY or (foot is None and access in _DENY):
        return "restricted_access"
    if foot is not None or (access is not None and access not in _ALLOW):
        return "unsupported_access"
    return default


def _way_access(tags):
    highway = tags.get("highway")
    if highway in _NEVER or tags.get("area") == "yes" or tags.get("indoor") == "yes":
        return "unsupported_highway"
    if highway not in _WALKABLE and highway not in {"trunk", "trunk_link"}:
        return "unsupported_highway"
    if tags.get("ford") not in (None, "no"):
        return "unverified_ford"
    default = "no_pedestrian_permission" if highway in _EXPLICIT_ONLY | {"trunk", "trunk_link"} else None
    return _access(tags, default)


def _node_access(tags):
    if tags.get("locked") not in (None, "no") or tags.get("ford") not in (None, "no"):
        return "unverified_barrier"
    kind = tags.get("barrier")
    default = None if kind in (None, "no") or kind in _OPEN_BARRIERS else "unverified_barrier"
    return _access(tags, default)


def _directions(tags):
    if any(key in tags for key in (
        "oneway:foot:conditional", "foot:forward:conditional", "foot:backward:conditional",
    )):
        return None
    value = tags.get("oneway:foot")
    if value is None or value in _BOTH:
        forward, backward = True, True
    elif value in _FORWARD:
        forward, backward = True, False
    elif value == "-1":
        forward, backward = False, True
    else:
        return None
    for name in ("foot:forward", "foot:backward"):
        if name in tags and tags[name] not in _ALLOW | _DENY:
            return None
    return forward and tags.get("foot:forward") not in _DENY, backward and tags.get("foot:backward") not in _DENY


def _id(value):
    return type(value) is int and 0 < value < 2**64


def way_records(network):
    """Validate identities against the original OSM references before routing."""
    if (not isinstance(network, dict) or network.get("type") != "FeatureCollection" or
            not isinstance(network.get("features"), list)):
        raise ValueError("Expected OSM network FeatureCollection")
    coords, ways = {}, {}
    for feature in network["features"]:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError("Invalid OSM network feature")
        geom, props = feature.get("geometry"), feature.get("properties")
        if not isinstance(geom, dict) or geom.get("type") != "LineString" or not isinstance(props, dict):
            raise ValueError("Expected OSM way LineString")
        way, refs, tags, points = (props.get("osm_id"), props.get("node_ids"), props.get("tags"),
                                   geom.get("coordinates"))
        if (not _id(way) or props.get("osm_type") != "way" or way in ways or
                feature.get("id") != f"way/{way}" or not isinstance(refs, list) or
                not isinstance(points, list) or len(refs) != len(points) or len(refs) < 2 or
                not isinstance(tags, dict) or
                any(not isinstance(key, str) or not isinstance(value, str) for key, value in tags.items())):
            raise ValueError("Invalid OSM way topology")
        for ref, point in zip(refs, points):
            clean = _coordinate(point)
            if not _id(ref) or coords.setdefault(ref, clean) != clean:
                raise ValueError("Conflicting OSM network node identity or coordinates")
        ways[way] = refs, tags
    return coords, ways


def build_graph(coords, ways, node_tags):
    """Use only consecutive refs; a geometric crossing alone never connects ways."""
    graph = nx.MultiDiGraph()
    exclusions = Counter()
    excluded_nodes = {}
    for ref, tags in node_tags.items():
        reason = _node_access(tags)
        if reason is not None:
            excluded_nodes[ref] = reason
    for way, (refs, tags) in sorted(ways.items()):
        reason = _way_access(tags)
        if reason is not None:
            exclusions[reason] += len(refs) - 1
            continue
        directions = _directions(tags)
        if not directions or not any(directions):
            exclusions["unavailable_pedestrian_direction"] += len(refs) - 1
            continue
        for seq, (u, v) in enumerate(zip(refs, refs[1:])):
            if u in excluded_nodes or v in excluded_nodes:
                exclusions["node_access_or_barrier"] += 1
                continue
            length = geodesic_distance_m(coords[u], coords[v])
            if not math.isfinite(length) or length <= 0:
                exclusions["degenerate_segment"] += 1
                continue
            for ref in (u, v):
                graph.add_node(ref, coordinate=coords[ref])
            edge = dict(osm_id=way, segment=seq, tags=tags, length_m=length,
                        travel_time_s=length / SPEED_M_S)
            if directions[0]:
                graph.add_edge(u, v, key=(way, seq, 1), **edge)
            if directions[1]:
                graph.add_edge(v, u, key=(way, seq, -1), **edge)
    component_sizes = [len(c) for c in nx.weakly_connected_components(graph)]
    return graph, {
        "input_ways": len(ways), "input_nodes": len(coords), "pbf_nodes_with_relevant_tags": len(node_tags),
        "excluded_nodes": dict(sorted(Counter(excluded_nodes.values()).items())),
        "graph_nodes": len(graph), "graph_directed_edges": graph.number_of_edges(),
        "weak_components": len(component_sizes), "largest_component_nodes": max(component_sizes, default=0),
        "excluded_way_segments": dict(sorted(exclusions.items())),
    }


def attach(graph, feature, network_node_ids):
    """Report a mapped network node or a conditional sample-point attachment."""
    props = feature["properties"]
    node = props.get("osm_id") if props.get("osm_type") == "node" else None
    geom = feature["geometry"]
    unknown = {"status": "unknown", "node_id": None, "offset_m": None}
    if _id(node) and node in network_node_ids and node not in graph:
        return {**unknown, "reason": "observed_network_node_unavailable_for_walking"}
    if not geom or geom.get("type") != "Point" or not graph:
        return {**unknown, "reason": "missing_point_or_network"}
    point = _coordinate(geom.get("coordinates"))
    if _id(node) and node in graph:
        if graph.nodes[node]["coordinate"] != point:
            return {**unknown, "reason": "poi_network_coordinate_conflict"}
        return {"status": "mapped_network_node", "node_id": node, "offset_m": 0.0, "reason": None}
    # Bounding box is only a generous prefilter in the study latitudes; all
    # candidates still use geodesic distance and no connector is ever created.
    lat_delta = SNAP_LIMIT_M / 100_000
    lon_delta = lat_delta / max(0.001, math.cos(math.radians(min(90, abs(point[1]) + lat_delta))))
    distance, nearest = min(
        ((geodesic_distance_m(point, (lon, lat)), ref) for ref, (lon, lat) in
         ((ref, attrs["coordinate"]) for ref, attrs in graph.nodes(data=True))
         if abs(lat - point[1]) <= lat_delta and min(abs(lon - point[0]), 360 - abs(lon - point[0])) <= lon_delta),
        default=(math.inf, None),
    )
    if distance > SNAP_LIMIT_M:
        return {**unknown, "reason": "no_walking_node_within_attachment_limit"}
    return {"status": "conditional_nearby_node", "node_id": nearest, "offset_m": round(distance, 3),
            "reason": "approach_and_entrance_not_verified"}


def shortest_walk(graph, origin, destination):
    """Return a path in the modeled graph, with no arbitrary fallback weight."""
    if origin not in graph or destination not in graph:
        return {"status": "unknown", "reason": "endpoint_not_in_walking_graph"}
    for _, _, edge in graph.edges(data=True):
        if any(type(edge.get(key)) not in (int, float) or not math.isfinite(edge[key]) or edge[key] <= 0
               for key in ("travel_time_s", "length_m")):
            raise ValueError("Missing or invalid walking edge weight")
    try:
        seconds, nodes = nx.single_source_dijkstra(graph, origin, target=destination, weight="travel_time_s")
    except nx.NetworkXNoPath:
        return {"status": "unreachable_in_model", "reason": "no_path_in_walking_graph"}
    edges = [min(graph[u][v].values(), key=lambda e: (e["travel_time_s"], e["osm_id"], e["segment"]))
             for u, v in zip(nodes, nodes[1:])]
    return {"status": "estimated", "reason": None, "length_m": round(sum(e["length_m"] for e in edges), 3),
            "time_s": round(seconds, 3), "node_ids": nodes,
            "way_ids": [e["osm_id"] for e in edges],
            "coordinates": [list(graph.nodes[node]["coordinate"]) for node in nodes]}
