"""Package verified decision results for a reviewer. No repository cache/private source is copied."""
from __future__ import annotations
import argparse
import csv
import hashlib
import io
import json
import sys
from pathlib import Path
import zipfile

def sha(b):return hashlib.sha256(b).hexdigest()
def read(p):return json.loads(p.read_bytes())
def csv_table(path):
    with path.open(encoding="utf-8-sig",newline="") as f:return list(csv.DictReader(f))

def build(decision,out,*,replay_root=None,reference_decision=None):
    decision=decision.resolve(strict=True)
    m=read(decision/"decision-manifest.json"); files={}
    for rel,cert in m["outputs"].items():
        source=(decision/rel).resolve(strict=True)
        if not source.is_relative_to(decision) or source.is_symlink():raise ValueError("Invalid bundle member")
        b=source.read_bytes()
        if sha(b)!=cert["sha256"] or len(b)!=cert["size"]:raise ValueError("Changed decision bundle: "+rel)
        files[rel]=b
    if "index.html" not in files:raise ValueError("Missing portable decision entry")
    files["decision-manifest.json"]=(decision/"decision-manifest.json").read_bytes()
    if replay_root is not None:
        replay_root=replay_root.resolve(strict=True)
        if decision!=replay_root/"decision":raise ValueError("Reference bundle must be sibling of decision")
        manifest=read(replay_root/"replay-manifest.json")
        for key in ("summary","trip"):
            v=manifest["reference_comparison"][key]
            if not (v["all_payload_fields_equal"] and v["template_and_scripts_equal"]):raise ValueError("Baseline not reconciled")
        files["reference/replay-manifest.json"]=(replay_root/"replay-manifest.json").read_bytes()
        for rel in ("site/index.html","trip.html","scenarios.csv"):
            files["reference/"+rel]=(replay_root/rel).read_bytes()
        for p in (replay_root/"field-protocol").rglob("*"):
            if p.is_file():files[p.relative_to(replay_root).as_posix()]=p.read_bytes()
    cards=csv_table(decision/"scenario-cards.csv");s2={x["city"]:x for x in cards if x["id"]=="S2"}
    def show(s):return str(s) if s not in ("",None) else "н/д"
    parts=["# Исходные результаты для научного отчёта","",
          "Откройте index.html. Выберите город, сценарий и режим сети; кнопки под карточкой переключают карту. Синий путь исходный, оранжевый сценарный. В раскрывающемся блоке указаны предпосылки. Интернет карте не нужен.","",
          "## Города и условная точка питания S2","","| Город | Все ориентиры | Известны обе оси | Оба вида доступа до → после | Δ питание | Δ прибытие |","|---|---:|---:|---:|---:|---:|"]
    for row in m["node_summary"]:
        c=s2[row["city"]];parts.append(f'| {row["city"]} | {row["landmarks"]} | {row["known"]} | {c["both_before"]} → {show(c["both_after"])} | {show(c["food_delta"])} | {show(c["arrival_delta"])} |')
    parts+=["","При н/д модель не обосновала применимую площадку; это не нулевой эффект проверенной меры. Единица измерения — ориентир OSM, а не турист. Сравнение в таблице: по одной условной площадке при неизменной сети. Комбинации нескольких площадок с тем же ресурсом проверяются отдельно в controls.csv.","",
        "## Что воспроизведено","",f'Снимок источника: {m["input_provenance"][0]["snapshot_sha256"]}. Режим: {m["mode"]}.',
        "Байты исходных файлов и версии вычислительного метода разделены в decision-manifest.json. Проверенные входы GitHub не включают владельцев, стоимость, согласования и посещаемость.",
        "Материалы для методики: node-summary.csv (знаменатели); attachment-sensitivity.csv и threshold-sensitivity.csv (устойчивость); transitions.csv (поездка и обычное перепланирование); nodes/<город>/sample-trips.csv (фиксированная выборка до маршрутизации, сценарии и контроль).",
        "Реестр региональных дорог — не общественное расписание и не поток туристов. Данные OSM об объектах и режиме не подтверждают вход, посещение или наличие свободного места."]
    if replay_root is not None:
        parts+=["","Это восстановление из архивных отчётов шести городов, а не повтор разбора PBF. Исторический архив не содержит полного графа; 24 фиксированные поездки каждого города помечены «не рассчитано». Их нельзя засчитать как 144 успешных поездки.",
        "В reference/ лежат две воспроизведённые исторические страницы и итог сверки. Это не сравнение закрытой сборки Sites v6. В field-protocol/observer только 12 пустых заданий, без прогнозов. Не передавайте наблюдателю analyst-only/. Полевых измерений нет."]
    if reference_decision is not None:
        old=read(reference_decision/"decision-manifest.json")
        ow={r["city"]:r for r in old["node_summary"]}
        if set(ow)!={r["city"] for r in m["node_summary"]}:raise ValueError("Incompatible city cohorts")
        s=io.StringIO(newline="");w=csv.writer(s);w.writerow(["город","показатель","архив","новый снимок","изменение"])
        for r in m["node_summary"]:
            for key in ("landmarks","known","both","attached"):w.writerow([r["city"],key,ow[r["city"]][key],r[key],r[key]-ow[r["city"]][key]])
        files["snapshot-comparison.csv"]=s.getvalue().encode("utf-8-sig")
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"autonomous"))
        from development.revision import revise
        changes=[]
        for path in sorted((decision/"nodes").glob("*/site-registry.json")):
            rel=path.relative_to(decision)
            if not (reference_decision/rel).is_file():raise ValueError("Re-export reference decision with current method to compare old choices")
            changes.append(revise(read(reference_decision/rel),read(path)))
        if len(changes)!=len(ow):raise ValueError("Incomplete site revision inputs")
        files["package-revision.json"]=(json.dumps(changes,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode()
        parts+=["","snapshot-comparison.csv сравнивает два разных снимка и показывает изменения знаменателей. Это чувствительность к данным, не эффект решения."]
    parts+=["","© OpenStreetMap contributors (ODbL). Данные Geofabrik. Научные выводы о спросе, эффективности в натуре и разрешениях требуют других данных."]
    files["Границы выводов и план отчёта.md"]=Path(__file__).with_name("acceptance.md").read_bytes()
    files["КАК ЧИТАТЬ ИТОГИ.md"]=("\n".join(parts)+"\n").encode()
    files["SHA256SUMS.txt"]=("".join(f"{sha(v)}  {k}\n" for k,v in sorted(files.items()))).encode()
    with zipfile.ZipFile(out,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=7) as z:
        for name,b in sorted(files.items()):
            info=zipfile.ZipInfo(name,date_time=(2026,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;z.writestr(info,b)
    with zipfile.ZipFile(out) as z:
        if z.testzip() is not None or any(z.read(k)!=v for k,v in files.items()):raise ValueError("Invalid packed output")
    return len(files)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--decision",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--replay-root",type=Path);p.add_argument("--reference-decision",type=Path)
    a=p.parse_args();print("Validated ZIP members:",build(a.decision,a.out,replay_root=a.replay_root,reference_decision=a.reference_decision))

