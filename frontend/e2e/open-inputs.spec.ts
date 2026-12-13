import { expect, test, type Page } from '@playwright/test';

const proxy = '/servers/lab/proxy';
const remoteRoot = '/projects/实验 01';
const wsi = 'specimen'.repeat(10) + '.svs';
const h5 = 'mpp_0p500.h5';

// The two services deliberately use the same workspace ID and both advertise
// a native picker. Only the local service may invoke one on this computer.
async function visit(page: Page, { existing = false, manifest = true, cancelFirstPick = false } = {}) {
  const opened = new Set(existing ? ['local'] : []);
  const imported = new Set<string>();
  const posts: { path: string; body: unknown }[] = [];
  const reads: string[] = [];
  const ref = { source_id: 's', slide_id: 'slide', content_version: 'v1' };
  const slide = { ...ref, kind: 'slide', display_name: wsi, relative_locator: wsi, metadata: {
    dimensions_l0: [256, 256], mpp_x: .25, mpp_y: .25,
    native_levels: [{ level: 0, scale_x: 1, scale_y: 1, dimensions_px: [256, 256] }],
  } };
  const collection = { collection_id: 'draft', name: '指定坐标', slide_ref: ref, slide_name: wsi, source_h5: h5,
    width: 256, height: 256, count: 1, source_count: 1, warning_count: 0,
    attrs: { window_size_level0: 8, reference_mpp: .5 }, warnings: [], extension_reasons: [] };
  await page.route('**/api/v1/**', route => {
    const request = route.request(), url = new URL(request.url());
    const path = url.pathname.slice('/api/v1'.length);
    const remote = path.startsWith(proxy + '/');
    const id = remote ? 'lab' : 'local';
    const directory = remote ? remoteRoot : '/desktop';
    const workspace = { workspace_id: 'w', state: 'ready', name: directory, directory, directory_source_id: 's' };
    const json = (data: unknown) => route.fulfill({ json: data });
    const post = request.method() === 'POST';
    if (post) posts.push({ path, body: request.postDataJSON() });
    else reads.push(path);
    if (path === '/servers') return json({ items: [
      { server_id: 'local', name: '本地', kind: 'local' },
      { server_id: 'lab', service_id: 'lab', name: '实验室', kind: 'remote', endpoint: 'https://lab.example' },
    ] });
    if (path.endsWith('/service')) return json({ service_id: id, capabilities: { coordinate_collections: true,
      native_coordinate_split: true, directory_browser: true, directory_workspaces: true, direct_open: true, native_picker: true } });
    if (path.endsWith('/workspaces')) return json({ items: opened.has(id) ? [workspace] : [] });
    if (path.endsWith('/filesystem/inputs') || path.endsWith('/filesystem/directories')) {
      const current = url.searchParams.get('path');
      return json({ path: current, parent: null, roots: [{ name: id, path: directory }], directories: [],
        files: current === directory && path.endsWith('/inputs') ? [
          { kind: 'slide', name: wsi, path: directory + '/' + wsi }, { kind: 'h5', name: h5, path: directory + '/' + h5 },
        ] : [] });
    }
    if (path.endsWith('/workspaces/open') || path === '/filesystem/pick') {
      if (path === '/filesystem/pick' && cancelFirstPick) {
        cancelFirstPick = false;
        return json(null);
      }
      const body = request.postDataJSON();
      opened.add(id);
      return json({ workspace, wsi: body.directory || body.kind === 'directory' ? null : wsi, h5: body.h5?.length ? [h5] : [] });
    }
    if (path.endsWith('/discovery')) return json({ state: 'completed', registered: 1 });
    if (path.endsWith('/resources')) return json(post ? slide : { items: [slide] });
    if (path.endsWith('/metadata')) return json(slide);
    if (path.endsWith('/coordinate-files')) return json({ path: '', parent: null, directories: [],
      files: manifest ? [{ kind: 'manifest', name: 'patchvis.json', path: 'patchvis.json' }] : [{ kind: 'slide', name: wsi, path: wsi }] });
    if (path.endsWith('/coordinate-collections/open') || path.endsWith('/coordinate-collections/discover')) {
      imported.add(id);
      return json({ operation_id: 'job', state: 'completed', result: { collections: [collection], errors: [] } });
    }
    if (path.endsWith('/coordinate-collections')) return json({ items: imported.has(id) ? [collection] : [] });
    if (path.endsWith('/close-session')) return json({ closed: true });
    if (path.endsWith('/draft')) return json(collection);
    if (path.endsWith('/rows')) return json({ total: 1, items: [
      { patch_id: '42', source_row: 0, x: 8, y: 8, tissue_fraction: .8, parent_rows: {}, warning: null },
    ] });
    if (path.endsWith('/zoom.dzi')) return route.fulfill({ contentType: 'application/xml',
      body: '<Image xmlns="http://schemas.microsoft.com/deepzoom/2008" TileSize="256" Overlap="0" Format="png"><Size Width="256" Height="256"/></Image>' });
    if (path.endsWith('/thumbnail') || path.endsWith('.png')) return route.fulfill({
      contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAQAAAAEAAQAAAAB0CZXLAAAAH0lEQVR4nO3BAQ0AAADCoPdPbQ43oAAAAAAAAAAAvg0hAAAB8Wch7gAAAABJRU5ErkJggg==', 'base64'),
    });
    return route.fulfill({ status: 404 });
  });
  await page.goto('/');
  await expect(page.getByTestId('service-button')).toContainText(/本机.*切换来源/);
  if (existing) await expect(page.getByTestId('workspace-sidebar')).toBeVisible();
  await expect(page.getByRole('button', { name: '打开文件', exact: true })).toBeEnabled();
  await expect(page.getByRole('button', { name: '打开工作区', exact: true })).toBeEnabled();
  return { posts, reads };
}

