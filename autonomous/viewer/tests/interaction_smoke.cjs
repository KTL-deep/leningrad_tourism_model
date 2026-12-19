/* Run the generated HTML's exact inline JS against a minimal, stateful DOM.
 * This intentionally verifies behavior/visible text, not CSS layout or native gestures. */
'use strict';
const fs=require('node:fs');const vm=require('node:vm');const assert=require('node:assert/strict');
class Element {
  constructor(tag,id){this.tag=tag;this.id=id;this.kids=[];this.items={};this.handlers={};this.style={};
    this._text='';this._value='';this.selectedIndex=0;this.hidden=false;this.disabled=false;}
  set textContent(t){this._text=String(t);this.kids=[];}
  get textContent(){return this._text+this.kids.map(x=>x.textContent).join(' ');}
  append(n){n.parentNode=this;this.kids.push(n);}
  replaceChildren(...n){this.kids=[];this._text='';this.selectedIndex=0;for(const x of n)this.append(x);}
  get options(){return this.kids.filter(n=>n.tag==='option');}
  set value(v){if(this.tag==='select') this.selectedIndex=this.options.findIndex(n=>n.value===v);else this._value=v;}
  get value(){return this.tag==='select'?(this.options[this.selectedIndex]?.value||''):this._value;}
  setAttribute(k,v){this.items[k]=String(v);}
  addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);}
  fire(name,props={}){for(const fn of(this.handlers[name]||[]))fn({preventDefault(){},...props});}
  focus(){this.focused=true;}
  getBoundingClientRect(){return {width:380,height:340,left:0,top:0};}
  setPointerCapture(){}
  descendants(predicate){return this.kids.flatMap(c=>[...(predicate(c)?[c]:[]),...c.descendants(predicate)]);}
}
function start(file){
  const html=fs.readFileSync(file,'utf8');
  const r=html.match(/<script id="regional-data" type="application\/json">([\s\S]*?)<\/script>/);
  const a=html.match(/<script>\s*([\s\S]*?)<\/script>/);
  assert(r&&a,'generated HTML includes both inline scripts');
  const nodes=Object.fromEntries([...html.matchAll(/<([a-z0-9-]+)[^>]*? id="([a-z0-9-]+)"/gi)].map(m=>[m[2],new Element(m[1],m[2])]));
  nodes['regional-data'].textContent=r[1];
  const roadSection=new Element('section');
  roadSection.append(nodes['road-title']);
  const frames=[];
  const doc={getElementById:id=>nodes[id],createElement:k=>new Element(k),createElementNS:(_,k)=>new Element(k)};
  vm.runInNewContext(a[1],{document:doc,requestAnimationFrame:cb=>frames.push(cb),Intl,
      ResizeObserver:class {constructor(cb){this.cb=cb;}observe(){this.cb();}}});
  function paint(){while(frames.length)frames.shift()();}
  paint();
  return {nodes,d:JSON.parse(r[1]),paint,roadSection};
}
const {nodes:n,d,paint,roadSection}=start(process.argv[2]);
assert.equal(n.comparison.kids.length,d.cities.length);
assert.equal(n.origin.options.length,d.cities.length);
assert.match(n['coverage-explain'].textContent,/15 минут/);
assert.match(n['sources'].textContent,/SHA-256/);
const vyborg=d.cities.find(c=>c.id==='vyborg');
if(vyborg) {
  assert(n.comparison.textContent.includes('273 из 396'));
  assert(n.comparison.textContent.includes('443'));
}
assert(n['sources'].descendants(x=>x.tag==='a').every(x=>/^https:\/\/|^\.\.\/cities\//.test(x.href)));
const f=d.regional.pairs.find(p=>p.geometry);
const path=()=>n.map.descendants(x=>x.tag==='path')[0]?.items.d;
if (f) {
  n.origin.value=f.origin;n.destination.value=f.destination;n.destination.fire('change');paint();
  assert(path().startsWith('M'));assert(n['road-detail'].textContent.includes('км'));
  const base=path();n['plus'].fire('click');paint();assert.notEqual(path(),base);
  n.map.fire('keydown',{key:'ArrowRight'});paint();assert.notEqual(path(),base);
  n.map.fire('pointerdown',{button:0,pointerId:1,clientX:40,clientY:100});
  n.map.fire('pointermove',{pointerId:1,clientX:140,clientY:145});paint();
  n.map.fire('pointerup',{pointerId:1});
  assert.notEqual(path(),base);
  n.reset.fire('click');paint();assert.equal(path(),base);
  n.focus.fire('click');paint();assert.notEqual(path(),base);
  const selected=n.origin.value;
  n.swap.fire('click');paint();assert.equal(n.destination.value,selected);
  assert.equal(roadSection.descendants(x=>x.tag==='table').length,1);
} else {
  assert.equal(path(),undefined);assert(n.focus.disabled);
  assert.match(n['road-detail'].textContent,/Не оценено/);
}
if(d.regional.proxy_sensitivity){
  assert.match(n['sources'].textContent,/25 из 30/);
  assert.match(n['sources'].textContent,/30 из 30/);
  assert.match(n['road-detail'].textContent,/от точки на OSM по прямой/);
  assert.match(n['road-detail'].textContent,/не совпадает с подтверждённым въездом/);
}
if(d.timetable.status==='unavailable'){
  assert.match(n['service-detail'].textContent,/Не оценены/);
  assert.match(n['service-detail'].textContent,/Нет проверенного расписания/);
}
const p=d.portfolios.cities.find(p=>p.city_id==='vyborg'&&p.packages.some(p=>p.id==='service_2'));
if(p) {
  n['portfolio-city'].value=p.city_id;n['portfolio-city'].fire('change');
  n['portfolio-select'].value='service_2';n['portfolio-select'].fire('change');
  assert.match(n['portfolio-detail'].textContent,/Путь к питанию укладывается 284 288 \+4/);
  assert.match(n['portfolio-detail'].textContent,/Оба пути укладываются 273 273 0/);
  assert.match(n['portfolio-detail'].textContent,/Не оценены 47 47 0/);
  assert.match(n['portfolio-detail'].textContent,/площадки|площадок/);
  assert(n['portfolio-detail'].descendants(x=>x.tag==='rect').length>=2);
  assert(n['portfolio-detail'].descendants(x=>x.tag==='circle').length>=4);
}
console.log('PASS generated HTML interaction:',d.cities.length,'cities,',d.regional.pairs.length,'directed records,',d.portfolios.cities.length,'portfolio cities');
