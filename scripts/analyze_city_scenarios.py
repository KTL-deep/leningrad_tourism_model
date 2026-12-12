"""Collect a territory or reuse its archived run, then discover and compare scenarios."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

from scripts.collect_boundary import ROOT
from scripts.collect_territory import main as collect_territory
from src.pipeline.city_scenarios import analyze_city


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=ROOT / "data" / "analysis")
    start = parser.add_mutually_exclusive_group(required=True)
    start.add_argument("--run-id", help="Verified E03 or E04 run")
    start.add_argument("--territory", help="City name; automatically collect E03 before calculating")
    parser.add_argument("--date", type=date.fromisoformat, help="Profile reference date, defaults to today in Moscow")
    parser.add_argument("--offline", action="store_true", help="Use verified official snapshots for the requested date")
    args = parser.parse_args(argv)
    try:
        run_id = args.run_id
        if args.territory:
            commands = ["--store", str(args.store)] + (["--offline"] if args.offline else [])
            collected = []
            code = collect_territory([*commands, "--", args.territory], result_callback=collected.append)
            if code or len(collected) != 1 or not collected[0].get("required_spatial_inputs_collected"):
                detail = collected[0].get("error") if collected else "no_collection_report"
                raise ValueError(f"Spatial collection failed: {detail}")
            run_id = collected[0]["run_manifest_id"]
        report = analyze_city(args.store, run_id, as_of=args.date, offline=args.offline)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        print(json.dumps({"stage": "city_scenarios", "status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
