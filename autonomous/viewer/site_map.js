const mapModes = {before:'Было', after:'Стало', both:'Вместе'};
const SVG_NS = 'http://www.w3.org/2000/svg';
let mapMode = 'both';
let currentMap = null;
const svg = el('scenario-map');

function svgNode(parent, tag, attrs, value) {
 const node = document.createElementNS(SVG_NS, tag);
 for (const [k,v] of Object.entries(attrs)) node.setAttribute(k, v);
 if (value) node.textContent = value;
 parent.append(node);
 return node;
}
function legend(items) {
 el('map-legend').replaceChildren();
 for(const [key, label] of items) {
  const item=add(el('map-legend'),'li','');
  add(item,'span','').className='map-key '+key;
  add(item,'span',label);
 }
}
function projection(points) {
 let w=180,e=-180,s=90,n=-90;
 for(const [x,y] of points){w=Math.min(w,x);e=Math.max(e,x);s=Math.min(s,y);n=Math.max(n,y)}
 const factor=Math.max(.15,Math.cos((s+n)/2*Math.PI/180));
 const extent=Math.max((e-w)*factor,.0015);
 const latSpan=Math.max(n-s,.0015);
 const scale=Math.min(570/extent,305/latSpan);
 const p=([x,y])=>[360+(x-(e+w)/2)*factor*scale,195+((s+n)/2-y)*scale];
 p.metresPerUnit=111320/scale;
 return p;
}
function path(points,p,closed=false) {
 return points.map((xy,i)=>{const [x,y]=p(xy);return (i?'L':'M')+x.toFixed(1)+' '+y.toFixed(1)}).join('')+(closed?'Z':'');
}
function differingLegs(from,other) {
 const key=(a,b)=>[a.join(','),b.join(',')].sort().join('|');
 const known=new Set(other.slice(1).map((b,i)=>key(other[i],b)));
 return from.slice(1).flatMap((b,i)=>known.has(key(from[i],b))?[]:[[from[i],b]]);
}
function pin(point,p,kind,label) {
 const [x,y]=p(point.xy);
 if(x<8||x>712||y<8||y>372)return;
 const name=point.label ? label+': '+point.label : label;
 const g=svgNode(svg,'g',{class:'map-pin '+kind,transform:'translate('+x.toFixed(1)+' '+y.toFixed(1)+')'});
 svgNode(g,'title',{},name);
 if(kind==='added') svgNode(g,'path',{d:'M0 -10 L10 0 L0 10 L-10 0Z'});
 else svgNode(g,'circle',{r:kind==='existing'?3.5:6});
 if(kind!=='existing'){
  g.setAttribute('tabindex','0');g.setAttribute('role','button');g.setAttribute('aria-label',name);
  const show=()=>{el('map-detail').textContent=name};
  g.addEventListener('click',show);
  g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();show()}});
 }
}
function renderMap(city,option) {
 currentMap=[city,option];
 const base=city.map;
 const m=option?.map;
 const focus=m?.kind==='walk'?[...m.before,...m.after]:
             m?.kind==='food'?[...m.added,...m.changed].map(x=>x.xy):
             base.boundary.flat();
 const points=focus.length?focus:[...base.major,...base.streets].flat();
 el('map-panel').hidden=!points.length;
 svg.replaceChildren();el('map-detail').textContent='';
 if(!points.length)return;
 el('map-controls').hidden=!m;
 el('map-caption').textContent=m?.kind==='walk'?m.endpoints.map(x=>x.label).join(' → '):
     m?.kind==='food'?'Отмечены возможные места и только те ориентиры, для которых питание окажется в пределах порога по модели.':
     'Граница и улицы из снимка OpenStreetMap.';
 for(const b of el('map-controls').querySelectorAll('button'))
  b.setAttribute('aria-pressed',String(b.value===mapMode));
 const p=projection(points);
 function lines(list,style,close=false){
  if(list.length)svgNode(svg,'path',{d:list.map(v=>path(v,p,close)).join(''),class:style});
 }
 lines(base.boundary,'city-boundary',true);
 lines(base.streets,'context-street');lines(base.major,'context-major');
 const before=mapMode!=='after', after=mapMode!=='before';
 if(m?.kind==='walk'){
  if(before)lines([m.before],'route-before outline');
  if(after)lines([m.after],'route-after');
  if(before)lines([m.before],'route-before');
  if(before&&after)lines(differingLegs(m.after,m.before),'route-change');
  m.endpoints.forEach((v,i)=>pin(v,p,'endpoint',i?'Конец':'Начало'));
  legend([...(before?[['key-before','Исходный маршрут']]:[]),...(after?[['key-after','Предложенный маршрут']]:[]),...(after&&before?[['key-change','Изменённый участок']]:[])]);
 }else if(m?.kind==='food'){
  base.food.forEach(v=>pin(v,p,'existing','Точка питания в OSM'));
  m.changed.forEach(v=>pin(v,p,after?(before?'gain-both':'gain'):'gap',after?'Питание в пределах порога по модели':'Питание вне порога по модели'));
  if(after)m.added.forEach(v=>pin(v,p,'added','Возможное место для питания'));
  legend([['key-existing','Точка питания в OSM'],...(after?[['key-added','Возможная новая точка']]:[]),
    [after?(before?'key-both':'key-gain'):'key-gap',after?'Ориентир получает доступ к питанию':'Ориентир без доступа в пределах порога']]);
 }else legend([]);
 const approx=p.metresPerUnit*95;
 const decade=10**Math.floor(Math.log10(approx));
 const metres=[1,2,5,10].map(v=>v*decade).find(v=>v>=approx*.7);
 const len=metres/p.metresPerUnit;
 svgNode(svg,'path',{d:'M22 386v6m0 -3h'+len.toFixed(1)+'m0 -3v6',class:'map-scale'});
 svgNode(svg,'text',{x:22,y:380,class:'map-scale-label'},'≈ '+(metres>=1000?fmt.format(metres/1000)+' км':fmt.format(metres)+' м'));
}
for(const button of el('map-controls').querySelectorAll('button')){
 button.textContent=mapModes[button.value];
 button.addEventListener('click',()=>{mapMode=button.value;if(currentMap)renderMap(...currentMap)});
}
