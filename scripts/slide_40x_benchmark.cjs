// Trace the same WSI at 40x: cold open, cold pan, and warm return.
// Instrumentation is confined to this test browser; application code is untouched.
const { chromium } = require('../frontend/node_modules/playwright');
const fs = require('node:fs/promises');
const path = require('node:path');

async function main() {
  const args = process.argv.slice(2);
  const get = (key, fallback) => args.includes(key) ? args[args.indexOf(key) + 1] : fallback;
  const base = get('--base', 'http://127.0.0.1:8002');
  const output = get('--output', 'reports/slide-40x/baseline.json');
  const rounds = Number(get('--rounds', '3'));
  await fs.mkdir(path.dirname(output), {recursive:true});
  async function api(route, options={}) {
    const r=await fetch(base+route,options);
    if(!r.ok)throw Error(`${r.status}: ${await r.text()}`);
    return r.json();
  }
  const wid='slide-benchmark';
  const source=(await api(`/api/v1/workspaces/${wid}/sources`)).items[0];
  const resource=(await api(`/api/v1/workspaces/${wid}/sources/${source.source_id}/resources`)).items[0];
  if(resource.metadata.dimensions_l0.join('x')!=='70984x46885')throw Error('Expected the previously loaded WSI');
  const ref=Object.fromEntries(['source_id','slide_id','content_version'].map(k=>[k,resource[k]]));
  const browser=await chromium.launch({headless:true});
  const report={browser:browser.version(),headless:true,viewport:[1440,1000],dpr:1,slide:ref,dimensions:resource.metadata.dimensions_l0,
    method:'Fresh browser context and backend encoded/native reset before each round. Before cold pan: wait for the initial viewport to settle, reset backend encoded/native and browser HTTP cache, then reset both OSD tile caches and pan in the same JS task. OS file cache not flushed. Warm return intentionally retains caches.',rounds:[]};
  try {
    for(let round=0;round<rounds;round++) {
      await api('/_benchmark/reset',{method:'POST'});
      const width=1212/70984,height=866/70984;
      await api(`/api/v1/workspaces/${wid}/view-state`,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({viewer_mode:'slide',slide_view:{slide_ref:ref,viewport:{x:.41-width/2,y:.26-height/2,width,height}}})});
      const context=await browser.newContext({viewport:{width:1440,height:1000},deviceScaleFactor:1});
      const page=await context.newPage();
      await page.addInitScript(id=>{
        localStorage.setItem('patchvis.workspace',id);
        window.__paintTrace=[];window.__loadedTrace=[];window.__traceStart=performance.now();
        // OSD registers each viewer in its Map at construction. Capture ONLY the
        // main slide viewer, then use OSD's own draw/load events and public APIs.
        const original=Map.prototype.set;
        Map.prototype.set=function(key,value){
          const result=original.call(this,key,value);
          if(key instanceof HTMLElement && key.dataset.testid==='slide-viewer' && value?.world && value?.viewport && value?.addHandler) {
            window.__wsiViewer=value;
            value.addHandler('tile-loaded',e=>{
              if(e.tiledImage===value.world.getItemAt(0))window.__loadedTrace.push({level:e.tile.level,x:e.tile.x,y:e.tile.y,at_ms:performance.now()-window.__traceStart});
            });
            value.addHandler('tiled-image-drawn',e=>{
              if(e.tiledImage!==value.world.getItemAt(0))return;
              const center=value.viewport.getCenter(true);
              const levels=e.tiles.filter(t=>t.bounds && center.x>=t.bounds.x && center.x<=t.bounds.x+t.bounds.width && center.y>=t.bounds.y && center.y<=t.bounds.y+t.bounds.height).map(t=>t.level);
              const best=levels.length?Math.max(...levels):null;
              const last=window.__paintTrace[window.__paintTrace.length-1];
              if(best!==null&&(!last||last.level!==best))window.__paintTrace.push({level:best,at_ms:performance.now()-window.__traceStart});
            });
          }
          return result;
        };
      },wid);
      let requests=[],pending=new Set(),last=performance.now(),started=0;
      const starts=new Map(),pageErrors=[];
      page.on('pageerror',e=>pageErrors.push(e.message));
      page.on('request',r=>{
        if(!/zoom(?:_files\/|\.dzi)/.test(r.url()))return;
        starts.set(r,performance.now());pending.add(r);
        const level=/zoom_files\/(\d+)\//.exec(r.url());
        requests.push({url:r.url(),level:level?Number(level[1]):null,at_ms:performance.now()-started});
      });
      page.on('response',r=>{if(starts.has(r.request())){const item=requests.find(v=>v.url===r.url()&&v.status===undefined);if(item){item.status=r.status();item.response_ms=performance.now()-starts.get(r.request());}}});
      page.on('requestfinished',r=>{if(starts.has(r)){pending.delete(r);last=performance.now();}});
      page.on('requestfailed',r=>{if(starts.has(r)){pending.delete(r);last=performance.now();const item=requests.find(v=>v.url===r.url()&&!v.failed);if(item)item.failed=r.failure()?.errorText;}});
      const settle=async()=>{
        const deadline=performance.now()+90000;
        while(performance.now()<deadline){
          const ready=await page.getByTestId('slide-viewer').getAttribute('data-ready')==='true';
          if(ready&&!(await page.getByLabel('切片图像加载状态').count())&&pending.size===0&&performance.now()-last>750)return;
          await page.waitForTimeout(35);
        }
        throw Error('Timed out settling the 40x viewport');
      };
      const collect=async(name)=>{
        const observation=await page.evaluate(()=>({paints:window.__paintTrace,loaded:window.__loadedTrace,
          magnification:Number(document.querySelector('[data-testid="slide-magnification"]').dataset.value),
          target:window.__wsiViewer.world.getItemAt(0).source.maxLevel,
          bounds:window.__wsiViewer.viewport.getBounds(true),
          immediate:window.__wsiViewer.world.getItemAt(0).immediateRender}));
        const histogram={},urls={};
        for(const r of requests.filter(r=>r.level!==null)){histogram[r.level]=(histogram[r.level]||0)+1;urls[r.url]=(urls[r.url]||0)+1;}
        const failures=requests.filter(r=>r.failed||r.status>=400);
        const item={round,name,wall_ms:performance.now()-started,levels:histogram,duplicate_urls:Object.values(urls).filter(n=>n>1).length,
          ...observation,failures,pageErrors:[...pageErrors],requests};
        report.rounds.push(item);
        console.log(JSON.stringify({...item,requests:undefined,loaded:undefined}));
        if(failures.length||pageErrors.length)throw Error('Browser/network errors during 40x test');
        if(Math.abs(item.magnification-40)>.1)throw Error(`Not at 40x: ${item.magnification}`);
        if(item.paints.at(-1)?.level!==item.target)throw Error(`Center never reached full resolution: ${JSON.stringify(item.paints)}`);
        return item;
      };
      started=performance.now();last=started;
      await page.goto(base);
      await page.waitForFunction(()=>window.__wsiViewer?.world.getItemCount()>0);
      await settle();
      await collect('cold-open');
      const origin=await page.evaluate(()=>{const p=window.__wsiViewer.viewport.getCenter(true);return {x:p.x,y:p.y};});
      // No current draws are being reset yet, so this service reset cannot race
      // with new OSD requests. Both frontend caches are reset with the pan below.
      await api('/_benchmark/reset',{method:'POST'});
      const cdp=await context.newCDPSession(page);
      await cdp.send('Network.clearBrowserCache');
      requests=[];started=performance.now();last=started;
      await page.evaluate(()=>{
        const v=window.__wsiViewer;
        window.__paintTrace=[];window.__loadedTrace=[];window.__traceStart=performance.now();
        v.world.getItemAt(0).reset();v.navigator.world.getItemAt(0).reset();
        const center=v.viewport.getCenter(true);center.x+=.032;center.y+=.009;v.viewport.panTo(center,true);v.viewport.applyConstraints(true);v.forceRedraw();
      });
      await settle();
      await collect('cold-pan');
      // The just-completed destination remains cached; a return and repeat must
      // reuse it and must not recreate the viewer or fetch another DZI.
      await page.evaluate(origin=>{const v=window.__wsiViewer;const c=v.viewport.getCenter(true);c.x=origin.x;c.y=origin.y;v.viewport.panTo(c,true);v.viewport.applyConstraints(true);v.forceRedraw();},origin);
      await settle();
      requests=[];started=performance.now();last=started;
      await page.evaluate(()=>{
        const v=window.__wsiViewer;
        window.__paintTrace=[];window.__loadedTrace=[];window.__traceStart=performance.now();
        const c=v.viewport.getCenter(true);c.x+=.032;c.y+=.009;v.viewport.panTo(c,true);v.viewport.applyConstraints(true);v.forceRedraw();
      });
      await settle();
      await collect('cached-return');
      if(round===rounds-1)await page.screenshot({path:output.replace(/\.json$/,'.png')});
      await context.close();
    }
  } finally {
    await browser.close();
    await fs.writeFile(output,JSON.stringify(report,null,2));
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
