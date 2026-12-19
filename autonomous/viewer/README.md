# Static V3 city snapshots

Requires Python 3.10+ and the local files in this directory. No dependencies,
network access, recalculation, credentials, or deployment.

```sh
python export_cities.py --manifest approved.json --out new-dist
python -m unittest discover -s tests -v
```

The manifest is JSON:

```json
{
  "method_url": "https://example.test/a-pinned-method-version",
  "root_city": "city-slug",
  "cities": [
    {
      "slug": "city-slug",
      "city": "Exact city name from the report",
      "report": "./calculation.json",
      "sha256": "<approved complete JSON file digest>",
      "pbf_sha256": "<approved PBF digest in the calculation>",
      "run_id": "<approved calculation ID>"
    }
  ]
}
```

Relative report paths are relative to the manifest. The output directory must
not exist. Each report must be spatial V3 and match the pinned digest, raw OSM
snapshot hash, city name, and run ID. The exporter only reads/visualizes approved
reports.

- With root_city, open the generated root index.html. It shows the designated
  designated city page with links to all other cities. Use
  root_city=vyborg to preserve the established Vyborg entry point.
- Without root_city, only cities/ is created. This is an overlay for an
  existing site's top-level page. The city navigator's «Главная» returns to
  the pre-existing root page; entering the overlay starts at cities/index.html.

The standalone pages reuse the tested SVG zoom/pan/pinch UI; the template
contains no embedded city report. Roads, labels, diagnostics, and route outcomes
come from each respective pinned run. No water data is inferred, and potential
policy impacts and real flows are not estimated from route differences.
