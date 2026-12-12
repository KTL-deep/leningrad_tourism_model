"""Form a city experiment from extracted publications and mapped objects."""

from datetime import date
import hashlib
import re

from shapely.geometry import Point, shape

from src.analysis import walking_network as walking
from src.etl.adapters.scenario_sources import normalized


def _tags(feature):
    return feature["properties"].get("tags", {})


def _xy(feature):
    geometry = feature.get("geometry")
    return geometry["coordinates"] if geometry and geometry.get("type") == "Point" else None


def _key(text):
    return hashlib.sha256(normalized(text).encode()).hexdigest()[:14]


def _stem(token):
    for suffix in ("ового", "овых", "евых", "овые", "евые", "ого", "ых", "ые", "ей", "ия", "у", "а", "ы", "о"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[:-len(suffix)]
    return token


def _name_parts(name):
    words = re.findall(r"[а-яa-z0-9]+", normalized(name or ""))
    return tuple(_stem(w) for w in words)


def _position(feature):
    props = feature["properties"]
    return (0 if props.get("location_precision") == "exact_source" else 1, feature["id"])


def _named_city_objects(features, city_geometry):
    city = shape(city_geometry)
    return [f for f in features.values() if _xy(f) is not None and city.covers(Point(_xy(f)))]


def _best_named(features, name, *, museum=False):
    wanted = _name_parts(name)
    if not wanted:
        return None
    matches = [
        f for f in features if _name_parts(_tags(f).get("name")) == wanted
        and (_tags(f).get("tourism") == "museum" if museum else _tags(f).get("tourism") != "information")
    ]
    if not matches:
        return None
    # Name-only matches on opposite sides of a city are not the same object.
    if any(walking.geodesic_distance_m(_xy(a), _xy(b)) > 150 for a in matches for b in matches):
        return None
    return min(matches, key=_position)


def _point(feature, graph, nodes, name, role, binding, evidence=None):
    if feature is None:
        source_id, point = None, None
        attachment = {"status": "unknown", "node_id": None, "offset_m": None, "reason": "no_unambiguous_spatial_match"}
    else:
        source_id, point = feature["id"], _xy(feature)
        attachment = walking.attach(graph, feature, nodes)
    return {"id": source_id, "name": name, "role": role, "point": point, "attachment": attachment,
            "binding": binding if feature is not None else "unlocated", "evidence": evidence or {}}


def _scheduled_state(periods, day):
    current = [p for p in periods if date.fromisoformat(p["start"]) <= day <= date.fromisoformat(p["end"])]
    names = sorted({name for p in current for name in p["toilets"]}, key=normalized)
    # A missing window or disagreement among overlapping documents is unknown.
    windows = {}
    for name in names:
        values = [p["toilets"][name] for p in current if name in p["toilets"]]
        windows[name] = values[0] if values and all(value == values[0] for value in values) else None
    bounds = [max(p["start"] for p in current), min(p["end"] for p in current)] if current else None
    return windows, bounds, sorted({p["source_url"] for p in current})


def _wc_match(wcs, landmark, maximum_m, margin_m):
    if landmark is None:
        return None, None, "named_landmark_not_unambiguous"
    ranked = sorted((walking.geodesic_distance_m(_xy(landmark), _xy(f)), f["id"], f) for f in wcs)
    if not ranked or ranked[0][0] > maximum_m:
        return None, None, "no_mapped_toilet_near_landmark"
    if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < margin_m:
        return None, None, "several_plausible_mapped_toilets"
    return ranked[0][2], round(ranked[0][0], 2), None


def _actions(policy, periods, windows, day, park_window, place_info):
    if not park_window:
        return []
    output = []
    open_peers = [v for v in windows.values() if v]
    if open_peers:
        current_start, current_end = max(v[0] for v in open_peers), min(v[1] for v in open_peers)
    for key, window in windows.items():
        name = place_info[key]["evidence"]["official_landmark_name"]
        if window:
            end = min(window[1] + policy["max_service_extension_minutes"], park_window[1])
            proposal = [window[0], end]
            could_cover_evening = any(window[1] <= minute < end for minute in policy["observation_minutes"])
            if not (end > window[1] and could_cover_evening):
                continue
            group, title = "existing", f"Продлить работу: туалет у {name} до {end // 60:02d}:{end % 60:02d}"
            reason, phase = "Опубликованное время закрытия раньше окончания работы парка.", 1
        elif window == [] and open_peers:
            history = sorted((p for p in periods if date.fromisoformat(p["end"]) < day and p["toilets"].get(name)),
                             key=lambda p: p["end"], reverse=True)
            if not history:
                continue
            prior = history[0]["toilets"][name]
            if any(p["end"] == history[0]["end"] and p["toilets"][name] != prior for p in history):
                continue
            proposal = [max(current_start, prior[0], park_window[0]), min(current_end, prior[1], park_window[1])]
            if proposal[1] <= proposal[0]:
                continue
            group, title = "restore_service", f"Проверить возобновление работы: туалет у {name}"
            reason, phase = "Точка закрыта сейчас, но работала в предыдущем опубликованном периоде.", 2
        else:
            continue
        output.append({"id": "M" + str(len(output) + 1), "group": group, "facility": key,
                       "desired_window": proposal, "title": title, "phase": phase, "diagnosis": reason})
        if len(output) >= policy["max_services_for_experiment"]:
            break
    return output


def discover_crossings(network, evidence, city_geometry):
    city = shape(city_geometry)
    results = []
    records = evidence["sources"]["pages"]
    for fact in evidence["closed_crossings"]:
        matches = [f for f in network["features"]
                   if _name_parts(_tags(f).get("name")) == _name_parts(fact["name"])
                   and _tags(f).get("bridge") not in (None, "no")
                   and city.intersects(shape(f["geometry"]))]
        match = matches[0] if len(matches) == 1 else None
        results.append({"id": "closed_" + _key(fact["name"]), "name": fact["name"],
                        "status": "blocked" if match else "unknown", "type": "published_operating_restriction",
                        "action": "Провести посетителей через " + fact["name"],
                        "source": records[fact["source_url"]], "geometry": match["geometry"] if match else None,
                        "way": match["properties"]["osm_id"] if match else None,
                        "scope": "Связь по названию моста и геометрии OSM." if match else
                                 "Опубликовано закрытие, однозначная линия OSM не установлена."})
    return results


def create_design(view, features, graph, nodes, evidence, policy, day):
    """No city-specific place IDs, schedules, routes or proposed measures are inputs."""
    city_geometry = view["collection"]["study_area"]["request_geometry"]
    city_features = _named_city_objects(features, city_geometry)
    wcs = [f for f in city_features if _tags(f).get("amenity") == "toilets"
           and _tags(f).get("access") not in {"private", "no"}
           and _tags(f).get("disused") != "yes"]
    published = evidence["visiting"]
    parks = [value for key, value in published.items() if "парк" in key.split()]
    # Do not apply a different park's hours to an operator-wide order.
    park = parks[0] if len(parks) == 1 else None
    park_window = park["window"] if park else None
    operating, period, order_urls = _scheduled_state(evidence["periods"], day)
    places, base, by_facility = {}, {}, {}
    samples, visiting, museums = [], {}, []
    for name, hours in operating.items():
        wc_key = "wc_" + _key(name)
        landmark = _best_named(city_features, name)
        facility, distance, reason = _wc_match(wcs, landmark, policy["max_wc_landmark_distance_m"],
                                               policy["min_wc_distance_margin_m"])
        places[wc_key] = _point(facility, graph, nodes, "Туалет у " + name, "service", "name_and_nearest_osm_toilet",
                                {"official_landmark_name": name, "landmark_osm_id": landmark["id"] if landmark else None,
                                 "distance_to_landmark_m": distance, "spatial_issue": reason, "orders": order_urls})
        base[wc_key] = hours
        if facility is not None:
            by_facility.setdefault(facility["id"], []).append(wc_key)
        if landmark:
            ref = "landmark_" + _key(name)
            places[ref] = _point(landmark, graph, nodes, _tags(landmark)["name"], "park_landmark", "osm_named_landmark")
            samples.append(ref)
            visiting[ref] = (park_window, None)
    for linked in by_facility.values():
        if len(linked) > 1:
            for ref in linked:
                places[ref] = _point(None, graph, nodes, places[ref]["name"], "service", "unlocated",
                                     {**places[ref]["evidence"], "spatial_issue": "same_osm_toilet_for_several_official_names"})
    for key, item in sorted(published.items()):
        museum = _best_named(city_features, item["name"], museum=True)
        if museum is None:
            continue
        ref = "museum_" + _key(key)
        places[ref] = _point(museum, graph, nodes, item["name"], "museum", "osm_named_museum",
                             {"opening_hours_url": item["source_url"]})
        visiting[ref] = ([] if day.weekday() in item["regular_closed_weekdays"] else item["window"], item["last_admission"])
        museums.append(ref)
        if len(museums) >= policy["max_museums_for_trips"]:
            break
    if not places:
        # Keep independent OSM service diagnostics available when there is no
        # supported publisher. A mapped object alone does not establish hours.
        mapped = [f for f in city_features if _tags(f).get("tourism") in {"museum", "attraction"}
                  and _tags(f).get("name")]
        seen = set()
        for feature in sorted(mapped, key=lambda f: (_tags(f).get("tourism") != "museum", _position(f))):
            name = _tags(feature)["name"]
            if normalized(name) in seen:
                continue
            seen.add(normalized(name))
            ref = "mapped_" + _key(feature["id"])
            places[ref] = _point(feature, graph, nodes, name, "mapped_landmark", "osm_observation_only")
            if len(places) == 4:
                break
    arrivals = []
    for feature in city_features:
        tags = _tags(feature)
        label = tags.get("name", "")
        if tags.get("railway") != "station" or not label or "товарн" in normalized(label) or not museums:
            continue
        distance = min(walking.geodesic_distance_m(_xy(feature), places[k]["point"]) for k in museums)
        if distance <= policy["max_station_distance_to_museums_m"]:
            arrivals.append((distance, feature["id"], feature))
    stations = []
    for _, _, feature in sorted(arrivals)[:2]:
        ref = "station_" + _key(feature["id"])
        places[ref] = _point(feature, graph, nodes, _tags(feature)["name"], "arrival", "osm_railway_station")
        stations.append(ref)
    trips = []
    if stations and museums:
        stops = [[stations[0], 0], [museums[0], policy["museum_visit_minutes"]]]
        if len(museums) > 1:
            stops.append([museums[1], policy["secondary_museum_visit_minutes"]])
        stops.append([stations[-1], 0])
        trips.append((stops, policy["museum_trip_start_minute"], policy["museum_trip_budget_minutes"]))
        if samples:
            trips.append((stops[:2] + [[samples[0], 0]], policy["museum_trip_start_minute"], policy["museum_trip_budget_minutes"]))
    if len(samples) >= 2 and operating:
        for i, minute in enumerate((min(policy["observation_minutes"]), max(policy["observation_minutes"]))):
            trips.append(([[samples[i % len(samples)], 0], ["$wc", policy["toilet_visit_minutes"]],
                           [samples[(i + 1) % len(samples)], 0]], minute, policy["park_trip_budget_minutes"]))
    profiles = [{"id": f"T{index}", "name": " → ".join(places[r]["name"] if r != "$wc" else "туалет" for r, _ in stops),
                 "stops": stops, "start_minute": start, "budget_minute": limit}
                for index, (stops, start, limit) in enumerate(trips, 1)]
    return {"places": places, "visiting": visiting, "base": base, "period": period,
            "actions": _actions(policy, evidence["periods"], base, day, park_window, places),
            "service_sample": {"anchors": samples, "minutes": policy["observation_minutes"],
                               "primary_limit_minutes": policy["walking_threshold_minutes"],
                               "sensitivity_limit_minutes": policy["sensitivity_threshold_minutes"],
                               "visit_minutes": policy["toilet_visit_minutes"]},
            "walking_trips": profiles, "budget_staffed_hours": policy["budget_added_service_hours_per_day"],
            "city_role": ("Музейно-парковый узел с железнодорожными пунктами прибытия."
                          if stations and museums and samples else "Недостаточно данных для подтверждения роли узла.")}
