"""Run exact city names once against one PBF, or audit and replay frozen city reports."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import subprocess
from tempfile import TemporaryDirectory

from compare_city_runs import assemble, markdown, snapshot_protocol

CITIES = ("Выборг", "Приозерск", "Кингисепп", "Луга", "Лодейное Поле", "Тихвин")
CITY_IDS = dict(zip(CITIES, ("vyborg", "priozersk", "kingisepp", "luga",
                            "lodeynoye_pole", "tikhvin")))
REGION = "Ленинградская область"
HEX = re.compile(r"[0-9a-f]{64}")
METHOD = ("id", "classifier", "code_sha256", "code_components",
          "threshold_minutes", "walking_speed_m_s", "attachment_limit_m",
          "surrounding_m", "ai_runtime", "manual_review_runtime", "online_geocoder")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode()


def read(path, *, object_required=True):
    def pairs(xs):
        result = {}
        for k, v in xs:
            require(k not in result, f"Duplicate JSON key: {k}")
            result[k] = v
        return result

    data = path.read_bytes()
    obj = json.loads(data, object_pairs_hook=pairs)
    require(not object_required or isinstance(obj, dict), f"Invalid JSON shape: {path.name}")
    canon(obj)
    return obj, data


def proof(path):
    with path.open("rb") as f:
        return {"sha256": __import__("hashlib").file_digest(f, "sha256").hexdigest(),
                "size": f.tell()}


def emit(path, value):
    path.write_bytes(canon(value) + b"\n")


def signature(doc):
    pbf = doc["sources"]["pbf"]
    m = {key: doc["methodology"][key] for key in METHOD}
    require(all(m[key] is False for key in
                ("ai_runtime", "manual_review_runtime", "online_geocoder")),
            "City report does not come from autonomous local-PBF workflow")
    require(HEX.fullmatch(m["code_sha256"]) and
            sha256(canon(m["code_components"])).hexdigest() == m["code_sha256"],
            "City report source fingerprint does not match its components")
    require(HEX.fullmatch(pbf["sha256"]) and type(pbf["size"]) is int and pbf["size"] > 0,
            "City report lacks valid PBF identity")
    require(doc["as_of"] == pbf["osm_timestamp"] == doc["freshness"]["osm_timestamp"],
            "City report timestamp mismatch")
    require(datetime.fromisoformat(doc["as_of"].replace("Z", "+00:00")).tzinfo is not None,
            "Missing PBF timestamp timezone")
    return {"schema_version": doc["schema_version"], "input_kind": doc["input_kind"],
            "pbf": {k: pbf[k] for k in ("sha256", "size", "osm_timestamp")},
            "methodology": m, "thresholds": doc["city_development"]["thresholds"],
            "snapshot": snapshot_protocol(doc),
            "region_relation": doc["sources"]["boundary"]["region_id"]}


def validate_city(city, doc, common=None):
    require(doc["city"] == city and doc["input_kind"] in {"direct_osm_pbf", "archived_osm_pbf"} and
            doc["stage"] == "spatial_city_assessment" and doc["schema_version"] == 3 and
            doc["status"] in {"partial", "succeeded"}, f"Wrong city or unavailable report: {city}")
    sig = signature(doc)
    require(common is None or sig == common, f"Incompatible sources or common parameters: {city}")
    src = doc["sources"]
    require(src["boundary"]["pbf_sha256"] == sig["pbf"]["sha256"] and
            type(src["boundary"]["osm_id"]) is int and src["boundary"]["osm_id"] > 0,
            f"Boundary identity mismatch: {city}")
    require(HEX.fullmatch(doc["area_id"]) and HEX.fullmatch(doc["cache_identity"]) and
            doc["source_run_id"] == doc["cache_identity"][:32], f"Invalid report identifiers: {city}")
    require(all(HEX.fullmatch(src[k]["sha256"]) and type(src[k]["size"]) is int and
                src[k]["size"] > 0 for k in ("network", "poi")), f"Layer hash missing: {city}")
    place = doc["boundary"]["properties"]
    require(place["name"] == city and place["relation_id"] == src["boundary"]["osm_id"]
            and place["region_relation_id"] == src["boundary"]["region_id"],
            f"Reported boundary does not identify this city: {city}")
    return sig


def load_reused(folder, names):
    wanted = set(names)
    output = {}
    for path in sorted(folder.glob("*.json")):
        doc, raw = read(path, object_required=False)
        if not isinstance(doc, dict):
            continue
        city = doc.get("city")
        if isinstance(city, str) and city in wanted and "city_development" in doc:
            require(city not in output, f"Duplicate city source: {city}")
            output[city] = doc, raw
    require(set(output) == wanted, f"No frozen report for: {', '.join(sorted(wanted - output.keys()))}")
    return output


def verify_layers(doc, caches):
    if not caches:
        return "declared_only"
    key = doc["cache_identity"]
    candidates = [p / "layers" / key for p in caches]
    for folder in candidates:
        manifest = folder / "manifest.json"
        if not manifest.is_file():
            continue
        index, _ = read(manifest)
        require(index["identity"]["pbf_sha256"] == doc["sources"]["pbf"]["sha256"] and
                index["identity"]["osm_timestamp"] == doc["as_of"] and
                index["identity"]["scope"] == doc["area_id"] and
                str(index["identity"]["boundary_relation"]) == str(doc["sources"]["boundary"]["osm_id"]) and
                str(index["identity"]["region_relation"]) == str(doc["sources"]["boundary"]["region_id"]) and
                sha256(canon(index["identity"])).hexdigest() == key,
                "Cached layer manifest references another area, date, extraction identity or PBF")
        for role in ("network", "poi"):
            require(proof(folder / (role + ".features")) ==
                    doc["sources"][role] == index["layers"][role], f"Cached {role} bytes do not match")
        return "verified_bytes"
    raise ValueError(f"No cached layers for {doc['city']}")


def run_fresh(repo, cities, pbf, cache, opts, out):
    """Call the approved city runner with exact names and a common frozen file."""
    sys.path.insert(0, str(repo / "autonomous"))
    import live_pbf_city as runner
    runner.spatial.bound_repository(repo)
    if opts.require_cached_layers:
        from importlib import import_module

        prepare = runner.prepare_layers
        extractor_id = runner.digest_file(Path(import_module("src.etl.osm_extract_parsing").__file__), 2**20)[0]

        def cached_only(pbf, area, cache, source_sha, source_stamp, relation_ids, **kwargs):
            identity = {"policy": runner.POLICY, "extractor": extractor_id, "scope": area.area_id,
                        "pbf_sha256": source_sha, "osm_timestamp": source_stamp, **relation_ids}
            key = sha256(runner.canonical(identity)).hexdigest()
            require((cache / "layers" / key / "manifest.json").is_file(),
                    f"No prepared physical layers for {area.area_id}; cold PBF parsing not permitted")
            return prepare(pbf, area, cache, source_sha, source_stamp, relation_ids, **kwargs)

        runner.prepare_layers = cached_only
    if pbf is None:
        pbf, record = runner.get_default_pbf(cache / "provider")
        require(proof(pbf) == {k: record[k] for k in ("sha256", "size")}, "Provider PBF mismatch")
        emit(out / "provider.json", record)
    results, failures = {}, {}
    for number, name in enumerate(cities, 1):
        try:
            with (out / f"city-{number:02d}.log").open("x", encoding="utf-8") as log:
                doc = runner.run(name, opts.region, cache, pbf, opts.max_age_days,
                                 opts.max_pairs, opts.max_fragility_edges,
                                 progress=lambda step: print(step, file=log, flush=True),
                                 **({"archive_as_of": opts.archive_as_of,
                                     "archive_sha256": opts.archive_sha256}
                                    if opts.archive_as_of else {}))
            results[name] = doc, canon(doc) + b"\n"
        except Exception as error:
            failures[name] = {"error_kind": type(error).__name__, "reason": str(error)}
    return results, failures, pbf


def evidence(doc, raw, filename, layer_status):
    return {"city": doc["city"], "status": doc["status"], "source_run_id": doc["source_run_id"],
            "area_id": doc["area_id"], "boundary_relation": doc["sources"]["boundary"]["osm_id"],
            "report": filename, "source_report_sha256": sha256(raw).hexdigest(),
            "network_sha256": doc["sources"]["network"]["sha256"],
            "size": len(raw), "layers": layer_status}


def verify_portfolio(doc, row, common):
    for k in ("city", "area_id", "source_run_id", "source_report_sha256", "network_sha256"):
        require(doc[k] == row[k], f"Portfolio is not bound to baseline: {k}")
    require(doc["source_code_sha256"] == common["methodology"]["code_sha256"] and
            doc["pbf_sha256"] == common["pbf"]["sha256"] and
            doc["as_of"] == common["pbf"]["osm_timestamp"] and
            HEX.fullmatch(doc["portfolio_code_sha256"]), "Portfolio source mismatch")

    if common["input_kind"] == "archived_osm_pbf":
        require(doc["input_kind"] == "archived_osm_pbf" and
                doc["archive_replay"]["expected_pbf_sha256"] == common["pbf"]["sha256"] and
                doc["archive_replay"]["reference_as_of_utc"] ==
                common["snapshot"]["reference_as_of_utc"] and
                doc["freshness"]["live_freshness_checked"] is False,
                "Portfolio archive basis differs")


def archive_portfolios(folder, rows, common, out):
    expected = {r["city"]: r for r in rows if "report" in r}
    accepted = set()
    for path in sorted(folder.glob("*.portfolios.json")):
        doc, raw = read(path, object_required=False)
        if not isinstance(doc, dict):
            continue
        name = doc["city"]
        require(name in expected and name not in accepted, f"Unexpected or duplicate portfolio: {name}")
        row = expected[name]
        verify_portfolio(doc, row, common)
        filename = row["report"].replace(".json", ".portfolios.json")
        (out / filename).write_bytes(raw)
        row["portfolio"] = {"path": filename, **proof(out / filename)}
        accepted.add(name)
    require(accepted == expected.keys(), "Portfolio batch is incomplete")


def archive_regional(path, rows, common, out):
    doc, raw = read(path)
    src = doc["sources"]
    hashes = src["city_input_sha256"]
    require({r["city"] for r in rows if "report" in r} == set(CITIES),
            "Regional routing report requires the complete six-city cohort")
    expected = {CITY_IDS[r["city"]]: r["source_report_sha256"] for r in rows}
    require(hashes == expected,
            "Regional routing report was compiled from a different cohort")
    require(src["pbf_sha256"] == common["pbf"]["sha256"] and
            src["pbf_bytes"] == common["pbf"]["size"] and doc["as_of"] == common["pbf"]["osm_timestamp"],
            "Regional report source snapshot differs")
    archived = common["input_kind"] == "archived_osm_pbf"
    require(not archived or src.get("snapshot_mode", doc.get("snapshot_mode")) == "archive",
            "Archive cohort requires a regional road phase explicitly bound in archive mode")
    require(HEX.fullmatch(src["derivative_sha256"]), "Regional derivative fingerprint invalid")
    (out / "regional-road-network.json").write_bytes(raw)


def run_regional(opts, pbf, rows, common, out):
    require(pbf is not None, "Road calculation requires the frozen PBF")
    require({r["city"] for r in rows if "report" in r} == set(CITIES),
            "Regional road model requires successful baseline reports for all six cities")
    runner = opts.regional_runner.resolve(strict=True)
    archived = common["input_kind"] == "archived_osm_pbf"
    with TemporaryDirectory(prefix="regional-phase-", dir=out) as temp:
        temp = Path(temp)
        city_dir = temp / "cities"
        city_dir.mkdir()
        for row in rows:
            (city_dir / (CITY_IDS[row["city"]] + ".json")).hardlink_to(out / row["report"])
        if opts.regional_derivative:
            derivative = opts.regional_derivative.resolve(strict=True)
            require(HEX.fullmatch(opts.regional_derivative_sha256 or "") and
                    proof(derivative)["sha256"] == opts.regional_derivative_sha256,
                    "Reused road derivative requires an exact SHA-256 pin")
            digest = opts.regional_derivative_sha256
        else:
            require(opts.extraction_city_reports is None,
                    "Original extraction reports apply only when reusing a road derivative")
            derivative = (out / "regional-roads.jsonl").resolve()
            extractor = runner.with_name("regional_road_extract.py").resolve(strict=True)
            with (out / "regional-extraction.log").open("x", encoding="utf-8") as log:
                status = subprocess.run([sys.executable, str(extractor), "--pbf", str(pbf.resolve()),
                                         "--city-reports", str(city_dir.resolve()), "--derivative",
                                         str(derivative), "--scratch", str((temp / "scratch").resolve())],
                                        stdout=log, stderr=subprocess.STDOUT, check=False)
            require(status.returncode == 0, "Road extraction failed; see regional-extraction.log")
            digest = proof(derivative)["sha256"]
        result = (temp / "regional.json").resolve()
        args = [sys.executable, str(runner), "--city-reports", str(city_dir.resolve()),
                "--derivative", str(derivative), "--expected-derivative-sha256", digest,
                "--out", str(result), "--progress"]
        if archived:
            args += ["--snapshot-mode", "archive"]
        if opts.extraction_city_reports:
            require(archived, "Transferring derivative between cohorts is archive-only")
            args += ["--extraction-city-reports", str(opts.extraction_city_reports.resolve(strict=True))]
        with (out / "regional-routing.log").open("x", encoding="utf-8") as log:
            status = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=False)
        require(status.returncode == 0, "Road routing failed; see regional-routing.log")
        archive_regional(result, rows, common, out)


def workflow_mode(opts, common=None):
    if opts.reuse_city_reports:
        return "verified_report_replay"
    if opts.archive_as_of or (common and common["input_kind"] == "archived_osm_pbf"):
        return "archive_city_calculation"
    return "fresh_city_calculation"


def orchestrate(opts):
    names = opts.city or CITIES
    require(len(names) <= 50 and len(set(names)) == len(names), "City names must be distinct")
    require(all(x == x.strip() and 0 < len(x) <= 120 and "," not in x for x in names),
            "Use exact individual city names")
    if opts.reuse_city_reports:
        results = load_reused(opts.reuse_city_reports, names)
        failures, pbf = {}, opts.pbf
    else:
        results, failures, pbf = None, None, opts.pbf
    out = opts.out
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    if results is None:
        results, failures, pbf = run_fresh(opts.repo, names, pbf, opts.cache, opts, out)
    common, rows = None, []
    seen = {key: set() for key in ("boundary_relation", "area_id", "source_run_id")}
    for i, city in enumerate(names, 1):
        if city not in results:
            rows.append({"city": city, "status": "not_calculated", **failures[city]})
            continue
        report, raw = results[city]
        common = validate_city(city, report, common)
        name = f"city-{i:02d}.json"
        row = evidence(report, raw, name, verify_layers(report, opts.layers_cache))
        for key, values in seen.items():
            require(row[key] not in values, f"Duplicate {key}: {city}")
            values.add(row[key])
        (out / name).write_bytes(raw)
        rows.append(row)
    if pbf is not None and common is not None:
        require(proof(pbf) == {k: common["pbf"][k] for k in ("sha256", "size")},
                "PBF bytes do not match reports")
    if common is not None and common["input_kind"] == "archived_osm_pbf":
        require(pbf is not None, "Archive replay requires the original PBF bytes")
        if opts.archive_sha256:
            require(opts.archive_sha256 == common["pbf"]["sha256"] and
                    opts.archive_as_of == common["snapshot"]["reference_as_of_utc"],
                    "Archived cohort differs from requested snapshot")
    if opts.portfolios or opts.portfolio_runner:
        require(common is not None, "Portfolio stage needs valid city reports")
        if opts.portfolio_runner:
            require(pbf is not None, "Portfolio calculation requires the frozen PBF")
            with TemporaryDirectory(prefix="portfolio-", dir=out) as temp:
                phase_out = Path(temp) / "reports"
                args = [sys.executable, str(opts.portfolio_runner.resolve(strict=True)), *[
                            str((out / row["report"]).resolve()) for row in rows if "report" in row],
                        "--repo", str(opts.repo.resolve(strict=True)), "--pbf", str(pbf.resolve(strict=True)),
                        "--output-dir", str(phase_out.resolve())]
                for cache in opts.layers_cache or [opts.cache]:
                    args += ["--cache", str(cache.resolve(strict=True))]
                if common["input_kind"] == "archived_osm_pbf":
                    args += ["--archive-reference", common["snapshot"]["reference_as_of_utc"],
                             "--archive-pbf-sha256", common["pbf"]["sha256"]]
                with (out / "portfolios.log").open("x", encoding="utf-8") as log:
                    outcome = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=False)
                require(outcome.returncode == 0, "Portfolio calculation failed; see portfolios.log")
                archive_portfolios(phase_out, rows, common, out)
        else:
            archive_portfolios(opts.portfolios, rows, common, out)
    if opts.regional_report or opts.regional_runner:
        require(common is not None, "Regional stage requires valid city reports")
        if opts.regional_runner:
            run_regional(opts, pbf, rows, common, out)
        else:
            archive_regional(opts.regional_report, rows, common, out)
    if common is not None:
        comparison = assemble([out / r["report"] for r in rows if "report" in r],
                              [f'{r["city"]}={r["reason"]}' for r in rows if "report" not in r],
                              names, pbf)
        emit(out / "comparison.json", comparison)
        (out / "comparison.md").write_text(markdown(comparison), encoding="utf-8")
    if opts.review_exporter:
        require(common is not None and all("report" in r for r in rows),
                "Review export requires a complete city cohort")
        emit(out / "review-input.json", {
            "method_url": opts.method_url,
            "cities": [{"slug": CITY_IDS[r["city"]].replace("_", "-"), "city": r["city"],
                        "report": r["report"], "sha256": r["source_report_sha256"],
                        "pbf_sha256": common["pbf"]["sha256"], "run_id": r["source_run_id"]}
                       for r in rows],
        })
        args = [sys.executable, str(opts.review_exporter.resolve(strict=True)), "--manifest",
                str((out / "review-input.json").resolve()), "--out", str((out / "review").resolve())]
        for r in rows:
            phase = r.get("portfolio")
            if phase:
                args.extend(["--portfolio", str((out / phase["path"]).resolve()), phase["sha256"]])
        regional_path = out / "regional-road-network.json"
        if regional_path.is_file():
            args.extend(["--regional", str(regional_path.resolve()), proof(regional_path)["sha256"]])
        require(subprocess.run(args, check=False).returncode == 0
                and (out / "review/regional/index.html").is_file(), "Local review export failed")
    manifest = {"schema": "regional-workflow-manifest-v1",
                "status": "partial" if any(r["status"] != "succeeded" for r in rows) else "succeeded",
                "mode": workflow_mode(opts, common),
                "ai_runtime": False, "manual_curated_runtime": False, "common": common, "cities": rows,
                "pbf_bytes_verified": pbf is not None and common is not None,
                "caps": {"status": "not_recorded_in_frozen_reports"} if opts.reuse_city_reports else
                {"max_pairs": opts.max_pairs, "max_fragility_edges": opts.max_fragility_edges},
                "phase_status": {"portfolios": "bound_complete" if (opts.portfolios or opts.portfolio_runner) else "not_requested",
                                 "regional_road_network": "bound_complete" if (opts.regional_report or opts.regional_runner) else "not_requested"},
                "artifacts": {p.relative_to(out).as_posix(): proof(p)
                              for p in sorted(out.rglob("*")) if p.is_file()},
                "workflow_sha256": proof(Path(__file__))["sha256"]}
    manifest["run_id"] = sha256(canon(manifest)).hexdigest()[:32]
    emit(out / "run-manifest.json", manifest)
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--city", action="append")
    p.add_argument("--region", default=REGION)
    p.add_argument("--out", type=Path, required=True, help="Nonexistent output directory")
    p.add_argument("--pbf", type=Path)
    p.add_argument("--cache", type=Path, default=Path("data/cache/direct-pbf"))
    p.add_argument("--require-cached-layers", action="store_true", help="Reject cache misses without a cold PBF parse")
    p.add_argument("--layers-cache", type=Path, action="append", default=[])
    p.add_argument("--reuse-city-reports", type=Path)
    portfolio = p.add_mutually_exclusive_group()
    portfolio.add_argument("--portfolios", type=Path, help="Existing bound city_portfolios.py outputs")
    portfolio.add_argument("--portfolio-runner", type=Path, help="Run city_portfolios.py for validated cohort")
    regional = p.add_mutually_exclusive_group()
    regional.add_argument("--regional-report", type=Path, help="Existing bound regional-road JSON")
    regional.add_argument("--regional-runner", type=Path, help="Run regional_road_network.py and its sibling extractor")
    p.add_argument("--regional-derivative", type=Path, help="Reuse a frozen road extract (no PBF reparse)")
    p.add_argument("--regional-derivative-sha256")
    p.add_argument("--extraction-city-reports", type=Path, help="Original cohort that generated reused archive derivative")
    p.add_argument("--review-exporter", type=Path, help="Local export_regional.py (does not publish)")
    p.add_argument("--method-url", help="HTTPS pinned methodology URL for review")
    p.add_argument("--archive-as-of", help="UTC reference for offline archived calculation")
    p.add_argument("--archive-sha256", help="Pinned source SHA-256 for offline archival mode")
    p.add_argument("--max-age-days", type=int, default=7)
    p.add_argument("--max-pairs", type=int, default=24)
    p.add_argument("--max-fragility-edges", type=int, default=16)
    opts = p.parse_args(argv)
    try:
        require(opts.max_age_days > 0 and opts.max_pairs > 0 and opts.max_fragility_edges >= 0,
                "Invalid runtime limits")
        require(bool(opts.archive_as_of) == bool(opts.archive_sha256) and
                (not opts.archive_as_of or opts.pbf is not None),
                "Archive mode requires UTC reference, source SHA-256 and local PBF")
        require(bool(opts.regional_derivative) == bool(opts.regional_derivative_sha256)
                and (not opts.regional_derivative or opts.regional_runner)
                and (not opts.extraction_city_reports or opts.regional_derivative),
                "Use the regional runner with both derivative and digest, or neither")
        require(bool(opts.review_exporter) == bool(opts.method_url),
                "Review exporter requires an explicit pinned methodology URL")
        manifest = orchestrate(opts)
    except (OSError, KeyError, ValueError, TypeError) as error:
        print(f"Workflow rejected: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"run_id": manifest["run_id"], "status": manifest["status"],
                      "mode": manifest["mode"]}, ensure_ascii=False))
    return 2 if any(r["status"] == "not_calculated" for r in manifest["cities"]) else 0


if __name__ == "__main__":
    sys.exit(main())
