(() => {
  'use strict';
  const data = JSON.parse(document.getElementById('regional-data').textContent);
  const el = id => document.getElementById(id);
  const ns = 'http://www.w3.org/2000/svg';
  const cities = new Map(data.cities.map(city => [city.id, city]));
  const road = data.regional;
  const plans = new Map(data.portfolios.cities.map(city => [city.city_id, city]));
  const pairs = new Map(road.pairs.map(row => [pairKey(row.origin, row.destination), row]));
  const schedules = new Map(data.timetable.connections.map(row => [pairKey(row.from_city_id, row.to_city_id), row]));
  const nf = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 1});
  const signed = new Intl.NumberFormat('ru-RU', {signDisplay:'exceptZero', maximumFractionDigits:1});
  const qty = v => typeof v === 'number' && Number.isFinite(v) ? nf.format(v) : 'Не оценено';
  const delta = v => typeof v === 'number' && Number.isFinite(v) ? signed.format(v) : 'Не оценено';
  const date = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}(T|$)/.test(value)
    ? value.slice(0, 10).split('-').reverse().join('.') : 'дата не подтверждена';
  const cityLink = city => '../cities/' + city.page + '.html';
  function pairKey(a,b) { return a + ':' + b; }
  function add(parent, tag, content, cls) {
    const node = document.createElement(tag);
    if (content !== undefined && content !== null) node.textContent = String(content);
    if (cls) node.className = cls;
    parent.append(node); return node;
  }
  function custom(parent, tag, attrs, value) {
    const n = document.createElementNS(ns, tag);
    for (const [k,v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    if (value !== undefined) n.textContent = value;
    parent.append(n); return n;
  }
  function link(parent, text, href, cls) {
    const node = add(parent, 'a', text, cls);
    node.href = href; node.rel = 'noreferrer noopener'; return node;
  }
  function option(select, value, text) {
    const opt = add(select, 'option', text); opt.value = value; return opt;
  }
  function kv(list, key, value) { add(list, 'dt', key); add(list, 'dd', value); }
  function list(parent, values) {
    const u = add(parent, 'ul');
    for (const v of values) add(u,'li',v);
    return u;
  }
  function project(p) {
    const lat = Math.max(-85, Math.min(85, p[1]));
    return [p[0] * Math.PI / 180, -Math.log(Math.tan(Math.PI/4 + lat*Math.PI/360))];
  }
  function extents(coords) {
    let lo = [Infinity,Infinity], hi = [-Infinity,-Infinity];
    for (const raw of coords) {
      const p=project(raw);
      for (let i=0;i<2;i++) {lo[i]=Math.min(lo[i],p[i]); hi[i]=Math.max(hi[i],p[i]);}
    }
    return [lo,hi];
  }
  function fit(coords, w, h, minSpan=.0015, pad=.14) {
    const [lo,hi]=extents(coords);
    const sw=Math.max(hi[0]-lo[0], minSpan), sh=Math.max(hi[1]-lo[1], minSpan);
    const scale=Math.min(w*(1-pad*2)/sw, h*(1-pad*2)/sh);
    return {cx:(lo[0]+hi[0])/2, cy:(lo[1]+hi[1])/2, scale};
  }
  function pixels(coords, camera, w,h) {
    const p=project(coords);
    return [w/2+(p[0]-camera.cx)*camera.scale, h/2+(p[1]-camera.cy)*camera.scale];
  }
  // With the fixed geographic projection, the active SVG path is a direct
  // vector transform of the saved line. We do not synthesize connector lines.
  function path(coords,camera,w,h) {
    return coords.map((p,i) => {
      const xy=pixels(p,camera,w,h);
      return (i===0?'M':'L')+xy.map(v=>v.toFixed(2)).join(' ');
    }).join('');
  }

  const W=760,H=490, map = el('map');
  const grid = custom(map, 'g', {'aria-hidden':'true'});
  const roadLayer = custom(map, 'g', {'aria-hidden':'true'});
  const cityLayer = custom(map, 'g', {'aria-hidden':'true'});
  const fullExtent = [...data.cities.map(c=>c.coords), ...road.gateways.filter(g=>g.coords).map(g=>g.coords)];
  // Include extrema of real archived lines so the reset view never clips a long detour.
  for(const p of road.pairs){
    const c=p.geometry?.coordinates;
    if(!c)continue;
    let minX=c[0],maxX=c[0],minY=c[0],maxY=c[0];
    for(const v of c){
      if(v[0]<minX[0])minX=v;if(v[0]>maxX[0])maxX=v;
      if(v[1]<minY[1])minY=v;if(v[1]>maxY[1])maxY=v;
    }
    fullExtent.push(minX,maxX,minY,maxY);
  }
  const home=fit(fullExtent,W,H);
  let view={...home}, active=null, pending=false;
  const renderMap = () => {
    pending=false;
    grid.replaceChildren(); roadLayer.replaceChildren(); cityLayer.replaceChildren();
    for (let k=1;k<7;k++) custom(grid,'line',{x1:k*108.5,x2:k*108.5,y1:0,y2:H,class:'gridline'});
    for (let k=1;k<5;k++) custom(grid,'line',{x1:0,x2:W,y1:k*98,y2:k*98,class:'gridline'});
    const coord = active?.geometry?.coordinates;
    if (coord?.length > 1) custom(roadLayer,'path',{d:path(coord,view,W,H),class:'r-focus'});
    // Keep names and targets readable on narrower devices and across zoom levels.
    const displayedWidth=map.getBoundingClientRect().width || W;
    const pxScale=Math.max(.43,Math.min(1.25,displayedWidth/W));
    for (const c of data.cities) {
      const [x,y]=pixels(c.coords,view,W,H);
      if (x<(-12)||y<(-12)||x>W+12||y>H+12) continue;
      const selected=c.id===el('origin').value||c.id===el('destination').value;
      const r=(selected?5.8:4.7)/pxScale;
      custom(cityLayer,'circle',{cx:x,cy:y,r,class:selected?'node focus':'node'});
      const anchor=x>W*.72?'end':'start';
      const textX=x+(anchor==='end'?-1:1)*(r+4/pxScale);
      const textY=y-(r+3)/pxScale;
      custom(cityLayer,'text',{x:textX,y:Math.max(16,textY),'text-anchor':anchor,
        'font-size':Math.max(12,13/pxScale),class:'map-caption'},c.name);
    }
    if (coord?.length>1) {
      for (const endpoint of [coord[0],coord.at(-1)]) {
        const [x,y]=pixels(endpoint,view,W,H), size=3.4/pxScale;
        custom(cityLayer,'rect',{x:x-size,y:y-size,width:2*size,height:2*size,
          transform:'rotate(45 '+x+' '+y+')',class:'gateway'});
      }
    }
  };
  function redraw() {
    if (pending) return; pending=true;
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(renderMap); else renderMap();
  }
  function boundedView(cx,cy,scale) {
    const limit=home.scale;
    view={cx:Math.max(home.cx-W/limit, Math.min(home.cx+W/limit,cx)),
          cy:Math.max(home.cy-H/limit, Math.min(home.cy+H/limit,cy)),scale};
    redraw();
  }
  function zoom(factor,x=W/2,y=H/2) {
    const ns=Math.max(home.scale*.6,Math.min(home.scale*24,view.scale*factor));
    boundedView(view.cx+(x-W/2)*(1/view.scale-1/ns),view.cy+(y-H/2)*(1/view.scale-1/ns),ns);
  }
  function local(e) {
    const r=map.getBoundingClientRect();
    const scale=Math.min(r.width/W,r.height/H);
    if (!scale) return [W/2,H/2];
    return [(e.clientX-r.left-(r.width-W*scale)/2)/scale,
            (e.clientY-r.top-(r.height-H*scale)/2)/scale];
  }
  map.addEventListener('wheel',e=>{
    if (e.ctrlKey || Number.isFinite(e.deltaY)) {
      e.preventDefault(); zoom(Math.exp(-Math.max(-120,Math.min(120,e.deltaY))*.003),...local(e));
    }
  },{passive:false});
  const fingers=new Map();
  map.addEventListener('pointerdown',e=>{
    if (e.button!==0 && e.pointerType!=='touch')return;
    if (fingers.size>=2)return;
    map.setPointerCapture?.(e.pointerId);
    fingers.set(e.pointerId,local(e));
  });
  map.addEventListener('pointermove',e=>{
    if (!fingers.has(e.pointerId))return;
    const before=[...fingers.values()], p=local(e);
    fingers.set(e.pointerId,p); const after=[...fingers.values()];
    const center=arr=>[0,1].map(i=>arr.reduce((s,x)=>s+x[i],0)/arr.length);
    const [bx,by]=center(before), [ax,ay]=center(after);
    boundedView(view.cx+(bx-ax)/view.scale,view.cy+(by-ay)/view.scale,view.scale);
    if (after.length===2) {
      const len=a=>Math.hypot(a[1][0]-a[0][0],a[1][1]-a[0][1]);
      if(len(before)>2 && len(after)>2)zoom(len(after)/len(before),ax,ay);
    }
  });
  for (const name of ['pointerup','pointercancel','lostpointercapture'])
    map.addEventListener(name,e=>fingers.delete(e.pointerId));
  function reset() {view={...home}; redraw();}
  el('plus').addEventListener('click',()=>zoom(1.25));
  el('minus').addEventListener('click',()=>zoom(.8));
  el('reset').addEventListener('click',reset);
  el('focus').addEventListener('click',()=>{
    if(active?.geometry){
      const o=fit(active.geometry.coordinates,W,H,.0007,.17);
      boundedView(o.cx,o.cy,Math.min(home.scale*24,o.scale));
    }
  });
  map.addEventListener('keydown',e=>{
    const f={'+':()=>zoom(1.25),'=':()=>zoom(1.25),'-':()=>zoom(.8),Home:reset,
      ArrowLeft:()=>boundedView(view.cx-45/view.scale,view.cy,view.scale),
      ArrowRight:()=>boundedView(view.cx+45/view.scale,view.cy,view.scale),
      ArrowUp:()=>boundedView(view.cx,view.cy-45/view.scale,view.scale),
      ArrowDown:()=>boundedView(view.cx,view.cy+45/view.scale,view.scale)}[e.key];
    if(f){e.preventDefault();f();}
  });
  if(typeof ResizeObserver==='function')new ResizeObserver(redraw).observe(map);

  function compare() {
    const root=el('comparison');
    for (const c of data.cities) {
      const tr=add(root,'tr',null,'city-row'), title=add(tr,'th'); title.scope='row';
      link(title,c.name,cityLink(c));
      const n=c.cohort;
      add(tr,'td',qty(n.total),'numeric');
      const cell=add(tr,'td',n.attached?qty(n.good)+' из '+qty(n.attached)+' ('+qty(100*n.good/n.attached)+' %)':'Не оценено','numeric');
      if(n.total>0) {
        const bar=add(cell,'div',null,'coverage');bar.setAttribute('aria-hidden','true');
        for (const [k, cls] of [['good',''],['gap','gap'],['unknown','miss']]) {
          const seg=add(bar,'b',null,cls);seg.style.width=(100*n[k]/n.total)+'%';
        }
      }
      add(tr,'td',qty(n.gap),'numeric');add(tr,'td',qty(n.unknown),'numeric');
      add(tr,'td',qty(c.individual_scenarios),'numeric');
    }
    el('coverage-explain').textContent='Для каждого ориентира проверены два пути: от ближайшего узла прибытия до него и от него до ближайшего места питания. Порог для каждого пути '+qty(data.thresholds.minutes)+' минут. Снимок и параметры одинаковы для всех городов.';
  }

  function details() {
    const src=cities.get(el('origin').value), dst=cities.get(el('destination').value);
    const parent=el('road-detail');parent.replaceChildren();
    const box=add(parent,'div',null,'stat');
    add(box,'div','Физическая дорога','eyebrow');
    active=src&&dst&&src!==dst?(pairs.get(pairKey(src.id,dst.id))||null):null;
    el('focus').disabled=!active?.geometry;
    el('leg-gate').hidden=el('leg-focus').hidden=!active?.geometry;
    if (src&&dst&&src!==dst) add(box,'h3',src.name+' → '+dst.name);
    if (active?.geometry) {
      add(box,'div',qty(active.distance_m/1000)+' км','metric');
      add(box,'p','Длина рассчитана по допустимым дорогам между расчётными привязками. Ни время, ни возможность поездки регулярным транспортом не следуют из этого числа.','small muted');
      const g1=active.origin_gateway_id||active.origin_gateway, g2=active.destination_gateway_id||active.destination_gateway;
      const gates=[g1,g2].map(g=>road.gateways.find(x=>x.id===g)).filter(Boolean);
      if(gates.length===2) {
        const rows=add(box,'dl',null,'small');
        for(const [role,g] of [['Начало',gates[0]],['Конец',gates[1]]]) {
          const kind={railway_station:'ж/д станции',bus_station:'автовокзала'}[g.source_hub?.kind]||'точки прибытия';
          kv(rows,role, 'Дорожный узел около '+kind+' «'+(g.source_hub?.name||cities.get(g.city).name)+'»'+
            (typeof g.snap_distance_m==='number'?' · '+qty(g.snap_distance_m)+' м от точки на OSM по прямой.':'.'));
        }
        add(box,'p','Дорожный узел не совпадает с подтверждённым въездом или входом на станцию. Смещение не включено в длину.','small muted');
      }
    } else {
      add(box,'div',active?.status==='no_path_in_model'?'Путь не найден в графе':'Не оценено','metric');
      add(box,'p',src===dst?'Выберите два разных города.':
        active ? 'Для этого направления нет подтверждённой линии в сохранённой модели. Это не доказательство отсутствия дороги.'
          : 'Проверенная трасса для этого направления пока не загружена. Линия по прямой не рисуется.','small muted');
    }
    const s=el('service-detail');s.replaceChildren();
    const t=add(s,'div',null,'stat');
    add(t,'div','Опубликованные рейсы','eyebrow');
    const tt=data.timetable;
    const record=src&&dst?schedules.get(pairKey(src.id,dst.id)):null;
    add(t,'h3',record?qty(record.scheduled_trip_count)+' в источнике':'Не оценены');
    if(tt.status==='scheduled_only'){
      add(t,'p','Дата: '+date(tt.service_date)+'. '+tt.source_authority+' · '+tt.timezone+'.','small');
      if(record?.earliest_departure&&record?.latest_departure)
        add(t,'p','Первое и последнее предусмотренное отправление: '+record.earliest_departure+' / '+record.latest_departure+'.','small');
      if(!record)add(t,'p','Для этой пары нет строки в подтверждённом наборе. Это не значит, что рейсов нет.','small muted');
      if(tt.source_url)link(t,'Источник расписания',tt.source_url);
      add(t,'p','Только рейсы, перечисленные в этом источнике. Выполнение, полный охват перевозчиков и пересадки не подтверждены.','small muted');
    } else {
      add(t,'p','Нет проверенного расписания для расчётной даты. Городские остановки на OSM сами по себе не подтверждают маршрут и частоту.','small muted');
    }
    reset();
  }
  function roadMatrix() {
    if (!road.pairs.length) return;
    const section=el('road-title').parentNode;
    const disclosure=add(section,'details');add(disclosure,'summary','Длины путей по направлениям');
    add(disclosure,'p','Нажмите длину, чтобы открыть соответствующий путь на карте. Пустая ячейка означает, что сравнение для этого направления не получено.','small muted');
    const wrapper=add(disclosure,'div',null,'scroll-table');
    const table=add(wrapper,'table');
    const header=add(add(table,'thead'),'tr'); add(header,'th','Откуда → куда');
    for(const c of data.cities){const h=add(header,'th',c.name);h.scope='col';}
    const body=add(table,'tbody');
    for(const from of data.cities){
      const row=add(body,'tr'), h=add(row,'th',from.name);h.scope='row';
      for(const to of data.cities){
        const cell=add(row,'td',null,'numeric');
        const pair=pairs.get(pairKey(from.id,to.id));
        if(pair?.geometry) {
          const btn=add(cell,'button',qty(pair.distance_m/1000)+' км');
          btn.setAttribute('aria-label',from.name+' → '+to.name+': '+btn.textContent);
          btn.addEventListener('click',()=>{
            el('origin').value=from.id;el('destination').value=to.id;details();el('origin').focus();
          });
        } else if(pair) cell.textContent=/no_(route|path)/.test(pair.status)?'Нет пути в графе':'Не оценено';
        else cell.textContent='—';
      }
    }
  }

  const metricNames={both_within:'Оба пути укладываются',food_within:'Путь к питанию укладывается',
    arrival_within:'Путь от прибытия укладывается',modeled_gap:'Есть разрыв',overall_unknown:'Не оценены'};
  const cats={parking:'Парковка',visitor_information:'Туристическая информация',public_toilet:'Общественный туалет',
    bus_station:'Автовокзал',railway_station:'Железнодорожная станция'};
  function planLabel(p) {
    return p.kind==='existing_walk_choices'?'Навигация по существующим путям':
      ('Сервис питания · площадок: '+qty(p.site_ids?.length));
  }
  function portfolioMap(parent,plan,block) {
    const selected=new Set(plan.site_ids||[]);
    const gainIds=new Set(plan.newly_reached_known_food_gaps||[]);
    const candidates=block.candidate_sites.filter(site=>selected.has(site.id));
    const gains=block.gains.filter(g=>gainIds.has(g.id));
    const used=new Set(plan.addresses_diagnosis_ids||[]);
    const prior=(block.diagnosis_points||[]).filter(g=>g.diagnoses.some(d=>used.has(d))&&!gainIds.has(g.id));
    if(!candidates.length) return;
    add(parent,'h3','Где проверять площадки');
    add(parent,'p','Ромбы — возможные площадки, зелёные точки — новый путь к питанию по модели, серые — остальные исходные разрывы этого типа. Схема не подтверждает наличие или открытие сервиса.','small muted');
    const w=680,h=265;
    const sheet=custom(parent,'svg',{viewBox:'0 0 '+w+' '+h,role:'img',class:'portfolio-map','aria-label':'Расположение расчётных площадок и ориентиров с изменением'});
    const all=[...candidates.map(site=>site.mapped_point),...gains.map(g=>g.coords),...prior.map(g=>g.coords)];
    const frame=fit(all,w,h,.0003,.19);
    for (const g of prior) {
      const [x,y]=pixels(g.coords,frame,w,h);
      const c=custom(sheet,'circle',{cx:x,cy:y,r:3.3,class:'node prior-deficit'});
      if(g.label)custom(c,'title',{},g.label);
    }
    for (const g of gains) {
      const [x,y]=pixels(g.coords,frame,w,h);
      const c=custom(sheet,'circle',{cx:x,cy:y,r:5,class:'node'});
      if(g.label)custom(c,'title',{},g.label);
    }
    candidates.forEach((s,i)=>{
      const [x,y]=pixels(s.mapped_point,frame,w,h);
      const match=gains.find(g=>g.id===s.id||Math.hypot(
        x-pixels(g.coords,frame,w,h)[0],y-pixels(g.coords,frame,w,h)[1])<5);
      const size=match?8.5:5;
      const r=custom(sheet,'rect',{x:x-size,y:y-size,width:2*size,height:2*size,
        transform:'rotate(45 '+x+' '+y+')',class:'gateway'+(match?' overlap':'')});
      custom(r,'title',{},'Условная площадка: '+(s.name||s.id)+(match?' · В этом месте также отмечен исходный ориентир с новым путём к питанию.':''));
      custom(sheet,'text',{x:x+size+5,y:y-size-1,'font-size':16,class:'map-caption'},String(i+1));
    });
    const l=add(parent,'ol');
    for (const s of candidates) add(l,'li',(s.name||s.id)+(cats[s.category]?' · '+cats[s.category]:'')+
      (typeof s.attachment_offset_m==='number'?' · '+qty(s.attachment_offset_m)+' м до узла графа':''));
  }
  function portfolioResult() {
    const c=cities.get(el('portfolio-city').value);
    const b=plans.get(c?.id);
    const parent=el('portfolio-detail');parent.replaceChildren();
    if(!b){
      add(parent,'p','Для этого города подтверждённый совместный расчёт ещё не загружен. Отдельные варианты остаются в отчёте города.','notice');
      if(c)link(parent,'Открыть отчёт '+c.name,cityLink(c),'local-link');
      return;
    }
    const p=b.packages.find(s=>s.id===el('portfolio-select').value);
    if(!p) {
      add(parent,'p','Пакет мер не сформирован. Это не означает отсутствия потенциала.','notice');
      link(parent,'К отчёту города',cityLink(c),'local-link');return;
    }
    const top=add(parent,'div',null,'reading-grid');
    const baseline=add(top,'div',null,'stat');
    add(baseline,'div','Одинаковая база','eyebrow');add(baseline,'h3',qty(b.fixed_landmark_count)+' ориентиров OSM');
    add(baseline,'p','Охват считается на тех же точках до и после. Метрики с неизвестным результатом не становятся нулём.','small muted');
    const intervention=add(top,'div',null,'stat');
    add(intervention,'div','Что меняется','eyebrow');
    add(intervention,'h3',planLabel(p));
    if(p.kind==='existing_walk_choices'){
      add(intervention,'p','Показывает существующие варианты для '+qty(p.unique_modeled_pairs_labeled)+' уникальных пар. Сеть и охват не меняются.','small muted');
    } else {
      add(intervention,'p','Модель добавляет предполагаемый сервис питания в выбранных точках. Сеть и пешие пути от узлов прибытия остаются как были.','small muted');
    }
    const table=add(add(parent,'div',null,'scroll-table'),'table');
    const head=add(add(table,'thead'),'tr');
    for (const s of ['Что сравниваем','До','В пакете','Разница']) {const h=add(head,'th',s);h.scope='col';}
    const body=add(table,'tbody');
    for (const [k,title] of Object.entries(metricNames)){
      const values=p.coverage[k]||{};const row=add(body,'tr');const h=add(row,'th',title);h.scope='row';
      add(row,'td',qty(values.before),'numeric');add(row,'td',qty(values.after),'numeric');
      add(row,'td',delta(values.delta),'numeric');
    }
    if(p.decision_note)add(parent,'p',p.decision_note,'notice');
    if(p.affected_population?.landmark_records>0){
      const pop=p.affected_population;
      add(parent,'p','Изменённый путь к питанию: '+qty(pop.landmark_records)+' ориентиров на '+qty(pop.unique_walking_graph_nodes)+' уникальных узлах. Это не число людей.','small muted');
    }
    if(p.kind==='existing_walk_choices'&&b.food_portfolio_status==='no_added_known_coverage_at_tested_premises')
      add(parent,'p','На проверенных площадках модель не нашла дополнительного охвата питания. Другие площадки не исключены.','small muted');
    if(p.kind==='hypothetical_food_service'){
      const v=add(parent,'p',null,'notice');
      v.textContent='Условный эффект. Не проверены права на площадки, разрешения, затраты, спрос и часы работы. Это не решение об открытии новых точек.';
      if(typeof p.overlap_duplicate_gain_count==='number'&&p.overlap_duplicate_gain_count>0)
        add(parent,'p','Пересечение учтено: '+qty(p.overlap_duplicate_gain_count)+' повторов исключено из суммарного охвата.','small muted');
      portfolioMap(parent,p,b);
    }else if(p.routing_scenarios.length){
      const d=add(parent,'details');add(d,'summary','Варианты для навигации');
      list(d,p.routing_scenarios.map(s=>s.title||s.id));
    }
    if(Array.isArray(b.diagnostics)){
      const used=new Set(p.addresses_diagnosis_ids||[]);
      const rows=b.diagnostics.filter(r=>used.has(r.id));
      if(rows.length){
        add(parent,'h3','На какой разрыв отвечает пакет');
        list(parent,rows.map(r=>r.label+(typeof r.baseline_count==='number'?': '+qty(r.baseline_count):'')));
      }
    }
    if(b.diagnostics?.length){
      const d=add(parent,'details');add(d,'summary','Что проверить в этом городе перед решениями');
      for(const row of b.diagnostics){
        add(d,'h3',row.label+(typeof row.baseline_count==='number'?' · '+qty(row.baseline_count):''));
        if(row.verification?.action)add(d,'p',row.verification.action,'small');
      }
    }
    link(add(parent,'div',null,'panel-actions'),'Открыть городской отчёт и карту',cityLink(c),'local-link');
  }
  function portfolioPick() {
    const b=plans.get(el('portfolio-city').value), select=el('portfolio-select');
    select.replaceChildren();
    for(const p of b?.packages||[])option(select,p.id,planLabel(p));
    if(!select.options.length)option(select,'','Нет совместного расчёта');
    select.disabled=!b?.packages.length;
    portfolioResult();
  }
  function sources() {
    const parent=el('sources');
    const intro=add(parent,'p');
    link(intro,'Версия методики и воспроизводимый запуск',data.method_url);
    const m=add(parent,'dl',null,'meta small');
    kv(m,'Снимок OSM',data.snapshot);kv(m,'SHA-256 снимка',data.pbf_sha256);
    kv(m,'Общий SHA-256 городского расчёта',data.method);
    const a=add(parent,'details');add(a,'summary','Городские отчёты и контрольные суммы');
    const t=add(a,'ul',null,'small meta');
    for(const c of data.cities){
      const item=add(t,'li');
      link(item,c.name,cityLink(c));
      link(item,' · контур OSM','https://www.openstreetmap.org/'+c.boundary_id);
      add(item,'div','Отчёт SHA-256: '+c.report_sha256+'. ID запуска: '+c.run_id);
      const b=plans.get(c.id);
      if(b)add(item,'div','Пакеты SHA-256: '+b.artifact_sha256);
    }
    for(const [key,title] of [['regional','Межгородской расчёт'],['timetable','Сохранённое расписание'],['proxy-sensitivity','Проверка привязки']]){
      if(data.artifact_sha256[key])kv(m,title+' · SHA-256',data.artifact_sha256[key]);
    }
    const sens=road.proxy_sensitivity;
    if(sens){
      add(parent,'h3','Проверка выбора дорожного узла');
      add(parent,'p','На том же графе простая привязка дала '+qty(sens.initial)+' из '+qty(sens.total)+
        ' направлений, привязка с проверенным двусторонним выездом по одной дороге — '+qty(sens.selected)+
        ' из '+qty(sens.total)+'. Сменилось правило расчёта, а не дорожная сеть. Это не эффект строительства и не проверка фактического въезда.','small');
    }
    add(parent,'h3','Что ещё надо проверить');
    list(parent,[
      'Контур поселения из OSM используется для анализа, а не для юридического определения границы.',
      'Разметка лестниц и входов может быть неполной; выбранные пути не сертифицированы как безбарьерные.',
      'Точки с известным модельным показателем не равны реальным визитам. Данные о нагрузке и фактических поездках не подставляются.',
      ...road.limitations
    ]);
  }
  for(const c of data.cities){
    option(el('origin'),c.id,c.name);option(el('destination'),c.id,c.name);option(el('portfolio-city'),c.id,c.name);
  }
  if(data.cities.length>1)el('destination').selectedIndex=1;
  else el('swap').disabled=true;
  el('snapshot').textContent=qty(data.cities.length)+' городов · OSM '+date(data.snapshot)+' · исходные отчёты не пересчитываются';
  el('road-coverage').textContent=road.pairs.length
    ? 'Пути получены для '+qty(road.pairs.filter(p=>p.geometry).length)+' из '+qty(road.pairs.length)+' направленных пар.'
    : 'Межгородской сетевой расчёт не загружен.';

  el('origin').addEventListener('change',details);el('destination').addEventListener('change',details);
  el('swap').addEventListener('click',()=>{
    const a=el('origin').value;
    el('origin').value=el('destination').value;el('destination').value=a;
    details();
  });
  el('portfolio-city').addEventListener('change',portfolioPick);
  el('portfolio-select').addEventListener('change',portfolioResult);
  compare();details();roadMatrix();portfolioPick();sources();
})();
