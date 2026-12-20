"""Frozen experimental assumptions and deliberately narrow OSM hours parser."""
from dataclasses import dataclass
import re

DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"
RULE = re.compile(rf"(?:(Mo|Tu|We|Th|Fr|Sa|Su)(?:-(Mo|Tu|We|Th|Fr|Sa|Su))?\s+)?({CLOCK})\s*-\s*({CLOCK}|24:00)")
OFF_RULE = re.compile(r"(Mo|Tu|We|Th|Fr|Sa|Su)(?:-(Mo|Tu|We|Th|Fr|Sa|Su))?\s+off")
VERSION = "development-trip-v1"


@dataclass(frozen=True)
class Profile:
    weekday: str = "Sa"
    start_min: int = 600
    limit_min: int = 240
    visit_min: int = 45
    meal_min: int = 30

    def __post_init__(self):
        if self.weekday not in DAYS or not all(type(v) is int for v in
                (self.start_min, self.limit_min, self.visit_min, self.meal_min)):
            raise ValueError("Invalid trip profile")
        if not (0 <= self.start_min < 1440 and min(self.limit_min, self.visit_min, self.meal_min) > 0
                and self.start_min + self.limit_min <= 1440):
            raise ValueError("Trip must stay within one local day")


def minute(value):
    hour, mins = map(int, value.split(":"))
    return hour * 60 + mins


def windows(raw, day):
    """Return None for unsupported/unknown; [] only when a supported rule closes the day."""
    if day not in DAYS or not isinstance(raw, str) or not raw.strip() or len(raw) > 350:
        return None
    if raw.strip() == "24/7":
        return [(0, 1440)]
    rules = raw.split(";")
    if len(rules) > 8:
        return None
    periods, seen = [], set()
    for part in rules:
        m = RULE.fullmatch(part.strip())
        off = OFF_RULE.fullmatch(part.strip()) if m is None else None
        if m is not None:
            first, last, start, end = m.groups()
            a, b = minute(start), minute(end)
            if b <= a:
                return None
        elif off is not None:
            first, last = off.groups()
        else:
            return None
        days = range(7) if first is None else range(DAYS.index(first), DAYS.index(last or first) + 1)
        if not days or seen.intersection(days):
            return None  # avoid unsupported overwrite/holiday/overlapping weekly rules
        seen.update(days)
        if m is not None and DAYS.index(day) in days:
            periods.append((a, b))
    return periods


def visit(arrives, dwell, raw_hours, day):
    sched = windows(raw_hours, day)
    if sched is None:
        return arrives, arrives + dwell, "unknown"
    for a, b in sched:
        start = max(arrives, a * 60)
        if start + dwell <= b * 60:
            return start, start + dwell, "osm_declared_window"
    return None, None, "outside_osm_declared_window"