test('native cancellation keeps the empty page and retry opens only the chosen WSI', async ({ page }) => {
  const { posts, reads } = await visit(page, { cancelFirstPick: true });
  await page.getByRole('button', { name: '打开文件' }).click();
  const picker = page.getByRole('button', { name: '从本机选择文件' });
  await Promise.all([page.waitForResponse('**/filesystem/pick'), picker.click()]);
  await expect(picker).toBeEnabled();
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(page.getByTestId('workspace-sidebar')).toHaveCount(0);
  expect(posts).toEqual([{ path: '/filesystem/pick', body: { kind: 'files' } }]);

  await picker.click();
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(wsi);
  await expect(page.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'true');
  expect(posts).toEqual([
    { path: '/filesystem/pick', body: { kind: 'files' } },
    { path: '/filesystem/pick', body: { kind: 'files' } },
    { path: '/workspaces/w/sources/s/resources', body: { kind: 'slide', relative_locator: wsi } },
  ]);
  expect(reads).not.toContain('/workspaces/w/coordinate-files');
});

test('another service opens WSI and H5 through its proxy without inheriting the local picker or workspace', async ({ page }) => {
  const { posts, reads } = await visit(page, { existing: true });
  const source = page.getByTestId('service-button');
  const dialog = page.getByRole('dialog', { name: '打开文件' });
  const radio = dialog.getByRole('radio', { name: /\.svs/ });
  await page.getByRole('button', { name: '打开文件' }).click();
  await dialog.getByTestId('directory-root').click();
  await radio.check();
  await dialog.getByRole('button', { name: '切换来源' }).click();
  const server = page.getByRole('button', { name: /实验室/ });
  await expect(server).toBeVisible();
  await expect(page.getByRole('dialog').locator('input[type=password]:visible')).toHaveCount(0);
  await server.click();
  await expect(source).toContainText(/服务器.*实验室/);
  await expect(page.getByTestId('workspace-sidebar')).toHaveCount(0);
  const remoteStart = reads.length;
  await page.getByRole('button', { name: '打开文件' }).click();
  await expect(dialog.getByTestId('directory-root')).toContainText(remoteRoot);
  await expect(dialog.getByRole('button', { name: /从本机选择/ })).toHaveCount(0);
  await dialog.getByTestId('directory-root').click();
  await expect(radio).toBeVisible();
  await expect(radio).not.toBeChecked();
  await expect(dialog.getByRole('button', { name: '打开 WSI' })).toBeDisabled();
  await radio.check();
  await dialog.getByRole('checkbox', { name: /\.h5/ }).check();
  for (const width of [320, 375, 1024]) {
    await page.setViewportSize({ width, height: 700 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth), 'page at ' + width).toBe(width);
    expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth), 'dialog at ' + width).toBe(0);
    expect(await dialog.locator('.coordinate-file-list').evaluate(el => el.scrollWidth - el.clientWidth), 'files at ' + width).toBe(0);
  }
  await dialog.getByRole('button', { name: /打开坐标集/ }).click();
  await expect(page.getByTestId('mode-patch')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: '点选' })).toBeEnabled();
  await expect(page.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'true');
  await expect(page.getByTestId('workspace-sidebar')).toContainText(remoteRoot);
  expect(posts).toEqual([
    { path: proxy + '/workspaces/open', body: { wsi: remoteRoot + '/' + wsi, h5: [remoteRoot + '/' + h5] } },
    { path: proxy + '/workspaces/w/coordinate-collections/open', body: { wsi, h5: [h5], anomaly_policy: 'skip' } },
  ]);
  const remoteReads = reads.slice(remoteStart);
  expect(remoteReads).toContain(proxy + '/filesystem/inputs');
  expect(remoteReads).toContain(proxy + '/workspaces/w/coordinate-collections/draft/rows');
  expect(remoteReads.filter(path => !path.startsWith(proxy + '/'))).toEqual([]);
  expect(reads.some(path => path.endsWith('/coordinate-files'))).toBe(false);

  await source.click();
  await page.getByRole('dialog').getByRole('button', { name: /本机|本地/ }).click();
  await expect(source).toContainText('本机');
  const sidebar = page.getByTestId('workspace-sidebar');
  await expect(sidebar).toContainText('/desktop');
  await expect(sidebar).not.toContainText('指定坐标');
});

test('opening a directory without a manifest leaves the slide list available without a second dialog', async ({ page }) => {
  const { posts } = await visit(page, { manifest: false });
  await page.getByRole('button', { name: '打开工作区' }).click();
  await page.getByTestId('directory-root').click();
  await page.getByTestId('use-directory').click();
  await expect(page.getByTestId('workspace-sidebar')).toContainText('/desktop');
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('workspace-sidebar').getByRole('button', { name: wsi })).toBeVisible();
  await expect(page.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'true');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual([{ path: '/workspaces/open', body: { directory: '/desktop' } }]);
});

test('a directory with a manifest automatically opens its batch once', async ({ page }) => {
  const { posts } = await visit(page);
  await page.getByRole('button', { name: '打开工作区' }).click();
  await page.getByRole('button', { name: '从本机选择文件夹' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('指定坐标');
  await expect(page.getByRole('button', { name: '点选' })).toBeEnabled();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual([
    { path: '/filesystem/pick', body: { kind: 'directory' } },
    { path: '/workspaces/w/coordinate-collections/discover', body: { anomaly_policy: 'skip' } },
  ]);
});
