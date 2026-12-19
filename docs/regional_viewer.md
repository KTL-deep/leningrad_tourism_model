# Local regional review · unpublished

This is a supplementary static view for the approved city snapshot pages. It
runs entirely in the browser, has no external data calls or map tiles, never
recalculates the model, and does not deploy. The live owner-only site and its
files are not read or modified by the export.

## Run

Python 3.10+ and a pinned city manifest (same format as
`v3-multi-export/export_cities.py`). Each row has `slug`, `city`, `report`,
`sha256`, `pbf_sha256`, `run_id`; the top level has a pinned HTTPS
`method_url`. Use existing city site-route slugs; backend underscores are
converted separately for matching. All cities must use the same source
snapshot, mode, model fingerprint and thresholds.

```sh
python -B autonomous/viewer/export_regional.py --manifest review-input.json --out fresh-overlay \
  --regional regional-intercity-archive.json <approved-output-sha256> \
  --portfolio vyborg.portfolios.json <approved-output-sha256>
```

Repeat `--portfolio PATH SHA256` for each city, and use optional
`--timetable PATH SHA256` for a **verified** dated GTFS output. Missing input is
shown as not evaluated. Optional `--proxy-sensitivity PATH SHA256` attaches
the independently verified first-vs-final proxy test only when the sidecar is
bound to the exact selected road report and the same derivative network. It
explains a model choice, not infrastructure improvement. This command creates only
`fresh-overlay/regional/index.html`. Links assume that it is alongside the
usual exported `index.html` and `cities/` directory, not hosted alone.

For a new standalone directory with complete navigation, use the same
parameters, set `root_city` in the manifest, and add the old city exporter:

```sh
python -B autonomous/viewer/build_local_review.py --manifest review-input.json \
  --city-exporter autonomous/viewer/export_cities.py --out fresh-review \
  --regional regional-intercity-archive.json <approved-output-sha256> \
  --portfolio vyborg.portfolios.json <approved-output-sha256>
```

Open `fresh-review/index.html` or `fresh-review/regional/index.html`. This
generates **new** city pages and only adds links in that output directory;
it never changes any preexisting output. The previous link structure and city
page script remain intact. Relative source files in the manifest resolve
against its directory, not this script directory. The receiver should use
previously approved digests, not treat a digest computed at deployment as a
review step.

## Interpretation

- Route lengths represent directed car-road topology between specific nearby
  physical junction proxies. A line is an actual saved polyline from the graph,
  never a straight substitute. Distances are not timetables, routing
  recommendations, observed travel time, congestion, capacity, or flows.
- The city comparison keeps one common cut-off and compares shares only among
  the connected cohort; the unknown count remains visible. This is coverage
  of mapped attraction records, not people or confirmed entrances.
- Each package reports original and recomputed outcomes on the **same**
  population. Navigation does not increase area coverage. Conditional premises
  are not investment proposals or existing verified food services. In the
  package map only the selected site IDs become diamonds; gains and prior
  deficits use separate typed namespaces and symbol shapes. A site can share
  its OSM ID with an attraction without being conflated with it.
- Timetable counts, when present, are dated published rows within one verified
  source. Missing row means unknown, not zero. Actual operations and journeys
  with transfer remain unverified.

## Tests

```sh
python -B -m unittest discover -s autonomous/viewer/tests -v
node --check autonomous/viewer/regional_app.js
node autonomous/viewer/tests/interaction_smoke.cjs fresh-review/regional/index.html
```

The last smoke runs the exact generated inline script against a stateful DOM
adapter, verifying route selection, swap, zoom/pan/reset, portfolio figures and
unavailable-card behavior. It does not replace a Chromium visual/touch test.
