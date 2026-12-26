// Browser smoke for an already built offline report; uses only a temporary profile.
const {pathToFileURL}=require('node:url');
const path=require('node:path');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {chromium}=require(process.env.VKR_PLAYWRIGHT_MODULE||'playwright-core');
(async()=>{
 const [file,out]=process.argv.slice(2);
 if(!file||!out)throw Error('Usage: node check-decision-ui.cjs <decision/index.html> <new-json>');
 const browser=await chromium.launch({executablePath:process.env.VKR_BROWSER||undefined,headless:true});
 const result=[];let sampleStates=0;const failures=[];const external=[];
 try {
 for(const [w,h] of [[390,844],[844,390],[1280,800]]){
  const page=await browser.newPage({viewport:{width:w,height:h}});
  page.on('pageerror',e=>failures.push(e.message));
  await page.route(/https?:\/\//,r=>{external.push(r.request().url());return r.abort()});
  await page.goto(pathToFileURL(path.resolve(file)).href);
  const city=page.locator('#city'),sc=page.locator('#scenario'),mode=page.locator('#mode');
  const cities=await city.locator('option').count();
  assert(cities>0);
  for(let i=0;i<cities;i++){
   await city.selectOption({index:i});const m=await sc.locator('option').count();assert(m>=1);
   for(let j=0;j<m;j++) {await sc.selectOption({index:j});for(const key of ['normal','incident']){
    await mode.selectOption(key);
    for(const layer of ['before','after','both']){
     const btn=page.locator('button[data-layer="'+layer+'"]');await btn.click();
     assert.equal(await btn.getAttribute('aria-pressed'),'true');
     const state=await page.evaluate(()=>({
      city:document.querySelector('#city').selectedOptions[0].textContent,
      scenario:document.querySelector('#scenario').value,
      title:document.querySelector('#question').textContent,
      width:document.documentElement.scrollWidth,
      svg:document.querySelectorAll('#map>g').length,
      controls:Array.from(document.querySelectorAll('button,select')).filter(x=>x.getClientRects().length&&x.checkVisibility()).map(x=>x.getBoundingClientRect().height),
      geometry:Array.from(document.querySelectorAll('#map polyline')).some(x=>/NaN|undefined|Infinity/.test(x.getAttribute('points'))),
      result:document.querySelector('#trip').textContent}));
     assert(state.title.length>0&&state.result.length>0);assert(state.width<=w+1,'horizontal overflow');
     assert(state.controls.every(n=>n>=44),'small control');assert(!state.geometry,'non-finite SVG point');
     result.push([w,state.city,state.scenario,key,layer,state.svg]);
    }
   }}
  }
  await page.locator('details.box>summary').click();
  for(let i=0;i<cities;i++){await city.selectOption({index:i});const ss=page.locator('#sample'); const cnt=await ss.locator('option').count();
   for(let j=1;j<cnt;j++){await ss.selectOption({index:j});assert(await mode.isDisabled());assert.equal(await sc.locator('option').count(),2);
    for(const id of ['S0','S2']){await sc.selectOption(id);assert((await page.locator('#tags').textContent()).includes(await ss.inputValue()));assert((await page.locator('#trip').textContent()).length>0);sampleStates++}}}
  await page.locator('details.box>summary').click();await city.selectOption({index:0});
  await page.locator('#zi').click();const enlarged=await page.locator('#map').getAttribute('viewBox');assert.notEqual(enlarged,'0 0 800 440');
  await page.locator('#map').focus();await page.keyboard.press('ArrowRight');assert.notEqual(await page.locator('#map').getAttribute('viewBox'),enlarged);
  await page.keyboard.press('Home');assert.equal(await page.locator('#map').getAttribute('viewBox'),'0 0 800 440');
  assert(await page.locator('#places li').count()>0); await page.close();
 }
 assert.deepEqual(failures,[]);assert.deepEqual(external,[]);
 fs.writeFileSync(out,JSON.stringify({states:result.length,fixed_sample_states:sampleStates,viewports:[390,844,1280],errors:failures,external_network:external},null,2),{flag:'wx'});
 console.log(result.length+' offline states passed');
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});
