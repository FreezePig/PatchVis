// Real Chromium navigation benchmark; uses an isolated workspace referencing existing source bytes.
const { chromium } = require('../frontend/node_modules/playwright');
const fs = require('node:fs/promises');
const path = require('node:path');

async function main() {
  const args = process.argv.slice(2);
  const get = (name, fallback) => args.includes(name) ? args[args.indexOf(name) + 1] : fallback;
  const output = get('--output', 'reports/slide-browser.json');
  const base = get('--base', 'http://127.0.0.1:8000');
  const api = async (route, options = {}) => {
    const response = await fetch('http://127.0.0.1:8000/api/v1' + route, { ...options, headers: { 'Content-Type': 'application/json', ...options.headers } });
    if (!response.ok) throw new Error(`${response.status}: ${await response.text()}`);
    return response.json();
  };
  let identity;
  try {
    if (args.includes('--fresh')) throw new Error('Use a new workspace and derivative-cache namespace');
    identity = JSON.parse(await fs.readFile('reports/slide-benchmark-identity.json', 'utf8'));
  }
  catch {
    const { spawnSync } = require('node:child_process');
    const snippet = `import sqlite3,json; from pathlib import Path; db=sqlite3.connect('file:.patchvis/workspace.sqlite3?mode=ro',uri=True); rows=db.execute("SELECT r.record,s.config FROM resources r JOIN sources s USING(workspace_id,source_id) WHERE r.kind='slide' AND json_extract(s.description,'$.kind')='filesystem'").fetchall(); r=max(rows,key=lambda row: __import__('math').prod(json.loads(row[0])['metadata']['dimensions_l0'])); record=json.loads(r[0]); print(json.dumps({'path':str(Path(json.loads(r[1])['root_path'])/record['relative_locator']),'metadata':record['metadata']}));db.close()`;
    const processResult = spawnSync(path.resolve('.venv/Scripts/python.exe'), ['-I', '-c', snippet], { encoding: 'utf8' });
    if (processResult.status !== 0) throw new Error(processResult.stderr);
    const input = JSON.parse(processResult.stdout);
    const workspace = await api('/workspaces', { method: 'POST', body: JSON.stringify({ name: 'Slide 加载基准（独立状态）' }) });
    const wid = workspace.workspace_id;
    const source = await api(`/workspaces/${wid}/sources`, { method: 'POST', body: JSON.stringify({ kind: 'filesystem', name: '真实切片性能验证', root_path: path.dirname(input.path) }) });
    const resource = await api(`/workspaces/${wid}/sources/${source.source_id}/resources`, { method: 'POST', body: JSON.stringify({ kind: 'slide', relative_locator: path.basename(input.path) }) });
    identity = { workspace: wid, slide_ref: Object.fromEntries(['source_id', 'slide_id', 'content_version'].map(k => [k, resource[k]])), metadata: resource.metadata };
    await fs.writeFile('reports/slide-benchmark-identity.json', JSON.stringify(identity, null, 2));
  }
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  const errors = [], requests = [];
  let started = 0, lastTile = 0, inFlight = 0;
  const times = new Map();
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (/zoom(?:_files\/|\.dzi)/.test(request.url())) { times.set(request, performance.now()); inFlight++; }
  });
  page.on('requestfinished', request => { if (times.has(request)) { inFlight--; lastTile = performance.now(); } });
  page.on('requestfailed', request => { if (times.has(request)) { inFlight--; lastTile = performance.now(); requests.push({ failed: request.failure()?.errorText, url: request.url().split('/').slice(-3).join('/') }); } });
  page.on('response', response => {
    const request = response.request();
    if (times.has(request)) requests.push({ url: response.url().split('/').slice(-3).join('/'), status: response.status(), ms: performance.now() - times.get(request), at_ms: performance.now() - started, headers: response.headers() });
  });
  const phase = async (name, action) => {
    requests.length = 0;
    started = performance.now(); lastTile = started;
    await action();
    const deadline = performance.now() + 120000;
    while (performance.now() < deadline) {
      await page.waitForTimeout(50);
      if (requests.some(r => /\.jpeg/.test(r.url || '')) && inFlight === 0 && performance.now() - lastTile > 400) break;
    }
    if (performance.now() >= deadline) throw new Error(`Timed out: ${name}, pending ${inFlight}`);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const tiles = requests.filter(r => /\.jpeg/.test(r.url || ''));
    const times = tiles.filter(r => r.ms != null).map(r => r.ms).sort((a,b) => a-b);
    const measure = { name, wall_ms: +(performance.now() - started).toFixed(3), first_tile_response_ms: +Math.min(...tiles.filter(r => r.at_ms != null).map(r => r.at_ms)).toFixed(3), last_tile_response_ms: +Math.max(...tiles.filter(r => r.at_ms != null).map(r => r.at_ms)).toFixed(3), tiles: tiles.length, response_p50_ms: +times[Math.floor(times.length/2)].toFixed(3), response_p95_ms: +times[Math.min(times.length-1,Math.floor(times.length*.95))].toFixed(3), errors: tiles.filter(r => r.failed || r.status >= 400), cache_control: tiles.find(r => r.headers)?.headers['cache-control'], requests: tiles.map(({headers,...rest}) => rest) };
    return measure;
  };
  await api(`/workspaces/${identity.workspace}/view-state`, { method: 'PUT', body: JSON.stringify({ viewer_mode: 'slide', slide_view: { slide_ref: identity.slide_ref } }) });
  await page.addInitScript(wid => localStorage.setItem('patchvis.workspace', wid), identity.workspace);
  const phases = [];
  phases.push(await phase('initial-open', () => page.goto(base)));
  await page.getByTestId('slide-viewer').waitFor();
  phases.push(await phase('zoom-in-1', () => page.getByRole('button', { name: '放大 slide', exact: true }).click()));
  phases.push(await phase('zoom-in-2', () => page.getByRole('button', { name: '放大 slide', exact: true }).click()));
  phases.push(await phase('reload-cached', () => page.reload()));
  await page.screenshot({ path: output.replace(/\.json$/, '.png'), fullPage: false });
  await browser.close();
  const report = { base, browser: 'Chromium headless', viewport: [1440,1000], slide: { dimensions_l0: identity.metadata.dimensions_l0, native_levels: identity.metadata.native_levels }, note: 'Same source and isolated workspace; last response plus 400ms idle and two rendering frames is a settling proxy, not foreground user-perceived timing. OS caches not flushed.', phases, errors };
  await fs.writeFile(output, JSON.stringify(report,null,2));
  console.log(JSON.stringify({ ...report, phases: phases.map(({requests,...rest}) => rest) },null,2));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
