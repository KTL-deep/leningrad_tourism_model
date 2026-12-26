"""Compare a saved Sites regional page to a freshly generated local audit page."""
from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path


class BundleReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.payload = []

    def handle_starttag(self, tag, attrs):
        self.active = tag == "script" and dict(attrs).get("id") == "regional-data"
        if self.active and self.payload:
            raise ValueError("Multiple regional data blocks")

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.payload.append(data)


def read_page(path):
    reader = BundleReader()
    reader.feed(path.read_text(encoding="utf-8-sig"))
    if not reader.payload:
        raise ValueError(f"No regional calculation found: {path.name}")
    return json.loads("".join(reader.payload))


def section_differences(a, b):
    """Report changed fields including geometry/IDs, with bounded diagnostic output."""
    found = []
    def walk(left, right, path):
        if len(found) >= 80 or left == right:
            return
        if type(left) is not type(right):
            found.append(path); return
        if isinstance(left, dict):
            for key in sorted(left.keys() | right.keys()):
                if key not in left or key not in right:
                    if len(found) < 80: found.append(path + "/" + key)
                else:
                    walk(left[key], right[key], path + "/" + key)
        elif isinstance(left, list):
            if len(left) != len(right):
                found.append(path + "/length")
            for idx, (x, y) in enumerate(zip(left, right)):
                walk(x, y, path + "/" + str(idx))
        else:
            found.append(path)
    walk(a,b,"")
    return found

def compare(old, new):
    def cities(bundle):
        return {r["id"]: r for r in bundle["cities"]}

    def packages(bundle):
        return {r["city_id"]: {p["id"]: p["coverage"] for p in r["packages"]}
                for r in bundle["portfolios"]["cities"]}

    def roads(bundle):
        return {(r["origin"], r["destination"]): (r["status"], r.get("distance_m"), r.get("geometry"))
                for r in bundle["regional"]["pairs"]}

    prior, current = cities(old), cities(new)
    old_packages, new_packages = packages(old), packages(new)
    changed = {}
    for city in sorted(prior.keys() | current.keys()):
        a, b = prior.get(city, {}), current.get(city, {})
        changes = {key: {"site": a.get(key), "new": b.get(key)}
                   for key in ("cohort", "individual_scenarios", "pairs_sampled", "boundary_id", "network_sha256")
                   if a.get(key) != b.get(key)}
        if old_packages.get(city) != new_packages.get(city):
            changes["package_coverage"] = {"site": old_packages.get(city), "new": new_packages.get(city)}
        if changes:
            changed[city] = changes
    old_road, new_road = roads(old), roads(new)
    source = {key: old.get(key) == new.get(key) for key in ("pbf_sha256", "snapshot", "method", "thresholds")}
    return {
        "all_fields_equal": old == new, "changed_paths_first_80": section_differences(old,new),
        "same_source": source, "cities_in_site": sorted(prior), "cities_in_new_run": sorted(current),
        "cities_changed": changed,
        "road_pairs_changed": [list(x) for x in sorted(old_road.keys() | new_road.keys())
                               if old_road.get(x) != new_road.get(x)],
        "timetable_status_equal": old["timetable"]["status"] == new["timetable"]["status"],
        "proxy_sensitivity_equal": old["regional"].get("proxy_sensitivity") ==
                                   new["regional"].get("proxy_sensitivity"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True, help="Local copy of Sites regional HTML")
    parser.add_argument("--new", type=Path, required=True, help="Generated review/regional/index.html")
    args = parser.parse_args()
    result = compare(read_page(args.reference), read_page(args.new))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    match = (result["all_fields_equal"] and all(result["same_source"].values())
             and result["cities_in_site"] == result["cities_in_new_run"]
             and not result["cities_changed"] and not result["road_pairs_changed"]
             and result["timetable_status_equal"] and result["proxy_sensitivity_equal"])
    return 0 if match else 1


if __name__ == "__main__":
    raise SystemExit(main())
