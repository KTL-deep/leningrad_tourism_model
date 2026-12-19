"""Build a self-contained, unpublished review with the existing city exporter."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from export_regional import HERE, need

CITY_LINK = "Связи городов и пакеты мер"


def inject(page, relative_href):
    html = page.read_text(encoding="utf-8")
    link = f'<a href="{relative_href}">{CITY_LINK}</a>'
    if 'aria-label="Города">' in html:
        marker = 'aria-label="Города">'
        html = html.replace(marker, marker + link, 1)
    else:
        marker = "</ul></main>"
        need(html.count(marker) == 1, f"Unsupported city navigation: {page.name}")
        html = html.replace(marker, f"</ul><p>{link}</p></main>", 1)
    page.write_text(html, encoding="utf-8")


def run(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--manifest", type=Path, required=True)
    cli.add_argument("--city-exporter", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--regional", nargs=2)
    cli.add_argument("--timetable", nargs=2)
    cli.add_argument("--proxy-sensitivity", nargs=2)
    cli.add_argument("--portfolio", nargs=2, action="append", default=[])
    args = cli.parse_args(argv)
    try:
        # Keep all output separate, and never write any new files beside the
        # reviewed input other than the explicitly requested fresh destination.
        out = args.out.absolute()
        need(not out.exists() and not out.is_symlink() and out.parent.is_dir(),
             "Use a fresh output directory with an existing parent")
        manifest = args.manifest.resolve(strict=True)
        exporter = args.city_exporter.resolve(strict=True)
        config = json.loads(manifest.read_text(encoding="utf-8-sig"))
        need(bool(config.get("root_city")), "Set root_city in the standalone city manifest")
        with tempfile.TemporaryDirectory(prefix=".regional-review-", dir=out.parent) as folder:
            temp = Path(folder)
            city, extra = temp/"city", temp/"extra"
            subprocess.run([sys.executable, "-B", str(exporter), "--manifest", str(manifest),
                            "--out", str(city)], check=True)
            cmd = [sys.executable, "-B", str(HERE/"export_regional.py"), "--manifest", str(manifest),
                   "--out", str(extra)]
            for key in ("regional","timetable","proxy-sensitivity"):
                v = getattr(args,key.replace("-","_"))
                if v: cmd += ["--"+key,*v]
            for v in args.portfolio:
                cmd += ["--portfolio",*v]
            subprocess.run(cmd, check=True)
            shutil.copytree(extra/"regional",city/"regional")
            inject(city/"index.html","./regional/index.html")
            for page in sorted((city/"cities").glob("*.html")):
                inject(page,"../regional/index.html")
            need(not out.exists() and not out.is_symlink(), "Output changed while building")
            city.rename(out)
    except (OSError,ValueError,TypeError,KeyError,subprocess.CalledProcessError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    run()
