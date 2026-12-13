import { expect, test, type Locator, type Page } from '@playwright/test';

const proxy = '/servers/lab/proxy';
const remoteRoot = '/projects/实验 01';
const wsi = 'specimen'.repeat(10) + '.svs';
const h5 = '坐标/mpp_0p500.h5';
const folder = 'batch-'.repeat(12) + '01';

async function expectNoPathInput(dialog: Locator) {
  // Include collapsed controls too.
  await expect(dialog.locator('input:not([type=checkbox]):not([type=radio]), textarea')).toHaveCount(0);
  await expect(dialog).not.toContainText(/输入.*路径|跳转/);
}

type Options = {
  existing?: boolean;
  manifest?: boolean;
  native?: boolean;
  legacy?: boolean;
  firstPick?: 'cancel' | 'error';
};

// The two services deliberately use the same workspace ID and both advertise
// a native picker. Only the local service may invoke one on this computer.
async function visit(page: Page, { existing = false, manifest = true, native = true, legacy, firstPick }: Options = {}) {
  const opened = new Map(existing ? [['local', '/desktop']] : []);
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
    const root = remote ? remoteRoot : '/desktop';
    const directory = opened.get(id) ?? root;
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
      native_coordinate_split: true, directory_browser: true, directory_workspaces: true,
      ...(!legacy && { direct_open: true, native_picker: native }) } });
    if (path.endsWith('/workspaces')) return json({ items: opened.has(id) ? [workspace] : [] });
    if (path.endsWith('/filesystem/inputs') || path.endsWith('/filesystem/directories')) {
      const current = url.searchParams.get('path');
      if (current === root + '/过大') return route.fulfill({ status: 413,
        json: { error: { code: 'directory_limit', message: '目录内容过多', retryable: false } } });
      const directories = current === root ? ['坐标', '空目录', '过大', folder].map(name => ({ name, path: root + '/' + name })) : [];
      const files = [];
      if (path.endsWith('/inputs')) {
        if (current === root) files.push({ kind: 'slide', name: wsi, path: root + '/' + wsi });
        if (current === root + '/坐标') files.push({ kind: 'h5', name: 'mpp_0p500.h5', path: root + '/' + h5 });
      }
      return json({ path: current, parent: current && current !== root ? root : null,
        roots: [{ name: id, path: root }], directories, files });
    }
    if (path.endsWith('/workspaces/open') || path.endsWith('/workspaces/from-directory') || path === '/filesystem/pick') {
      if (path === '/filesystem/pick' && firstPick) {
        const cancelled = firstPick === 'cancel';
        firstPick = undefined;
        return cancelled ? json(null) : route.fulfill({ status: 503,
          json: { error: { code: 'picker_unavailable', message: '系统窗口不可用', retryable: true } } });
      }
      const body = request.postDataJSON();
      const selected = body.directory ?? root;
      opened.set(id, selected);
      return json({ workspace: { ...workspace, name: selected, directory: selected },
        wsi: body.directory || body.kind === 'directory' ? null : wsi, h5: body.h5?.length ? [h5] : [] });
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
  await page.setViewportSize({ width: 320, height: 700 });
  const { posts, reads } = await visit(page, { firstPick: 'cancel' });
  await expect(page.getByRole('button', { name: '跨目录选择与 H5 高级选项' })).toBeInViewport({ ratio: 1 });
  expect(await page.locator('.coordinate-welcome').evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  const picker = page.getByRole('button', { name: '打开文件', exact: true });
  await picker.click();
  await expect.poll(() => posts).toEqual([{ path: '/filesystem/pick', body: { kind: 'files' } }]);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(picker).toBeEnabled();
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(page.getByTestId('workspace-sidebar')).toHaveCount(0);
  expect(reads.some(path => path.startsWith('/filesystem/'))).toBe(false);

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
  const options = page.getByRole('button', { name: '跨目录选择与 H5 高级选项' });
  for (const width of [1081, 921, 761, 521, 320]) {
    await page.setViewportSize({ width, height: 700 });
    await expect(options).toBeInViewport({ ratio: 1 });
    expect(await page.getByRole('banner').evaluate(el => el.scrollWidth - el.clientWidth), 'toolbar at ' + width).toBe(0);
  }
  await options.click();
  await expect(dialog.getByText('H5 高级选项')).toBeVisible();
  await expectNoPathInput(dialog);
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
  await expect(radio).toBeVisible();
  await expect(dialog).toContainText(remoteRoot);
  await expect(dialog.getByRole('button', { name: /从本机选择/ })).toHaveCount(0);
  await expectNoPathInput(dialog);
  await expect(radio).not.toBeChecked();
  await expect(dialog.getByRole('button', { name: '打开 WSI' })).toBeDisabled();
  await radio.check();
  await dialog.getByRole('button', { name: '文件夹 / 坐标' }).click();
  await dialog.getByRole('checkbox', { name: /\.h5/ }).check();
  await dialog.getByRole('button', { name: '上级目录' }).click();
  await expect(radio).toBeChecked();
  expect(posts).toEqual([]);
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

test('a failed native folder picker falls back to opening the current directory without a manifest', async ({ page }) => {
  const { posts } = await visit(page, { manifest: false, firstPick: 'error' });
  await page.getByRole('button', { name: '打开工作区' }).click();
  const dialog = page.getByRole('dialog', { name: '打开工作区' });
  await expect(dialog.getByRole('alert')).toContainText('系统窗口');
  await expectNoPathInput(dialog);
  await dialog.getByRole('button', { name: '打开此目录' }).click();
  await expect(page.getByTestId('workspace-sidebar')).toContainText('/desktop');
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('workspace-sidebar').getByRole('button', { name: wsi })).toBeVisible();
  await expect(page.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'true');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual([
    { path: '/filesystem/pick', body: { kind: 'directory' } },
    { path: '/workspaces/open', body: { directory: '/desktop' } },
  ]);
});

test('the toolbar opens the native folder picker directly and imports its manifest once', async ({ page }) => {
  const { posts, reads } = await visit(page, { existing: true });
  await page.getByRole('button', { name: '打开工作区' }).click();
  await expect.poll(() => posts[0]).toEqual({ path: '/filesystem/pick', body: { kind: 'directory' } });
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('指定坐标');
  await expect(page.getByRole('button', { name: '点选' })).toBeEnabled();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual([
    { path: '/filesystem/pick', body: { kind: 'directory' } },
    { path: '/workspaces/w/coordinate-collections/discover', body: { anomaly_policy: 'skip' } },
  ]);
  expect(reads).not.toContain('/filesystem/directories');
});

test('a server workspace lists folders only and opens the selected child at mobile width', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  const { posts, reads } = await visit(page, { manifest: false });
  await page.getByTestId('service-button').click();
  await page.getByRole('button', { name: /实验室/ }).click();
  await expect(page.getByTestId('service-button')).toContainText(/服务器.*实验室/);
  await page.getByRole('button', { name: '打开工作区' }).click();
  const dialog = page.getByRole('dialog', { name: '打开工作区' });
  await dialog.getByRole('button', { name: '文件夹 / 空目录' }).click();
  await expect(dialog).toContainText('没有子目录');
  await dialog.getByRole('button', { name: '上级目录' }).click();
  const confirm = dialog.getByRole('button', { name: '打开目录 ' + folder });
  await expect(confirm).toBeEnabled();
  await expectNoPathInput(dialog);
  await expect(dialog.getByRole('button', { name: /从本机选择/ })).toHaveCount(0);
  await expect(dialog.locator('input')).toHaveCount(0);
  expect(await dialog.locator('.coordinate-file-list').evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  expect(posts).toEqual([]);
  await confirm.click();
  const directory = remoteRoot + '/' + folder;
  await expect(page.getByTestId('workspace-sidebar')).toContainText(directory);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual([{ path: proxy + '/workspaces/open', body: { directory } }]);
  expect(reads).toContain(proxy + '/filesystem/directories');
  expect(reads.some(path => path.endsWith('/filesystem/inputs'))).toBe(false);
});

test('a managed service recovers from empty and oversized directories by clicking back', async ({ page }) => {
  const { posts } = await visit(page, { native: false });
  await page.getByRole('button', { name: '打开文件' }).click();
  const dialog = page.getByRole('dialog', { name: '打开文件' });
  await dialog.getByRole('button', { name: '文件夹 / 空目录' }).click();
  await expect(dialog).toContainText('此目录没有 WSI 或 H5');
  await dialog.getByRole('button', { name: '上级目录' }).click();
  await dialog.getByRole('button', { name: '文件夹 / 过大' }).click();
  await expect(dialog.getByRole('alert')).toBeVisible();
  await expectNoPathInput(dialog);
  await dialog.getByRole('button', { name: '数据目录' }).click();
  await dialog.getByTestId('directory-root').click();
  await dialog.getByRole('radio', { name: /\.svs/ }).check();
  await expect(dialog.getByRole('alert')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: /从本机选择/ })).toHaveCount(0);
  expect(posts).toEqual([]);
  await dialog.getByRole('button', { name: '打开 WSI' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(wsi);
  expect(posts).toEqual([
    { path: '/workspaces/open', body: { wsi: '/desktop/' + wsi, h5: [] } },
    { path: '/workspaces/w/sources/s/resources', body: { kind: 'slide', relative_locator: wsi } },
  ]);
});

test('a service without accessible roots lets the user switch sources without submitting anything', async ({ page }) => {
  const { posts } = await visit(page, { native: false });
  await page.route('**/api/v1/filesystem/inputs', route => route.fulfill({
    json: { path: null, parent: null, roots: [], directories: [], files: [] },
  }));
  await page.getByRole('button', { name: '打开文件' }).click();
  const dialog = page.getByRole('dialog', { name: '打开文件' });
  await expect(dialog).toContainText('没有可用目录');
  await expectNoPathInput(dialog);
  await dialog.getByRole('button', { name: '切换来源' }).click();
  await page.getByRole('button', { name: /实验室/ }).click();
  await expect(page.getByTestId('service-button')).toContainText(/服务器.*实验室/);
  expect(posts).toEqual([]);
});

test('a legacy service confirms the directory before offering files', async ({ page }) => {
  const { posts, reads } = await visit(page, { legacy: true, manifest: false });
  await page.getByRole('button', { name: '打开文件' }).click();
  const dialog = page.getByRole('dialog', { name: '打开文件' });
  const confirm = dialog.getByRole('button', { name: '在此目录选文件', exact: true });
  await expect(confirm).toBeEnabled();
  await expectNoPathInput(dialog);
  await expect(dialog.getByRole('radio')).toHaveCount(0);
  expect(posts).toEqual([]);
  await confirm.click();
  await dialog.getByRole('radio', { name: /\.svs/ }).check();
  await expectNoPathInput(dialog);
  await dialog.getByRole('button', { name: '打开 WSI' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(wsi);
  expect(posts).toEqual([
    { path: '/workspaces/from-directory', body: { name: 'desktop', directory: '/desktop' } },
    { path: '/workspaces/w/sources/s/resources', body: { kind: 'slide', relative_locator: wsi } },
  ]);
  expect(reads).toContain('/workspaces/w/coordinate-files');
  expect(reads).not.toContain('/filesystem/inputs');
});
