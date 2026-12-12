// Real user interactions against the isolated benchmark service (port 8002).
// A new browser context + reset precedes EACH load/zoom/pan scenario.
const { chromium } = require('../frontend/node_modules/playwright');
const fs = require('node:fs/promises');

async function main() {
  const args = process.argv.slice(2);
  const get = (key, fallback) => args.includes(key) ? args[args.indexOf(key) + 1] : fallback;
  const base = get('--base', 'http://127.0.0.1:8002');
  const output = get('--output', 'reports/slide-optimization/browser.json');
  const rounds = Number(get('--rounds', '3'));
  async function api(route, options = {}) {
    const r = await fetch(base + route, options);
    if (!r.ok) throw Error(`${r.status}: ${await r.text()}`);
    return r.json();
  }
  const wid = 'slide-benchmark';
  const sources = (await api(`/api/v1/workspaces/${wid}/sources`)).items;
  const slide = (await api(`/api/v1/workspaces/${wid}/sources/${sources[0].source_id}/resources`)).items[0];
  const ref = Object.fromEntries(['source_id','slide_id','content_version'].map(k => [k,slide[k]]));
  const browser = await chromium.launch({headless:true});
  const report = {browser:browser.version(),headless:true,viewport:[1440,1000],slide:{ref,dimensions:slide.metadata.dimensions_l0},
    cache_policy:'Each scenario: fresh browser context, empty HTTP/OSD cache, backend encoded cache clear and native reader recreated. OS file cache not flushed. Pan and zoom begin during cold viewport loading; totals include that viewport load.',rounds:[]};
  try {
    for(let round=0;round<rounds;round++) {
      for(const scenario of ['load','zoom','pan','rapid-zoom-pan']) {
        await api('/_benchmark/reset',{method:'POST'});
        // A fixed starting viewport makes target work identical between builds.
        await api(`/api/v1/workspaces/${wid}/view-state`,{method:'PUT',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({viewer_mode:'slide',slide_view:{slide_ref:ref,...(scenario==='load'?{}:{viewport:{x:.35,y:.22,width:.12,height:.075}})}})});
        const context=await browser.newContext({viewport:{width:1440,height:1000}});
        const page=await context.newPage();
        await page.addInitScript(id=>localStorage.setItem('patchvis.workspace',id),wid);
        const requests=[], errors=[], pending=new Set(); const starts=new Map();
        let last=performance.now(), firstPaint=null;
        page.on('pageerror',e=>errors.push(e.message));
        page.on('request',r=>{if(/zoom(?:_files\/|\.dzi)/.test(r.url())){pending.add(r); starts.set(r,performance.now());}});
        page.on('requestfinished',r=>{if(starts.has(r)){pending.delete(r);last=performance.now();}});
        page.on('requestfailed',r=>{if(starts.has(r)){pending.delete(r);last=performance.now();requests.push({url:r.url(),failed:r.failure()?.errorText});}});
        page.on('response',r=>{if(starts.has(r.request()))requests.push({url:r.url(),status:r.status(),ms:performance.now()-starts.get(r.request())});});
        const started=performance.now();
        await page.goto(base);
        const viewer=page.getByTestId('slide-viewer');
        await viewer.waitFor();
        if(scenario.includes('zoom')) {
          const zoom=page.getByRole('button',{name:'放大 slide',exact:true});
          await zoom.click();
          if(scenario==='rapid-zoom-pan') {await zoom.click();await zoom.click();}
        }
        if(scenario.includes('pan')) {
          const b=await viewer.boundingBox();
          await page.mouse.move(b.x+b.width*.55,b.y+b.height*.5);
          await page.mouse.down();await page.mouse.move(b.x+b.width*.30,b.y+b.height*.4,{steps:8});await page.mouse.up();
        }
        const actionMs=performance.now()-started;
        const deadline=performance.now()+90000;
        while(performance.now()<deadline) {
          if(firstPaint===null&&await viewer.getAttribute('data-ready')==='true')firstPaint=performance.now()-started;
          const ready=firstPaint!==null && !(await page.getByLabel('切片图像加载状态').count()) && !(await page.getByRole('alert').count());
          if(ready&&pending.size===0&&performance.now()-last>750)break;
          await page.waitForTimeout(40);
        }
        if(performance.now()>=deadline)throw Error(`Timed out ${scenario}; ${pending.size} requests, UI: ${await page.locator('body').innerText()}`);
        const tiles=requests.filter(r=>r.url.includes('zoom_files'));
        const times=tiles.filter(r=>r.ms!==undefined).map(r=>r.ms).sort((a,b)=>a-b);
        const failures=requests.filter(r=>r.failed||r.status>=400);
        const item={round,scenario,wall_ms:performance.now()-started,action_ms:actionMs,first_draw_ms:firstPaint,
          tile_count:tiles.length,p50_ms:times[Math.floor(times.length*.5)],p95_ms:times[Math.min(times.length-1,Math.floor(times.length*.95))],errors,failures,
          environment:await page.evaluate(()=>({dpr:devicePixelRatio,visibility:document.visibilityState})),requests};
        report.rounds.push(item);
        console.log(JSON.stringify({...item,requests:undefined}));
        if(errors.length||failures.length)throw Error(`Browser errors in ${scenario}`);
        if(round===rounds-1&&scenario==='pan')await page.screenshot({path:output.replace(/\.json$/,'.png')});
        await context.close();
      }
    }
  } finally {
    await browser.close();
    await fs.writeFile(output,JSON.stringify(report,null,2));
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
