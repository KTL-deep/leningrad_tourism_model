"""Render a frozen V3 pilot run as a self-contained HTML review."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

BLOCK = re.compile(r'(<script id="report" type="application/json">).*?(</script>)', re.S)
HEX = re.compile(r'[0-9a-f]{64}')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def public_url(v):
    u=urlsplit(v)
    require(u.scheme=='https' and u.hostname and not u.username and not u.password and
            not any(c in v for c in '<>"\\') and not any(ord(c)<=32 for c in v),
            'Source link must be public HTTPS')
    return v


def road_context(map_data):
    roads,labels,markers=defaultdict(list),{},[]
    for f in map_data.get('features',[]):
        p=f.get('properties') or {}; g=f.get('geometry') or {}
        if p.get('role') not in ('street_context','major_street_context') or g.get('type')!='LineString':
            markers.append(f); continue
        coords=g['coordinates']
        if len(coords)<2:
            continue
        kind=str(p.get('highway','minor')).split('_')[0]
        roads[kind].append(coords)
        name=p.get('name')
        if name and name not in labels:
            a,b=max(zip(coords,coords[1:]),key=lambda v:(v[0][0]-v[1][0])**2+
                                                        (v[0][1]-v[1][1])**2)
            labels[name]=[name,[(a[0]+b[0])/2,(a[1]+b[1])/2],
                          0 if p.get('role')=='major_street_context' else 1]
    return dict(map_data,features=markers),{'roads':dict(roads),'labels':list(labels.values()),'water':[]}


def adapt(report, expected_pbf, method_url, expected_run=None):
    require(report.get('schema_version')==3 and report.get('stage')=='spatial_city_assessment',
            'Only V3 spatial reports are accepted')
    require(HEX.fullmatch(expected_pbf),'Expected exact PBF SHA-256')
    source=report.get('sources',{}).get('pbf',{})
    require(source.get('sha256')==expected_pbf,'PBF digest mismatch')
    run=report.get('source_run_id')
    require(isinstance(run,str) and bool(re.fullmatch(r'[0-9a-f]{32,64}',run)), 'Run ID missing or invalid')
    require(expected_run is None or run==expected_run,'Unexpected V3 run ID')
    place=report.get('city')
    require(isinstance(place,str) and place.strip(),'Missing city name')
    city=report['city_development']
    pbf_url=source.get('url') or source.get('source_url') or source.get('provider_documentation') or (
        'https://download.geofabrik.de/russia/northwestern-fed-district.html'
        if source.get('origin')=='geofabrik' else 'https://www.openstreetmap.org/copyright')
    sources=[{'title':'OpenStreetMap / Geofabrik: региональный PBF','url':public_url(pbf_url),
              'date':report.get('as_of'),'description':'SHA-256: '+expected_pbf},
             {'title':'Методика и запускаемый код','url':public_url(method_url)}]
    amap,basemap=road_context(city['map'])
    scenarios=[]
    for raw in city['scenarios']:
        s={k:raw.get(k) for k in ('id','title','status','summary','map')}
        s['actions']={key:[{'label':a['label'],'evidence':a.get('evidence')} for a in raw.get('actions',{}).get(key,[])]
                      for key in ('add','retain','exclude')}
        s['reason']=raw.get('reason')
        metrics=raw.get('metrics',[])
        before_after=[m for m in metrics if 'before' in m or 'after' in m]
        s['metrics']=[] if before_after else metrics
        if before_after:
            s['route_comparison']={'scope':raw.get('reason'),
                 'metrics':[dict(m,baseline=m.get('before'),value=m.get('after')) for m in before_after]}
        scenarios.append(s)
    hist=city.get('point_assessment') or {}
    assessment_names={'good':'В пороге модели','gap':'Вне порога / путь не найден','unknown':'Недостаточно данных'}
    diagnostics=list(city.get('diagnostics',[]))
    diagnostics.append({'title':'Оценка ориентиров',
       'summary':'Прибытие и питание по направленному графу, не посещаемость.',
       'metrics':[{'label':title,'value':hist.get(key)} for key,title in assessment_names.items()]})
    unobserved=[]
    for key,label in (('traffic_congestion','Заторы'),('actual_visitation','Посещаемость'),
                      ('transit_frequency','Частота рейсов')):
        item=city.get(key) or {}
        unobserved.append({'label':label,'value':item.get('value'),'reason':item.get('reason')})
    diagnostics.append({'title':'Не измерено имеющимися данными','metrics':unobserved})
    method=report.get('methodology') or {}
    return {'city':place,'sources':sources,'as_of':report.get('as_of'),'city_development':{
       'title':place+' · пространственная модель V3','map':amap,'preview_basemap':basemap,
       'diagnostics':diagnostics,'scenarios':scenarios,'limitations':city.get('limitations'),
       'hotspots':[{k:h.get(k) for k in ('label','category','status','value','reason','evidence')}
                   for h in city.get('hotspots',[])],
       'methodology':{'Идентификатор запуска':run,'Снимок пространственных данных':report.get('as_of'),
          'Метод':method.get('id'),'Порог времени, мин':method.get('threshold_minutes'),
          'Скорость модели, м/с':method.get('walking_speed_m_s'),
          'Порог привязки, м':method.get('attachment_limit_m'),
          'Результат':'Сохранённый снимок; пересчёт запускается отдельно из кода.',
          'Процедура':'Ориентиры и пути — по OSM. Сравнение на фактических рёбрах графа с теми же конечными точками. '
                       'Минимизация метров на размеченных лестницах, затем длины; резервный вариант — проверка '
                       'единственного направленного ребра, а не наблюдавшееся закрытие.'}}}


def render(template, data):
    require(len(BLOCK.findall(template))==1,'Unsupported template report block')
    embedded=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    # Present freshly generated data only. Re-use the independently tested
    # local SVG mechanics, not the old basemap or readout vocabulary.
    tx=BLOCK.sub(lambda m:m[1]+embedded+m[2],template)
    def replace(old,new):
        nonlocal tx
        require(old in tx,'Unsupported template revision for: '+old[:60])
        tx=tx.replace(old,new,1)
    replace('c.review_basemap_v2','c.preview_basemap')
    replace('Подложка, когда доступна, хранится в самом файле.',
            'Показан сохранённый результат V3. Запускаемая версия и методика доступны в разделе источников. '
            'Улицы из того же снимка OSM; водный слой в этой версии не выгружен.')
    replace('Исходное <i class="key proposal"></i>Сценарий / предложение','В пороге 🟢 · Вне порога 🟠 · Неизвестно ⚪ <i class="key proposal"></i>Основная трасса')
    replace('Затронутая геометрия</option>','Сравнение маршрутов</option>')
    replace("'Показатель',isGate?'Через ворота':'Основная трасса',isGate?'Обход ворот':'Альтернативная трасса','Разница'",
            "'Показатель','До · основная трасса','После · вариант','Изменение'")
    replace("add(d,'dd',text(value)+suffix);","add(d,'dd',text(value)+suffix);if(m.reason)add(d,'dd',m.reason);")
    replace('const brief=s.route_comparison?s.evidence?.summary??s.summary:s.summary;',
            'const brief=s.summary;')
    replace('routeComparison(a,s);metrics(a,s.metrics);scenarioEvidence(a,s);',
            '''routeComparison(a,s);metrics(a,s.metrics);scenarioEvidence(a,s);
 for(const [key,title] of [['add','Добавляем в маршрут'],['retain','Сохраняем в маршруте'],['exclude','Не используем в варианте']]){
   const rows=s.actions?.[key];if(!rows?.length)continue;
   const d=add(a,'details');add(d,'summary',title+' · '+rows.length);
   const ul=add(d,'ul');for(const row of rows)add(ul,'li',row.label+(row.evidence?' · '+row.evidence:''));
 }''')
    replace('const context=c.preview_basemap;', '''if(c.hotspots?.length){
 const section=el('routes-section');section.hidden=false;
 section.querySelector('h2').textContent='Что видно и чего не знаем';
 for(const item of c.hotspots){const card=add(el('route-cards'),'article');add(card,'h3',item.label??'Наблюдение');
 if(item.value!=null)add(card,'p',item.value);
 if(item.reason??item.evidence)add(card,'p',item.reason??item.evidence);}
 }
 const context=c.preview_basemap;''')
    replace("fill:color,opacity:k==='baseline'?.58:1",
            "fill:({good:'#227547',gap:'#ae540a',unknown:'#7a7f84'})[props.assessment]??color,opacity:k==='baseline'?.78:1")
    return tx


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--template',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--expect-pbf-sha',required=True)
    parser.add_argument('--expect-run-id')
    parser.add_argument('--method-url',required=True)
    args=parser.parse_args()
    try:
        require(args.out.resolve() not in (args.report.resolve(),args.template.resolve()),'Output must be separate')
        data=adapt(json.loads(args.report.read_text(encoding='utf-8-sig')),args.expect_pbf_sha,args.method_url,args.expect_run_id)
        html=render(args.template.read_text(encoding='utf-8-sig'),data)
        args.out.parent.mkdir(parents=True,exist_ok=True)
        args.out.write_text(html,encoding='utf-8')
    except (OSError,ValueError,TypeError,KeyError) as error:
        parser.error(str(error))


if __name__=='__main__':
    main()
