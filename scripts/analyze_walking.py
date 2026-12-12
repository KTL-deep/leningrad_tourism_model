"""Calculate estimated E07 pedestrian paths from an archived E03/E04 run."""

import argparse
import json
from pathlib import Path
import sys

from scripts.collect_boundary import ROOT
from src.pipeline.walking_accessibility import analyze_walking


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=ROOT / "data" / "analysis")
    parser.add_argument("--run-id", required=True, help="Existing verified territory run")
    parser.add_argument("--pair", nargs=2, action="append", metavar=("FROM_OSM_ID", "TO_OSM_ID"),
                        help="Optional POI IDs; otherwise pick up to three city examples automatically")
    args = parser.parse_args()
    try:
        report = analyze_walking(args.store, args.run_id, args.pair or ())
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        print(json.dumps({"stage": "walking_accessibility", "status": "failed", "error": str(exc)},
                         ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
