"""Download supported city evidence and compare development scenarios on a saved run."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

from scripts.collect_boundary import ROOT
from src.pipeline.city_scenarios import analyze_city


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=ROOT / "data" / "analysis")
    parser.add_argument("--run-id", required=True, help="Verified E03 or E04 run")
    parser.add_argument("--date", type=date.fromisoformat, help="Profile reference date, defaults to today in Moscow")
    parser.add_argument("--offline", action="store_true", help="Use verified official snapshots for the requested date")
    args = parser.parse_args()
    try:
        report = analyze_city(args.store, args.run_id, as_of=args.date, offline=args.offline)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        print(json.dumps({"stage": "city_scenarios", "status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
