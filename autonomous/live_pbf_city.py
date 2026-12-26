"""Analyze a city using one open regional OSM extract, without a geocoder or LLM."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import sys
import tempfile
from importlib import import_module

import spatial_city_run as spatial

DEFAULT_REGION = "Ленинградская область"
DEFAULT_PBF_URL = "https://download.geofabrik.de/russia/northwestern-fed-district-latest.osm.pbf"
DEFAULT_CACHE = Path.home() / ".cache" / "leningrad-tourism"
POLICY = "direct-osm-pbf-v1"
BUFFER_M = 5000
MAX_INPUT = 3 * 2**30
MAX_LAYER = 72 * 2**20
MAX_RECORDS = 200000


def need(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest_file(path, limit=MAX_INPUT, *, allow_empty=False):
    h = sha256()
    size = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(2**20), b""):
            size += len(chunk)
            need(size <= limit, "Файл превышает лимит объёма")
            h.update(chunk)
    need(size > 0 or allow_empty, "Пустой входной файл")
    return h.hexdigest(), size


def implementation_fingerprint():
    """SHA-256 of exact runnable source bytes, keyed only by stable module labels."""
    modules = {
        "live_pbf_city": Path(__file__),
        "pbf_place_resolver": Path(import_module("pbf_place_resolver").__file__),
        "spatial_city_run": Path(spatial.__file__),
        "network_diagnostics": Path(import_module("network_diagnostics").__file__),
    }
    for label in ("src.etl.osm_extract_parsing", "src.etl.osm_parsing", "src.analysis.walking_network",
                  "src.pipeline.walking_accessibility", "src.data_models.study_area"):
        modules[label] = Path(import_module(label).__file__)
    components = {label: digest_file(path, 2**20)[0] for label, path in modules.items()}
    return sha256(canonical(components)).hexdigest(), components


def get_default_pbf(cache):
    # Reuse checkout transport: strict provider policies, checked redirects,
    # response size, TTL, and immutable verified cache. No geocoder involved.
    g = import_module("src.etl.adapters.geofabrik_extract")
    cache.mkdir(parents=True, exist_ok=True)
    lock = cache / "direct-download.lock"
    try:
        lock.open("x", encoding="utf-8").close()
    except FileExistsError as error:
        raise ValueError("Региональный PBF уже загружается") from error
    try:
        adapter = g.GeofabrikExtractAdapter(cache, max_seconds=300)
        try:
            pbf, record, _ = adapter._get("northwestern-fed-district.osm.pbf", g.URL, g.MAX_PBF)
        finally:
            adapter.session.close()
        return pbf, record
    finally:
        lock.unlink(missing_ok=True)


def pbf_header(pbf):
    import osmium
    with osmium.io.Reader(osmium.io.File(str(pbf), "pbf")) as rd:
        return rd.header().get("osmosis_replication_timestamp")


def checked_freshness(osm_stamp, max_days, now=None):
    need(type(max_days) is int and 1 <= max_days <= 30, "Неверный порог давности")
    need(isinstance(osm_stamp, str) and osm_stamp, "В PBF нет даты OSM-среза")
    ts = datetime.fromisoformat(osm_stamp.replace("Z", "+00:00"))
    need(ts.utcoffset() is not None, "Дата OSM-среза без часового пояса")
    age = ((now or datetime.now(timezone.utc)) - ts).total_seconds()
    need(0 <= age, "OSM-срез датирован будущим")
    need(age <= max_days * 86400, f"OSM-срез старше {max_days} дней; замените входные данные")
    return {"osm_timestamp": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "fresh", "max_age_days": max_days}


def archive_reference(value, now=None):
    """Parse an explicit UTC historical reference, never local time."""
    need(isinstance(value, str) and bool(re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value)),
        "Режим архива требует UTC: YYYY-MM-DDTHH:MM:SSZ")
    ref = datetime.fromisoformat(value.replace("Z", "+00:00"))
    need(ref <= (now or datetime.now(timezone.utc)), "Контрольная дата архива находится в будущем")
    return ref


def archived_freshness(osm_stamp, reference):
    need(isinstance(osm_stamp, str) and osm_stamp, "В PBF нет даты OSM-среза")
    ts = datetime.fromisoformat(osm_stamp.replace("Z", "+00:00"))
    need(ts.utcoffset() is not None, "Дата OSM-среза без часового пояса")
    age = (reference - ts).total_seconds()
    need(age >= 0, "OSM-срез датирован позже контрольной даты архива")
    return {"osm_timestamp": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "archive_replay", "reference_as_of_utc": reference.isoformat().replace("+00:00", "Z"),
            "age_at_reference_seconds": age, "live_freshness_checked": False}


def study_area(place):
    from pyproj import Transformer
    from shapely.geometry import mapping
    from shapely.ops import transform
    from src.data_models.study_area import StudyArea

    geom = place.geometry
    west, south, east, north = geom.bounds
    need(-80 < south <= north < 84 and west <= east and east - west < 3 and north - south < 2,
         "Граница не подходит для единого окружения UTM")
    center = geom.representative_point()
    zone = min(60, int((center.x + 180) // 6) + 1)
    metric = f"EPSG:{(32600 if center.y >= 0 else 32700) + zone}"
    fwd = Transformer.from_crs("EPSG:4326", metric, always_xy=True).transform
    inv = Transformer.from_crs(metric, "EPSG:4326", always_xy=True).transform
    surrounding = geom.union(transform(inv, transform(fwd, geom).buffer(BUFFER_M)))
    return StudyArea(name=place.name, request_geometry=mapping(geom),
                     jurisdictions=(place.region_name,), jurisdiction_status="source_reported",
                     analysis_geometry=mapping(surrounding), metric_crs=metric)


def read_features(path, role):
    result, seen = [], set()
    h, size = sha256(), 0
    with path.open("rb") as file:
        while line := file.readline(MAX_LAYER + 1):
            size += len(line)
            need(size <= MAX_LAYER, "Извлечённый слой слишком большой")
            h.update(line)
            item = json.loads(line.decode("utf-8"))
            need(isinstance(item, dict) and item.get("type") == "Feature"
                 and isinstance(item.get("id"), str) and item["id"] not in seen,
                 "Неверный или повторяющийся объект извлечённого слоя")
            seen.add(item["id"])
            result.append(item)
            need(len(result) <= MAX_RECORDS, "Слишком много объектов")
    need(role != "network" or result, "Пустая сеть в области")
    return {"type": "FeatureCollection", "features": result}, {"sha256": h.hexdigest(), "size": size}


def layer_identity(area, source_sha, source_stamp, relation_ids):
    # The classifier is imported by the extractor; changing it invalidates a warm cache.
    root = Path(__file__).resolve().parents[1]
    implementations = {"extractor": Path(import_module("src.etl.osm_extract_parsing").__file__),
                       "classifier": root / "src/etl/osm_parsing.py",
                       "area": root / "src/data_models/study_area.py"}
    return {"policy": POLICY, "code": {k: digest_file(v, 2**20)[0] for k, v in implementations.items()},
            "scope": area.area_id,
            "geometry_sha256": sha256(canonical([getattr(area, k, None) for k in
                ("request_geometry", "analysis_geometry")])).hexdigest(),
            "pbf_sha256": source_sha, "osm_timestamp": source_stamp, **relation_ids}


def prepare_layers(pbf, area, cache, source_sha, source_stamp, relation_ids, *, archive_ref=None):
    from src.etl.osm_extract_parsing import extract_layers

    identity = layer_identity(area, source_sha, source_stamp, relation_ids)
    key = sha256(canonical(identity)).hexdigest()
    slot = cache / "layers" / key
    slot.parent.mkdir(parents=True, exist_ok=True)

    def verify():
        metadata = json.loads((slot / "manifest.json").read_bytes())
        need(metadata["identity"] == identity, "Кэш относится к другому срезу или границе")
        observed = {role: read_features(slot / (role + ".features"), role) for role in ("network", "poi")}
        need(metadata["layers"] == {role: val[1] for role, val in observed.items()},
             "Проверка хеша слоя не прошла")
        return key, observed, metadata["counts"]

    if slot.exists():
        return verify()
    lock = slot.parent / (key + ".lock")
    try:
        lock.open("x", encoding="utf-8").close()
    except FileExistsError as error:
        raise ValueError("Этот срез и город уже рассчитываются") from error
    try:
        if slot.exists():
            return verify()
        with tempfile.TemporaryDirectory(prefix=".city-", dir=slot.parent) as temp:
            path = Path(temp)
            files, counts, parsed_stamp = extract_layers(
                pbf, area, path, include_relations=True, way_bbox_prefilter=True)
            stamp = (archived_freshness(parsed_stamp, archive_ref) if archive_ref is not None
                     else checked_freshness(parsed_stamp, 30))["osm_timestamp"]
            need(stamp == source_stamp, "Извлечение использовало неожиданный OSM-срез")
            need(digest_file(pbf)[0] == source_sha, "PBF изменился во время извлечения")
            layers = {role: read_features(files[role], role)[1] for role in ("network", "poi")}
            (path / "manifest.json").write_bytes(canonical({"identity": identity, "layers": layers, "counts": counts}))
            path.rename(slot)
        return verify()
    finally:
        lock.unlink(missing_ok=True)


def run(city, region, cache, pbf=None, max_age_days=7, max_pairs=24, max_fragility_edges=16, *, progress=None, archive_as_of=None, archive_sha256=None):
    from pbf_place_resolver import resolve_place
    progress = progress or (lambda _stage: None)
    city = city.strip()
    need(city and len(city) <= 120 and "," not in city, "Введите одно точное название города")
    archive_mode = archive_as_of is not None or archive_sha256 is not None
    ref = None
    if archive_mode:
        need(pbf is not None and archive_as_of is not None and archive_sha256 is not None,
             "Архив требует локальный --pbf, --archive-as-of и --archive-sha256")
        need(isinstance(archive_sha256,str) and bool(re.fullmatch(r"[a-f0-9]{64}", archive_sha256)),
             "Архив требует точный SHA-256 исходного PBF")
        ref = archive_reference(archive_as_of)
    source_code_sha, code_modules = implementation_fingerprint()
    record = None
    if pbf is None:
        progress("download_pbf")
        pbf, record = get_default_pbf(cache / "provider")
    pbf = pbf.resolve(strict=True)
    progress("verify_pbf")
    digest, size = digest_file(pbf)
    if record:
        need(digest == record["sha256"] and size == record["size"], "PBF не совпадает с манифестом Geofabrik")
    if archive_mode:
        need(digest == archive_sha256, "SHA-256 архива не совпадает с заданным")
    freshness = (archived_freshness(pbf_header(pbf), ref) if archive_mode
                 else checked_freshness(pbf_header(pbf), max_age_days))
    progress("resolve_city")
    place = resolve_place(pbf, city, region_name=region)
    area = study_area(place)
    relation_ids = {"boundary_relation": place.relation_id, "region_relation": place.region_relation_id}
    progress("extract_or_verify_cached_layers")
    kwargs = {"archive_ref":ref} if archive_mode else {}
    key, observed, counts = prepare_layers(pbf, area, cache, digest, freshness["osm_timestamp"], relation_ids, **kwargs)
    raw = {"sha256": digest, "size": size, "origin": "geofabrik" if record else "local_pbf",
           "source_url": record["url"] if record else None, "received_at": record["received_at"] if record else None,
           "provider_documentation": DEFAULT_PBF_URL, "osm_timestamp": freshness["osm_timestamp"],
           "license": "ODbL", "attribution": "© OpenStreetMap contributors"}
    sources = {role: observed[role][1] for role in observed}
    sources["boundary"] = {"kind": "osm_relation_local", "osm_id": place.relation_id,
                           "url": f"https://www.openstreetmap.org/relation/{place.relation_id}",
                           "region_id": place.region_relation_id, "pbf_sha256": digest,
                           "sha256": sha256(canonical(area.request_geometry)).hexdigest()}
    progress("analyze_pedestrian_network")
    report = spatial.analyze_spatial(
        area.to_dict(), observed["network"][0], observed["poi"][0], pbf,
        run_id=key[:32], layers=sources, raw=raw, freshness=freshness,
        nearby_source="Local OSM PBF boundary resolver", v2=None, max_pairs=max_pairs,
        max_fragility_edges=max_fragility_edges)
    need(digest_file(pbf)[0] == digest, "PBF изменился во время расчёта")
    need(implementation_fingerprint()[0] == source_code_sha, "Исходный код изменился во время расчёта")
    progress("report_completed")
    report.update(input_kind="direct_osm_pbf", cache_identity=key, boundary=place.feature(), extraction_counts=counts)
    report["methodology"].update(
        code_sha256=source_code_sha, code_components=code_modules,
        online_geocoder=False, manual_review_runtime=False, surrounding_m=BUFFER_M,
        live_sources=["Local OSM PBF boundary resolver", "Geofabrik OSM extract" if record else "User-supplied local OSM PBF"])
    if archive_mode:
        report["input_kind"] = "archived_osm_pbf"
        report["archive_replay"] = {"reference_as_of_utc":freshness["reference_as_of_utc"],
                                    "expected_pbf_sha256":archive_sha256, "network_io":False,
                                    "cache_identity":key,"implementation_sha256":source_code_sha}
        report["methodology"].update(live_sources=[], archive_sources=["User-supplied local OSM PBF"])
    return report


def default_repo():
    here = Path(__file__).resolve().parent
    if here.name == "autonomous" and (here.parent / "scripts" / "collect_territory.py").is_file():
        return here.parent
    return here


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("city")
    ap.add_argument("--region", default=DEFAULT_REGION)
    ap.add_argument("--repo", type=Path, default=default_repo())
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--pbf", type=Path, help="Reuse a local, dated regional OpenStreetMap PBF")
    ap.add_argument("--max-age-days", type=int, help="Fresh/live mode only; default 7")
    ap.add_argument("--archive-as-of", help="Archive replay reference, RFC 3339 UTC")
    ap.add_argument("--archive-sha256", help="Required exact SHA-256 in archive mode")
    ap.add_argument("--max-pairs", type=int, default=24)
    ap.add_argument("--max-fragility-edges", type=int, default=16)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--progress", action="store_true", help="Write named stages to stderr")
    opt = ap.parse_args(argv)
    try:
        is_archive = opt.archive_as_of is not None or opt.archive_sha256 is not None
        need(not is_archive or opt.max_age_days is None,
             "Режим архива не совместим с --max-age-days")
        spatial.bound_repository(opt.repo)
        report = run(opt.city, opt.region, opt.cache, opt.pbf, opt.max_age_days if opt.max_age_days is not None else 7,
                     opt.max_pairs, opt.max_fragility_edges,
                     progress=lambda stage: print(stage, file=sys.stderr, flush=True) if opt.progress else None,
                     archive_as_of=opt.archive_as_of, archive_sha256=opt.archive_sha256)
        if opt.out:
            opt.out.parent.mkdir(parents=True, exist_ok=True)
        spatial._emit(report, opt.out)
    except Exception as error:
        failure = {"status": "failed", "error_kind": type(error).__name__, "error": str(error)}
        if getattr(error, "candidates", None):
            failure["boundary_candidates"] = list(error.candidates)
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
