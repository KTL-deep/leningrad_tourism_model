# Historical V3 replay and field check

The archive and field-check tools are included in `autonomous/`. Existing live
runs still require a recent OSM header date relative to the actual clock.
An archival replay never requests a new extract. It requires the complete
local regional PBF, its exact SHA-256, and the historical comparison time in UTC.

```sh
python autonomous/live_pbf_city.py 'CITY' --pbf archived.osm.pbf \
  --archive-as-of YYYY-MM-DDTHH:MM:SSZ --archive-sha256 EXACT_SHA256 \
  --cache known-cache --out archive-report.json
```

The PBF header may not postdate the archive reference, and the reference may
not be in the future. The report records both dates and their difference,
declares that today's freshness was not assessed, and preserves code and
source hashes. Existing correctly bound layer cache entries can be reused.
The reference produces an archived calculation, not a reconstruction of data
that are absent from the pinned extract. It is not a prediction or a live run.

```sh
python autonomous/verify_route_observations.py --report archive-report.json \
  --out verification.json
```

Without a field file, the verification output lists eligible route identities
with status unknown, never a zero error or calibrated model. The optional JSON
`--observations` input binds exact report SHA-256 and source run ID. It has
schema_version=1 and an observations array. Each record requires id,
scenario_id, route (baseline or alternative), route_sha256 from the initial
verification, observed_at with timezone, moving_seconds,
measurement_type=independent_timed_full_walk, direction_matches=true,
full_route_matches=true, and an external evidence_ref. Route identities bind
the full directed geometry from the saved model. The verifier checks provided
bindings, not authenticity or survey representativeness. It reports observed
moving time minus model time, with medians descriptive only and calibration
null. Independent field evidence is not included in this patch.
