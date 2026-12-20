"""Run an offline structural comparator and desk check against a pinned Site export."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from development.portfolio_control import evaluate
from development.measure_review import review
from development.release_evidence import audit, need, sha
import regional_workflow as regional

STATUS = {
    "published_slot_booking_required":"Есть расчётный слот по опубликованным правилам, но нужна запись",
    "consistent_with_published_visit_window":"Расчётное посещение укладывается в обычное опубликованное окно",
    "does_not_fit_regular_published_window":"Расчётное посещение не укладывается в обычное опубликованное окно",
    "not_established":"Посещение не подтверждено этим источником",
}


def local(minutes):
    if minutes is None:
        return "—"
    hour, mins = divmod(int(minutes),60)
    return f"{hour:02d}:{mins:02d}"


def as_md(d):
    lines=["# Проверка доказательств: типовые поездки ВКР", "",
           f"Источники проверены {d['reviewed_on']}. Основой послужил проверенный HTML прежнего прогона.",
           "Первичные публикации проверяются отдельно от OSM. Обычный опубликованный режим не доказывает фактическое посещение в архивный день.",
           "", "## Контроль: по прямой против уличной сети", "",
           "Одинаковые точки на графе, скорость 1,25 м/с, те же 45 + 30 минут. Оба расчёта исключают ожидание и часы. Это проверка чувствительности к модели сети, не измерение поездок.", "",
           "| Город | По прямой, мин | По графу, мин | Бюджеты, где прямая пропускает, граф — нет |",
           "| --- | ---: | ---: | --- |"]
    for row in d["cities"]:
        b=row["straight_line_comparison"]
        optimism=", ".join(str(x["budget_min"]) for x in b.get("cases",[]) if x["structural_optimism"]) or "—"
        lines.append(f"| {row['city']} | {b.get('straight_line_minutes_with_dwell','—')} | {b.get('graph_minutes_with_dwell','—')} | {optimism} |")
    lines += ["", "### Чувствительность ко времени ходьбы", "",
              "Те же маршруты и остановки; меняется лишь скорость, без повторного отбора объектов. Значения 1,00 и 1,50 м/с — тестовые границы, не нормативы.", "",
              "| Город | 1,00 м/с, мин | 1,25 м/с, мин | 1,50 м/с, мин |", "| --- | ---: | ---: | ---: |"]
    for row in d["cities"]:
        q={s["walking_speed_m_s"]:s["graph_minutes_with_dwell"] for s in
           row["straight_line_comparison"].get("fixed_stops_speed_sensitivity",[])}
        lines.append(f"| {row['city']} | {q.get(1,'—')} | {q.get(1.25,'—')} | {q.get(1.5,'—')} |")
    lines += ["","## Что известно независимо от OSM",""]
    for row in d["cities"]:
        e=row["published_source_check"]
        op=e["operational"]
        s=" · ".join(f"[{x['title']}]({x['url']})" for x in e["sources"])
        lines += [f"### {row['city']} · {e['target']}","",e["published_claim"],s,"",
                  f"**Вывод:** {STATUS[op['visit_test']]}. Прибытие по модели {local(op['candidate_arrival_local'])}, начало визита по опубликованному режиму {local(op['candidate_visit_local'])}.",
                  f"**Роль:** {e['role_evidence']}",f"**Проверить:** {e['follow_up']}",""]
    lines += ["## Условия, которые не закрыты этим расчётом", "",
              "- Навигация: нужны независимый проход, доступность и владелец территории. Совпадение с простой перестройкой маршрута не доказывает преимущество нового пакета.",
              "- Сервис: нужны права, реальный оператор, режим, затраты и подтверждённая польза для всей поездки. Никакая площадка не получает инвестиционную рекомендацию из этой таблицы.",
              "- Пассажирские рейсы в заданное время, фактическое движение, спрос и замеры пеших маршрутов не подтверждены этим методом.",""]
    if d["portfolio_input_status"]=="not_supplied":
        lines += ["Сравнение совместных пакетов с одиночным ранжированием не запущено на данных: в этом прогоне не переданы исходные файлы портфелей. Оно не заменяется пикселями или сводкой сайта.",""]
    else:
        lines += ["## Контроль сочетаний при равном числе точек","",
                  "Сравниваются одинаковые наборы возможных площадок и одинаковое число точек, не равный финансовый бюджет. Показаны приросты для записей ориентиров, не для завершённых поездок.","",
                  "| Город | Точек | Оба условия: совместно / по одному | Питание: совместно / по одному |",
                  "| --- | ---: | ---: | ---: |"]
        empty=[]
        for c in d["portfolio_controls"]:
            city=c["result"]["city"]
            if not c["result"]["packages"]:
                empty.append(city)
            for package in c["result"]["packages"]:
                a,b=package["joint"],package["independent_ranking"]
                lines.append(f"| {city} | {package['same_number_of_sites']} | "
                             f"{a['both_within_delta']} / {b['both_within_delta']} | "
                             f"{a['food_within_delta']} / {b['food_within_delta']} |")
        if empty:
            lines += ["", "Без расчётного пакета питания: " + ", ".join(empty) + "."]
    return chr(10).join(lines)+chr(10)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release",type=Path,required=True,help="Exact frozen HTML trip export")
    p.add_argument("--evidence",type=Path,required=True,help="Local evidence transcription with release SHA-256")
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--portfolio",nargs=2,action="append",default=[],metavar=("JSON","SHA256"),
                   help="Optional trusted V3 portfolio with independently pinned digest")
    p.add_argument("--measure-findings",type=Path,help="Optional structured independent findings bound to this evidence report")
    a=p.parse_args()
    try:
        need(a.out.parent.is_dir() and not a.out.exists() and not a.out.is_symlink(),"Use a fresh output directory")
        e,_=regional.read(a.evidence)
        result=audit(a.release.read_bytes(),e)
        result["portfolio_controls"]=[]
        result["portfolio_input_status"]="not_supplied"
        if a.portfolio:
            cities=set()
            for f,expected in a.portfolio:
                doc,body=regional.read(Path(f))
                need(sha(body)==expected,"Portfolio digest differs from its independent pin")
                need(doc.get("city") in {x["city"] for x in result["cities"]}
                     and doc["city"] not in cities,"Wrong or duplicate portfolio city")
                need(doc.get("pbf_sha256")==result["archive_pbf_sha256"] and doc.get("as_of")==result["osm_snapshot"],
                     "Portfolio snapshot differs from the frozen release")
                cities.add(doc["city"])
                result["portfolio_controls"].append({"sha256":expected,"result":evaluate(doc)})
            result["portfolio_input_status"]="separately_pinned_inputs"
        result["report_sha256"]=sha(regional.canon(result))
        with TemporaryDirectory(prefix=".evidence-",dir=a.out.parent) as tmp:
            stage=Path(tmp)/"docs"
            stage.mkdir()
            regional.emit(stage/"evidence.json", result)
            supplied=regional.read(a.measure_findings)[0] if a.measure_findings else None
            measure_status=review(result,supplied)
            regional.emit(stage/"measure-status.json", measure_status)
            (stage/"evidence.md").write_text(as_md(result),encoding="utf-8")
            need(not a.out.exists() and not a.out.is_symlink(),"Evidence destination changed")
            stage.rename(a.out)
    except (OSError,ValueError,TypeError,KeyError) as err:
        p.exit(2,f"Evidence audit rejected: {err}\n")
    print(regional.canon({"cities":[x["city"] for x in result["cities"]],
                          "report_sha256":result["report_sha256"],
                          "independent_measure_records":measure_status["records_supplied"]}).decode())


if __name__=="__main__":
    sys.exit(main())
