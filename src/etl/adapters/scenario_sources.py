"""Bounded acquisition of supported source versions for a city scenario profile."""

from datetime import datetime
import hashlib
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

from src.etl.http_session import BoundedSession, HTTPPolicyError


VERSION = "city-scenario-source-v1"
_ZONE = ZoneInfo("Europe/Moscow")
_MAX_BYTES = 4 * 1024 * 1024
_HTML = {"park", "hours", "rules", "contacts"}
_SIGNATURES = {"wc_order": b"%PDF-", "wc_map": b"\xff\xd8"}
_REPLAY_DAYS = 30


def _text(payload):
    soup = BeautifulSoup(payload, "html.parser")
    words = " ".join(soup.stripped_strings).casefold().replace("ё", "е")
    return re.sub(r"\s+", " ", words)


def _interpret(key, data, config):
    if key in _SIGNATURES:
        return (data.startswith(_SIGNATURES[key]) and
                hashlib.sha256(data).hexdigest() == config["evidence_digests"][key])
    text = _text(data)
    if key == "park":
        return _interpret_park(data, text, config)
    if key == "hours":
        return bool(
            re.search(r"гатчинский дворец 10:00\s*[–-]\s*18:00 \(кассы и вход до 17:00\).*?с 17:30.*?выходной день: понедельник", text)
            and re.search(r"приоратский дворец 10:00\s*[–-]\s*18:00 \(касса до 17:00, вход до 17:30\).*?выходные дни: понедельник, вторник", text)
        )
    if key == "rules":
        return all(s in text for s in ("54-фз", "проход посетителей на территорию парка",
                                       "5.5. заходить за ограждения", "закрытых для посещения"))
    if key == "contacts":
        return all(s in text for s in ("от балтийского вокзала", "красноармейский пр", "ул. чкалова"))
    return False


def _interpret_park(data, text, config):
    soup = BeautifulSoup(data, "html.parser")
    published_file = config["operator"]["wc_order"].rsplit("/", 1)[-1]
    supported_order_link = any(
        urlsplit(tag["href"]).netloc in ("", "gatchinapalace.ru") and
        urlsplit(tag["href"]).path.endswith("/" + published_file)
        for tag in soup.find_all("a", href=True)
    )
    return supported_order_link and all(s in text for s in (
        "работают 5 входов", "у березовых ворот", "06:00 до 22:00",
        "проход через большой каменный мост закрыт", "зверинские ворота",
    ))


def _download(http, url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "gatchinapalace.ru" or parsed.query or parsed.fragment:
        raise ValueError("unsupported_official_host")
    with http.get(url, headers={"User-Agent": "LeningradTourismFramework/1.0 (+https://github.com/KTL-deep/leningrad_tourism_model)"},
                  timeout=(10, 20), verify=True, allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError(f"http_{response.status_code}")
        data = bytearray()
        for block in response.iter_content(chunk_size=65536):
            data += block
            if len(data) > _MAX_BYTES:
                raise ValueError("response_too_large")
        if not data:
            raise ValueError("empty_response")
        return bytes(data)


def _archived(store, area_id, source_id, url, as_of):
    eligible = []
    for path in (store.root / "snapshots").glob("*.json"):
        try:
            item = store.get_snapshot(path.stem)
        except (OSError, ValueError, TypeError):
            continue
        if (item.area_id == area_id and item.source_id == source_id and item.url == url
                and item.byte_length <= _MAX_BYTES):
            age = (as_of - item.retrieved_at.astimezone(_ZONE).date()).days
            if 0 <= age <= _REPLAY_DAYS:
                eligible.append(item)
    return max(eligible, key=lambda a: (a.retrieved_at, a.snapshot_id), default=None)


def collect_profile_sources(store, area_id, config, as_of, *, offline=False):
    """Archive now or replay existing verified bytes, never assume an unsupported schedule."""
    output = {}
    http = BoundedSession(cache_dir=store.root / "cache" / "http_session",
                          journal_path=store.root / "logs" / "http-requests.jsonl",
                          max_attempts=2, offline=offline)
    try:
        for key in ("park", "hours", "rules", "contacts", "wc_order", "wc_map"):
            url = config["operator"][key]
            source_id = "gatchina_operator_" + key
            try:
                if offline:
                    snap = _archived(store, area_id, source_id, url, as_of)
                    if snap is None:
                        raise ValueError("no_verified_archive_for_date")
                    data = store.read_content(snap.snapshot_id)
                else:
                    if as_of != datetime.now(_ZONE).date():
                        raise ValueError("historical_dates_require_offline_archive")
                    data = _download(http, url)
                    media = "text/html" if key in _HTML else (
                        "application/pdf" if key == "wc_order" else "image/jpeg")
                    snap = store.save_snapshot(source_id, area_id, url, data, VERSION, media, "partial")
                supported = _interpret(key, data, config)
                output[key] = {"url": url, "snapshot_id": snap.snapshot_id, "sha256": snap.content_hash,
                               "retrieved_at": snap.retrieved_at.isoformat(),
                               "status": "verified_for_profile" if supported else "unknown",
                               "reason": None if supported else "layout_or_document_version_not_supported"}
            except (OSError, ValueError, requests.RequestException, HTTPPolicyError) as exc:
                output[key] = {"url": url, "status": "unknown", "reason": str(exc)[:280]}
    finally:
        http.close()
    return output
