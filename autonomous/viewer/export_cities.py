"""Generate offline city pages from a set of pinned V3 calculation outputs."""
import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re

from v3_adapter import adapt

SLUG = re.compile(r'[a-z][a-z0-9-]{0,40}')
HEX = re.compile(r'[0-9a-f]{64}')
TEMPLATE = Path(__file__).with_name('template.html')
PAYLOAD = '<script id="report" type="application/json">{}</script>'
NAV = '<!-- CITY_NAV -->'
MAX_REPORT = 32 * 2**20


def require(ok, message):
    if not ok:
        raise ValueError(message)


def parse_path(manifest, value):
    path = (manifest.parent / value).resolve()
    require(path.is_file() and path.stat().st_size <= MAX_REPORT,
            f'Missing or oversized report: {path.name}')
    return path


def approved_reports(manifest):
    config=json.loads(manifest.read_text(encoding='utf-8-sig'))
    rows=config.get('cities')
    require(isinstance(rows,list) and rows,'Manifest must list at least one approved report')
    approved={}
    for entry in rows:
        slug=entry['slug']
        require(isinstance(slug,str) and SLUG.fullmatch(slug),'Invalid city page slug')
        require(slug not in approved and slug!='index','Duplicate or reserved city slug')
        path=parse_path(manifest,entry['report'])
        raw=path.read_bytes()
        expected=entry['sha256']
        require(isinstance(expected,str) and HEX.fullmatch(expected) and sha256(raw).hexdigest()==expected,
                f'Report digest mismatch: {slug}')
        run=entry['run_id']
        require(isinstance(run,str) and re.fullmatch(r'[0-9a-f]{32,64}',run),
                f'Expected pinned run ID: {slug}')
        data=adapt(json.loads(raw),entry['pbf_sha256'],config['method_url'],run)
        require(data['city']==entry['city'],f'City name mismatch: {slug}')
        approved[slug]=data
    require(len({x['city'] for x in approved.values()})==len(approved),'Duplicate city name')
    root=config.get('root_city')
    require(root is None or root in approved,'root_city must be one of the approved slugs')
    return approved,root


def nav(approved,current=None,at_root=False):
    prefix='./cities/' if at_root else './'
    links=[f'<a href="{prefix}index.html">Все города</a>']
    if not at_root:
        links.append('<a href="../index.html">Главная</a>')
    for slug,data in approved.items():
        name=escape(data['city'])
        links.append(f'<span aria-current="page">{name}</span>' if slug==current
                     else f'<a href="{prefix}{slug}.html">{name}</a>')
    return '<nav class="city-nav" aria-label="Города">'+''.join(links)+'</nav>'


def city_page(approved,slug,template,at_root=False):
    require(template.count(PAYLOAD)==1 and template.count(NAV)==1,'Unsupported template')
    data=approved[slug]
    body=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    body=body.replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    return template.replace(PAYLOAD,PAYLOAD.replace('{}',body,1),1).replace(NAV,nav(approved,slug,at_root),1)


def index_page(approved):
    links=''.join(f'<li><a href="./{slug}.html">{escape(d["city"])}</a>'
                  f' <small>{escape(str(d.get("as_of") or ""))}</small></li>'
                  for slug,d in approved.items())
    return f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport"
content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"><title>Расчёты по городам</title>
<style>body{{margin:0;color:#192725;background:#f3f5ef;font:16px/1.5 system-ui,sans-serif}}main{{max-width:680px;margin:auto;padding:2rem}}ul{{background:white;border-radius:16px;padding:1rem 2rem}}li{{margin:.7rem 0}}a{{color:#125d4b}}</style>
<main><a href="../index.html">На главную</a><h1>Расчёты по городам</h1>
<p>Сохранённые результаты по снимкам OSM. Переключение города не запускает пересчёт.</p><ul>{links}</ul></main></html>'''


def export(manifest,out,template_path=TEMPLATE):
    require(not out.exists(),'Output path already exists; choose a fresh target')
    approved,root=approved_reports(manifest)
    template=template_path.read_text(encoding='utf-8')
    pages={f'{slug}.html':city_page(approved,slug,template) for slug in approved}
    pages['index.html']=index_page(approved)
    root_page=city_page(approved,root,template,at_root=True) if root else None
    city_dir=out/'cities'
    city_dir.mkdir(parents=True)
    for name,value in pages.items():
        (city_dir/name).write_text(value,encoding='utf-8')
    if root_page:
        (out/'index.html').write_text(root_page,encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--template',type=Path,default=TEMPLATE)
    args=parser.parse_args()
    try:
        export(args.manifest,args.out,args.template)
    except (ValueError,OSError,KeyError,TypeError) as error:
        parser.error(str(error))


if __name__=='__main__':
    main()
