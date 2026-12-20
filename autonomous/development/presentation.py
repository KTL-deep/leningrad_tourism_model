"""Small offline comparison: baseline and selected package, with no external map calls."""
from pathlib import Path
import json


def pack(reports, missing):
    cities = []
    for r in reports:
        cases = {}
        for case, modes in r["comparison"].items():
            cases[case] = {}
            for mode, value in modes.items():
                cases[case][mode] = {k:value.get(k) for k in ("status","reason","meal","walk_seconds",
                    "total_seconds","structural_min_seconds","waiting_seconds","uses_hypothetical_service","booking_required_not_booked","operating_window_unknown")}
                cases[case][mode]["lines"] = [leg["line"] for leg in value["legs"]]
        p = r["passport"]
        cities.append({"city":p["city"],"boundary":p["boundary"],"anchors":p["preset_anchors"],
                       "cases":cases,"packages":r["packages"],"incident":r["model_incident_line"],
                       "profile":r["profile"],"source_date":r["osm_as_of"]})
    return {"cities":cities,"missing":missing}


def render(reports, missing=()):
    data = json.dumps(pack(reports, list(missing)), ensure_ascii=False, allow_nan=False, separators=(",",":"))
    payload = data.replace("<",r"\u003c").replace(">",r"\u003e").replace("&",r"\u0026")
    page = Path(__file__).with_name("trip_site.html").read_text(encoding="utf-8")
    marker = '<script id="trip-data" type="application/json">{}</script>'
    if page.count(marker) != 1:
        raise ValueError("Invalid trip Site template")
    return page.replace(marker, marker.replace("{}",payload),1)
