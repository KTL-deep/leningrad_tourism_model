"""Discover operator publications and extract evidence without a hand-entered city schedule."""

from datetime import date, datetime
from difflib import SequenceMatcher
from io import BytesIO
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PyPdfError
import requests

from src.etl.http_session import BoundedSession, HTTPPolicyError


VERSION = "city-operator-discovery-v2"
# This source policy approves an operator domain, not page URLs, publication
# versions, geography, opening times or findings. OSM discovers the seed.
SUPPORTED_HOSTS = frozenset({"gatchinapalace.ru"})
_ZONE = ZoneInfo("Europe/Moscow")
_MAX_BYTES = 5 * 1024 * 1024
_MAX_DOCUMENT_PAGES = 12
_REPLAY_DAYS = 30
_MONTHS = dict(zip("января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(), range(1, 13)))
_WEEKDAYS = dict(zip("понедельник вторник среда четверг пятница суббота воскресенье".split(), range(7)))
_DATE = re.compile(r"(?<!\d)([0-3]?\d)\s+(" + "|".join(_MONTHS) + r")(?:\s+(20\d\d))?", re.I)
_CLOCK = r"(?<!\w)([0-9lI](?:\s*[0-9lI])?)\s*:\s*([0-5]\d)(?!\d)"
_RANGE = re.compile(_CLOCK + r"\s*(?:[-–—−]|до)\s*" + _CLOCK, re.I)
_BULLET = re.compile(r"^\s*[-–—•]\s*\S{2,12}\s+у\s+(.+)$", re.I)


def normalized(text):
    return " ".join(text.casefold().replace("ё", "е").split())


def _plain(text):
    return " ".join(re.findall(r"[а-яa-z0-9]+", normalized(text)))


def _clock(hours, minutes):
    hours = int("".join(hours.split()).lower().replace("l", "1").replace("i", "1"))
    minutes = int(minutes)
    if hours > 24 or (hours == 24 and minutes):
        raise ValueError("invalid_published_time")
    return 60 * hours + minutes


def _window(text):
    found = list(_RANGE.finditer(text))
    if len(found) != 1:
        return None
    h1, m1, h2, m2 = found[0].groups()
    start, end = _clock(h1, m1), _clock(h2, m2)
    return [start, end] if start < end else None


def _resolve_name(label, names):
    label = _plain(label.replace("-ll", "лл"))
    ranked = sorted(((SequenceMatcher(None, label, _plain(name), autojunk=False).ratio(), name)
                     for name in names), reverse=True)
    if ranked and ranked[0][0] >= .78 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .16):
        return ranked[0][1]
    return None


def _period(text):
    hits = list(_DATE.finditer(normalized(text)))
    if len(hits) != 2:
        return None
    a, b = [m.groups() for m in hits]
    if not (a[2] or b[2]):
        return None
    a_month, b_month = _MONTHS[a[1]], _MONTHS[b[1]]
    ay = int(a[2]) if a[2] else int(b[2]) - int(a_month > b_month)
    by = int(b[2]) if b[2] else int(a[2]) + int(a_month > b_month)
    start, end = date(ay, a_month, int(a[0])), date(by, b_month, int(b[0]))
    return (start.isoformat(), end.isoformat()) if 0 <= (end - start).days <= 550 else None


def parse_toilet_order(text):
    """Read the fixed genre of dated orders; unknown text never means closed."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if "работы туалетов" not in normalized(" ".join(lines[:40])):
        raise ValueError("toilet_order_title_not_recognized")
    inventory = next((i for i, line in enumerate(lines) if "организовать работу следующих" in normalized(line)), None)
    if inventory is None:
        raise ValueError("toilet_inventory_not_recognized")
    starts = [i for i, line in enumerate(lines) if i > inventory and re.search(r"следующий ре(?:ж|rк)им работы", normalized(line))]
    if not starts:
        raise ValueError("dated_schedules_not_recognized")
    names = [m.group(1).rstrip(".,; ") for line in lines[inventory + 1:starts[0]] if (m := _BULLET.match(line))]
    if not 1 <= len(names) <= 16 or len({_plain(n) for n in names}) != len(names):
        raise ValueError("unsupported_toilet_inventory")
    periods = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(lines)
        group = lines[start + 1:end]
        header = [lines[start]]
        while group and not _BULLET.match(group[0]) and len(header) < 6:
            header.append(group.pop(0))
        bounds = _period(" ".join(header))
        if bounds is None:
            continue
        windows = dict.fromkeys(names)
        occurrences = set()
        for line in group[:len(names) + 2]:
            match = _BULLET.match(line)
            if not match:
                break
            detail = match.group(1)
            time_range = _RANGE.search(detail)
            closed = re.search(r"[-–—]\s*закрыт[ао]?\s*(?:для посетител\w+)?", detail, re.I)
            marker = time_range.start() if time_range else closed.start() if closed else len(detail)
            key = _resolve_name(detail[:marker], names)
            if key is None:
                continue
            if key in occurrences:
                windows[key] = None
                continue
            occurrences.add(key)
            windows[key] = _window(detail) if time_range and not closed else [] if closed and not time_range else None
        if any(value is not None for value in windows.values()):
            periods.append({"start": bounds[0], "end": bounds[1], "toilets": windows})
    if not periods:
        raise ValueError("no_supported_dated_schedule")
    return {"periods": periods}


def read_order(data):
    if not data.startswith(b"%PDF-"):
        raise ValueError("unexpected_publication_format")
    pdf = PdfReader(BytesIO(data), strict=False)
    if not 1 <= len(pdf.pages) <= _MAX_DOCUMENT_PAGES or pdf.is_encrypted:
        raise ValueError("unsupported_pdf_size_or_encryption")
    parts = []
    for page in pdf.pages[:5]:
        text = page.extract_text() or ""
        if len(text) > 25000:
            raise ValueError("oversized_pdf_text")
        parts.append(text)
    return parse_toilet_order("\n".join(parts))


def _url(raw, base, host):
    """Only operator-site paths may be followed, including old HTTP links upgraded to HTTPS."""
    if not isinstance(raw, str) or not raw.strip() or any(c in raw for c in ("\\", "\r", "\n", "\t")):
        return None
    try:
        parts = urlsplit(urljoin(base, raw.strip()))
        if parts.scheme not in ("http", "https") or parts.netloc.lower() != host or parts.query:
            return None
        return urlunsplit(("https", host, parts.path or "/", "", ""))
    except ValueError:
        return None


def discover_operator(features):
    seeds = set()
    for feature in features.values():
        tags = feature["properties"].get("tags", {})
        if tags.get("tourism") != "museum":
            continue
        for key in ("website", "contact:website"):
            raw = tags.get(key)
            if not isinstance(raw, str):
                continue
            for host in SUPPORTED_HOSTS:
                if raw.startswith(("https://", "http://")) and _url(raw, "", host):
                    seeds.add((host, feature["id"]))
    hosts = {host for host, _ in seeds}
    if len(hosts) != 1:
        return None
    host = next(iter(hosts))
    return {"host": host, "url": f"https://{host}/", "osm_ids": sorted(identifier for _, identifier in seeds)}


def _links(soup, url, host, predicate):
    return sorted({normalized(a.get_text(" ", strip=True)) + "\n" + resolved
                   for a in soup.find_all("a", href=True)
                   if (resolved := _url(a["href"], url, host))
                   and predicate(normalized(a.get_text(" ", strip=True)), resolved)})


def _targets(soup, url, host, predicate):
    return sorted({item.split("\n", 1)[1] for item in _links(soup, url, host, predicate)},
                  key=lambda u: (urlsplit(u).path.count("/"), len(u), u))


def _museum_schedules(soup):
    found = {}
    for h in soup.find_all(["h3", "h4", "h5"]):
        label = h.get_text(" ", strip=True)
        if not label or len(label) > 120:
            continue
        group = []
        for sibling in h.next_siblings:
            tag = getattr(sibling, "name", None)
            if tag in {"h2", "h3", "h4", "h5"}:
                break
            if tag:
                group.append(sibling.get_text(" ", strip=True))
            if len(group) >= 10:
                break
        if not group or len(" ".join(group)) > 1500:
            continue
        match = next((part for part in group if _RANGE.search(part)), "")
        window = _window(match)
        if window is None:
            continue
        close = next((part for part in group if "выходн" in normalized(part)), "")
        daily = "ежедневно" in normalized(match)
        if not close and not daily:
            continue
        if close and (not re.match(r"выходн\w*\s+(?:день|дни)\s*:", normalized(close))
                      or not set(_WEEKDAYS) & set(_plain(close).split())):
            continue
        deadlines = []
        for part in group:
            txt = normalized(part)
            phrase = re.search(r"вход до\s*" + _CLOCK, txt, re.I)
            if phrase:
                deadlines.append(("last", _clock(*phrase.groups())))
            phrase = re.search(r"с\s*" + _CLOCK + r"\s*[-–—]?\s*закрытие залов", txt, re.I)
            if phrase:
                deadlines.append(("exit", _clock(*phrase.groups())))
        for kind, minute in deadlines:
            if kind == "exit":
                window[1] = min(window[1], minute)
        last = min((m for k, m in deadlines if k == "last"), default=window[1])
        if not window[0] <= last <= window[1]:
            continue
        record = {"name": label, "window": window, "last_admission": last,
                  "regular_closed_weekdays": [index for name, index in _WEEKDAYS.items()
                                               if name in _plain(close).split()]}
        if normalized(label) in found and found[normalized(label)] != record:
            found[normalized(label)] = None  # conflicting schedules stay unknown
        else:
            found[normalized(label)] = record
    return {key: value for key, value in found.items() if value is not None}


def _park_facts(soup):
    text = " ".join(soup.stripped_strings)
    closures = {match.group(1).strip() for match in re.finditer(
        r"проход через\s+([^!.:;]{2,100}?)\s+закрыт(?:\s|!|\.)", text, re.I
    )}
    return {"closed_crossings": sorted(closures), "visiting": _museum_schedules(soup)}


def _acquire(http, store, area_id, url, day, *, offline):
    source_id = "city_operator_publication_v2"
    if offline:
        candidates = []
        for path in (store.root / "snapshots").glob("*.json"):
            try:
                snap = store.get_snapshot(path.stem)
            except (OSError, ValueError, TypeError):
                continue
            if (snap.area_id == area_id and snap.source_id == source_id and snap.url == url and
                    snap.byte_length <= _MAX_BYTES and
                    0 <= (day - snap.retrieved_at.astimezone(_ZONE).date()).days <= _REPLAY_DAYS):
                candidates.append(snap)
        if not candidates:
            raise ValueError("no_archived_publication_for_date")
        snap = max(candidates, key=lambda a: (a.retrieved_at, a.snapshot_id))
        data = store.read_content(snap.snapshot_id)
    else:
        if day != datetime.now(_ZONE).date():
            raise ValueError("historical_dates_require_offline_archive")
        with http.get(url, headers={"User-Agent": "LeningradTourismFramework/2.0 (+https://github.com/KTL-deep/leningrad_tourism_model)"},
                      timeout=(10, 20), verify=True, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError(f"http_{response.status_code}")
            buffer = bytearray()
            for block in response.iter_content(chunk_size=65536):
                buffer += block
                if len(buffer) > _MAX_BYTES:
                    raise ValueError("operator_publication_size_limit")
        data = bytes(buffer)
        if not data:
            raise ValueError("empty_operator_publication")
        media = "application/pdf" if data.startswith(b"%PDF-") else "text/html"
        snap = store.save_snapshot(source_id, area_id, url, data, VERSION, media, "partial")
    return data, {"url": url, "snapshot_id": snap.snapshot_id, "sha256": snap.content_hash,
                  "retrieved_at": snap.retrieved_at.isoformat(), "status": "retrieved"}


def collect_profile_sources(store, area_id, features, as_of, *, offline=False):
    """A bounded same-origin crawl; archive raw bytes and read the paths they publish."""
    seed = discover_operator(features)
    output = {"operator": {"status": "unknown", "reason": "no_supported_operator_in_osm"}, "pages": {}}
    empty = {"sources": output, "closed_crossings": [], "visiting": {}, "periods": []}
    if seed is None:
        return empty
    host, root = seed["host"], seed["url"]
    output["operator"] = {**seed, "status": "discovered_from_osm"}
    fetched = {}
    output["pages"] = records = {}
    http = BoundedSession(cache_dir=store.root / "cache" / "http_session",
                          journal_path=store.root / "logs" / "http-requests.jsonl",
                          max_attempts=2, offline=offline)

    def fetch(url, kind, from_url=None):
        if url in fetched:
            return fetched[url]
        try:
            data, record = _acquire(http, store, area_id, url, as_of, offline=offline)
            records[url] = {**record, "kind": kind, "linked_from": from_url}
        except (OSError, ValueError, requests.RequestException, HTTPPolicyError) as exc:
            records[url] = {"url": url, "kind": kind, "linked_from": from_url, "status": "unknown", "reason": str(exc)[:240]}
            data = None
        fetched[url] = data
        return data

    def html(url, kind, parent=None):
        data = fetch(url, kind, parent)
        return BeautifulSoup(data, "html.parser") if data and not data.startswith(b"%PDF-") else None

    try:
        home = html(root, "operator_home")
        if home is None:
            return empty
        pages = [(root, home)]
        visitor = _targets(home, root, host, lambda t, _: t in {"посетителям", "часы работы"})
        for url in visitor[:2]:
            if (page := html(url, "visitor_information", root)) is not None:
                pages.append((url, page))
        parks = {}
        for url, page in pages:
            for path in _targets(page, url, host, lambda t, _: t == "дворцовый парк" or "парки музея" in t):
                parks.setdefault(path, url)
        # One more navigation level is sufficient for park overview → park.
        for path, parent in list(parks.items())[:4]:
            if (page := html(path, "park_navigation", parent)) is not None:
                pages.append((path, page))
                for link in _targets(page, path, host, lambda t, _: t == "дворцовый парк"):
                    parks.setdefault(link, path)
        for path, parent in list(parks.items())[:6]:
            if path not in {url for url, _ in pages} and (page := html(path, "park_information", parent)) is not None:
                pages.append((path, page))
        visiting, conflicted, closures, orders = {}, set(), {}, {}
        for url, page in pages:
            facts = _park_facts(page)
            for key, record in facts["visiting"].items():
                if key in visiting and any(visiting[key][field] != record[field] for field in record):
                    conflicted.add(key)
                else:
                    visiting[key] = {**record, "source_url": url}
            for name in facts["closed_crossings"]:
                closures[normalized(name)] = {"name": name, "source_url": url}
            for published in _targets(page, url, host, lambda t, _: "туалет" in t and "режим" in t):
                orders.setdefault(published, url)
        periods = []
        for url, parent in list(orders.items())[:4]:
            data = fetch(url, "toilet_order", parent)
            if data is None:
                continue
            try:
                document = read_order(data)
                periods.extend({**period, "source_url": url} for period in document["periods"])
                records[url]["status"] = "parsed"
            except (ValueError, PyPdfError, OSError) as exc:
                records[url].update(status="unknown", reason=str(exc)[:240])
        for url, _ in pages:
            records[url]["status"] = "parsed"
        return {"sources": output, "closed_crossings": list(closures.values()),
                "visiting": {k: v for k, v in visiting.items() if k not in conflicted}, "periods": periods}
    finally:
        http.close()
