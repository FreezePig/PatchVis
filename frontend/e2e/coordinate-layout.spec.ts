import { expect, test, type Page } from '@playwright/test';

// Run against the real application and OpenSeadragon with a synthetic slide.
// No workspace, network service, or patient files are needed.
async function openWorkbench(page: Page, side = 256) {
  const name = 'sample-'.repeat(12) + '01.tif';
  const ref = { source_id: 'source', slide_id: 'slide', content_version: 'v1' };
  const slide = { ...ref, kind: 'slide', display_name: name, relative_locator: name, metadata: {
    dimensions_l0: [side, side], mpp_x: .25, mpp_y: .25, objective_power: 40,
    native_levels: [{ level: 0, scale_x: 1, scale_y: 1, dimensions_px: [side, side] }],
  } };
  const rows = Array.from({ length: 1001 }, (_, i) => ({
    patch_id: i === 0 ? '9007199254740997' : String(i), source_row: i, x: (i % 32) * 8, y: Math.floor(i / 32) * 8,
    tissue_fraction: .75, parent_rows: {}, warning: null,
  }));
  const collection = { collection_id: 'draft', name: '测试集合', slide_ref: ref, slide_name: name,
    width: side, height: side, count: rows.length, source_count: rows.length, warning_count: 0,
    attrs: { window_size_level0: 8, reference_mpp: .5 }, warnings: [], extension_reasons: [] };
  const operation = { operation_id: 'job', processed: 1, total: 4, state: 'running' };
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    const json = (data: unknown) => route.fulfill({ json: data });
    if (path.endsWith('/servers')) return json({ items: [{ server_id: 'local', name, kind: 'local' }] });
    if (path.endsWith('/service')) return json({ capabilities: { coordinate_collections: true, native_coordinate_split: true } });
    if (path.endsWith('/workspaces')) return json({ items: [{ workspace_id: 'w', state: 'ready', name, directory: '/data', directory_source_id: 'source' }] });
    if (path.endsWith('/discovery')) return json({ state: 'completed', registered: 1 });
    if (path.endsWith('/resources')) return json({ items: [slide] });
    if (path.endsWith('/metadata')) return json(slide);
    if (path.endsWith('/coordinate-collections')) return json({ items: [collection] });
    if (path.endsWith('/draft')) return json(collection);
    if (path.endsWith('/rows')) return json({ items: rows, total: rows.length });
    if (path.endsWith('/cancel')) operation.state = 'cancelled';
    if (path.endsWith('/discover') || path.includes('/coordinate-operations/')) return json(operation);
    if (path.endsWith('/zoom.dzi')) return route.fulfill({ contentType: 'application/xml',
      body: `<Image xmlns="http://schemas.microsoft.com/deepzoom/2008" TileSize="256" Overlap="0" Format="png"><Size Width="${side}" Height="${side}"/></Image>` });
    if (path.endsWith('/thumbnail') || path.endsWith('.png')) return route.fulfill({
      // Solid 256 x 256 PNG, matching the DZI tile size.
      contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAQAAAAEAAQAAAAB0CZXLAAAAH0lEQVR4nO3BAQ0AAADCoPdPbQ43oAAAAAAAAAAAvg0hAAAB8Wch7gAAAABJRU5ErkJggg==', 'base64'),
    });
    return route.fulfill({ status: 404 });
  });
  await page.goto('/');
  await expect(page.getByRole('button', { name: '点选' })).toBeEnabled();
  await expect(page.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'true');
}

async function checkZoomLevels(page: Page, power: string, level: number, center: number) {
  await page.setViewportSize({ width: 1680, height: 1050 });
  await openWorkbench(page, 16384);
  await page.getByTestId('mode-slide').click();
  await expect(page.locator('.coordinate-overview')).toBeVisible();
  const requests: string[] = [];
  page.on('request', request => {
    const tile = request.url().split('zoom_files/')[1];
    if (tile) requests.push(tile);
  });
  const zoom = async (power: string, level: number, center: number) => {
    const input = page.getByLabel('指定倍率');
    await input.fill(power);
    await input.press('Enter');
    await expect(page.getByTestId('slide-magnification').locator('strong')).toHaveText(power);
    for (const x of [center - 1, center]) for (const y of [center - 1, center]) {
      await expect.poll(() => requests).toContain(`${level}/${x}_${y}.png`);
    }
  };
  await zoom('40', 14, 32);
  await zoom(power, level, center);
  // At 20× the center was already cached at 40×. Wait for new edge detail too.
  if (power === '20') await expect.poll(() => requests).toContain('14/28_31.png');
  expect(requests.filter(tile => tile.startsWith(`${level - 1}/`))).toEqual([]);
}

test('cache mode keeps the 40x viewport and releases the preview on a downgrade', async ({ page }) => {
  await page.setViewportSize({ width: 1680, height: 1050 });
  await openWorkbench(page, 16384);
  await page.getByTestId('mode-slide').click();
  const cache = page.getByRole('combobox', { name: '浏览器缓存' });
  await cache.selectOption('economy');
  const input = page.getByLabel('指定倍率');
  await expect(input).toBeEnabled();
  await input.fill('40');
  await input.press('Enter');
  const mag = page.getByTestId('slide-magnification').locator('strong');
  await expect(mag).toHaveText('40');
  await cache.selectOption('balanced');
  await expect(page.locator('canvas.coordinate-pyramid')).toBeAttached({ timeout: 8000 });
  await expect(mag).toHaveText('40');
  await expect.poll(() => page.locator('canvas.coordinate-pyramid').evaluate((e: HTMLCanvasElement) =>
    e.getContext('2d')!.getImageData(0, 0, 1, 1).data[3])).toBe(255);
  await cache.selectOption('economy');
  await expect(page.locator('canvas.coordinate-pyramid')).toHaveCount(0);
  await expect(mag).toHaveText('40');
  await page.reload();
  await page.getByTestId('mode-slide').click();
  await expect(cache).toHaveValue('economy');
});

test('fractional zoom skips the coarser level even when it is closer to 1:1', async ({ page }) => {
  await checkZoomLevels(page, '12.4', 13, 16);
});

test('half scale keeps sharp candidates when the coarse level scores infinity', async ({ page }) => {
  await checkZoomLevels(page, '20', 14, 32);
});

test('messages and progress leave the WSI viewport in place', async ({ page }) => {
  await openWorkbench(page);
  const viewer = page.getByTestId('coordinate-viewer');
  const before = await viewer.boundingBox();
  const service = page.getByTestId('service-button');
  const serviceColors = () => service.evaluate(el => {
    const style = getComputedStyle(el);
    return [style.backgroundColor, style.color];
  });
  const idleColors = await serviceColors();
  await page.getByRole('button', { name: '重读批量清单' }).click();
  await expect(page.getByRole('progressbar')).toBeVisible();
  await expect(service).toBeDisabled();
  expect.soft(await serviceColors()).toEqual(idleColors);
  expect.soft(await viewer.boundingBox()).toEqual(before);
  await page.getByRole('button', { name: '取消操作' }).click();
  await expect(page.getByText(/操作已取消/)).toBeVisible();
  expect.soft(await viewer.boundingBox()).toEqual(before);
  await page.getByRole('button', { name: '关闭通知' }).click();
  await expect(page.getByText(/操作已取消/)).toHaveCount(0);
  await page.route('**/draft/rows?*', route => route.fulfill({ status: 500, json: { detail: '测试读取失败' } }), { times: 1 });
  await page.getByRole('button', { name: '刷新集合' }).click();
  await expect(page.getByRole('alert').filter({ hasText: '测试读取失败' })).toBeVisible();
  expect(await viewer.boundingBox()).toEqual(before);
  await page.getByRole('button', { name: '切片模式' }).click();
  await expect(page.getByText(/测试读取失败/)).toHaveCount(0);
  await page.getByRole('button', { name: '图块模式' }).click();
  await expect(page.getByText(/测试读取失败/)).toBeVisible();
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByText(/测试读取失败/)).toHaveCount(0);
  expect(await viewer.boundingBox()).toEqual(before);
});

test('a narrow rail keeps the viewer in place during a failed list refresh and recovery', async ({ page }) => {
  // Keep both the left rail and the refresh button in view to exclude browser auto-scroll.
  await page.setViewportSize({ width: 560, height: 1600 });
  await openWorkbench(page);
  const viewer = page.getByTestId('coordinate-viewer');
  const before = await viewer.boundingBox();
  await page.route('**/coordinate-collections', route => route.fulfill({
    status: 500, json: { detail: '集合列表错误' },
  }), { times: 1 });
  await page.getByRole('button', { name: '刷新集合' }).click();
  await expect(page.getByText(/集合列表错误/)).toBeVisible();
  expect.soft(await viewer.boundingBox()).toEqual(before);
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByText(/集合列表错误/)).toHaveCount(0);
  expect(await viewer.boundingBox()).toEqual(before);
});

test('failed submissions retry the same operation, unrelated errors can be dismissed', async ({ page }) => {
  await openWorkbench(page);
  const viewer = page.getByTestId('coordinate-viewer');
  const before = await viewer.boundingBox();
  await page.route('**/coordinate-collections/discover', route => route.fulfill({
    status: 500, json: { detail: '清单读取失败' },
  }), { times: 1 });
  await page.getByRole('button', { name: '重读批量清单' }).click();
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('清单读取失败');
  await alert.getByRole('button', { name: '重试' }).click();
  await expect(page.getByRole('progressbar')).toBeVisible();
  await page.getByRole('button', { name: '取消操作' }).click();
  await page.getByRole('button', { name: '关闭通知' }).click();
  await page.route('**/draft/delete', route => route.fulfill({ status: 404 }));
  await page.getByRole('button', { name: /删除所选/ }).click();
  await page.getByRole('button', { name: /确认删除/ }).click();
  await expect(alert).toContainText('404');
  await expect(alert.getByRole('button', { name: '重试' })).toHaveCount(0);
  await alert.getByRole('button', { name: '关闭错误' }).click();
  await expect(alert).toHaveCount(0);
  expect(await viewer.boundingBox()).toEqual(before);
});

test('a long batch warning scrolls without covering the toolbar or resizing the viewer', async ({ page }) => {
  await openWorkbench(page);
  const viewer = page.getByTestId('coordinate-viewer');
  const before = await viewer.boundingBox();
  const errors = Array.from({ length: 50 }, (_, i) => ({ path: 'sample'.repeat(24) + i, message: '文件缺失' }));
  await page.route('**/coordinate-collections/discover', route => route.fulfill({
    json: { operation_id: 'batch', state: 'completed', result: { collections: [], errors } },
  }));
  await page.getByRole('button', { name: '重读批量清单' }).click();
  const summary = page.getByText(/50 个文件问题/);
  await expect(summary).toBeVisible();
  const messages = page.locator('.coordinate-messages');
  expect(await messages.evaluate(el => el.scrollHeight > el.clientHeight && el.scrollWidth === el.clientWidth)).toBe(true);
  await page.getByRole('button', { name: '适应全片' }).click();
  await summary.click();
  await expect(messages.getByRole('list')).toBeHidden();
  expect(await viewer.boundingBox()).toEqual(before);
});

test('desktop controls stay readable at minimum panel width', async ({ page }) => {
  await openWorkbench(page);
  const handle = page.getByRole('button', { name: '收起右侧栏' });
  await handle.press('Home');
  await page.getByRole('button', { name: '展开右侧栏' }).press('ArrowLeft');
  const panel = page.getByRole('complementary', { name: 'Patch 操作侧栏' });
  expect((await panel.boundingBox())?.width).toBe(248);
  expect.soft((await page.getByRole('banner').boundingBox())!.height).toBeLessThanOrEqual(64);
  expect.soft(await handle.evaluate(el => getComputedStyle(el).backgroundColor)).toBe('rgba(0, 0, 0, 0)');
  const buttons = panel.getByRole('region', { name: '画布工具' }).getByRole('button');
  const rows = await buttons.evaluateAll(elements => elements.slice(-4).map(el => el.getBoundingClientRect().top));
  expect.soft(new Set(rows).size).toBe(2);
  await page.getByText('图层显示', { exact: true }).click();
  await expect(page.getByLabel('未选中 Patch 显示')).toBeVisible();
  expect(await panel.locator('button:visible, select:visible, input:visible, label:visible').evaluateAll(elements =>
    elements.filter(el => parseFloat(getComputedStyle(el).fontSize) < 13 || el.scrollWidth > el.clientWidth + 1)
      .map(el => el.getAttribute('aria-label') || el.textContent))).toEqual([]);
  await panel.getByRole('button', { name: /坐标列表/ }).click();
  await expect(panel.getByRole('button', { name: /9007199254740997/ })).toBeVisible();
  expect(await panel.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  await panel.getByRole('button', { name: '下一页' }).click();
  await expect(panel.getByText('2 / 11')).toBeVisible();
});

test('thin divider retains its drag target and restores the adjusted width on click', async ({ page }) => {
  await openWorkbench(page);
  const handle = page.getByRole('button', { name: '收起左侧栏' });
  const rail = page.getByTestId('workspace-sidebar');
  const viewer = page.getByTestId('coordinate-viewer');
  const start = (await rail.boundingBox())!;
  expect((await viewer.boundingBox())!.x - start.width).toBe(1);
  const { x, y, width } = (await handle.boundingBox())!;
  expect(width).toBeGreaterThanOrEqual(12);
  await page.mouse.move(x + 3, y + 100);
  await page.mouse.down();
  await page.mouse.move(x + 43, y + 100, { steps: 5 });
  await page.mouse.up();
  await expect(rail).toHaveCSS('width', start.width + 40 + 'px');
  await handle.click();
  await expect(rail).toBeHidden();
  await page.getByRole('button', { name: '展开左侧栏' }).click();
  await expect(rail).toHaveCSS('width', start.width + 40 + 'px');
});

test('both modes share one zoom group even with the left rail closed', async ({ page }) => {
  await openWorkbench(page);
  const zoom = page.getByRole('group', { name: 'WSI 缩放控制' });
  await expect(zoom.getByRole('button', { name: '放大 WSI' })).toBeEnabled();
  await expect(page.getByRole('button', { name: '图块模式' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByTestId('mode-slide').click();
  await expect(page.getByTestId('slide-controls')).toBeVisible();
  await expect(page.getByRole('button', { name: /适应/ })).toHaveCount(1);
  await expect(page.getByRole('button', { name: '切片模式' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: '收起左侧栏' }).click();
  await zoom.getByRole('button', { name: '放大 WSI' }).click();
  await zoom.getByRole('button', { name: '适应全片' }).click();
  await page.getByRole('button', { name: '图块模式' }).click();
  await expect(zoom).toHaveCount(1);
});

test('long names do not cause horizontal overflow in either mode', async ({ page }) => {
  await openWorkbench(page);
  for (const width of [1024, 901, 768, 375, 320]) {
    await page.setViewportSize({ width, height: 700 });
    for (const mode of ['slide', 'patch']) {
      await page.getByTestId('mode-' + mode).click();
      await expect(page.getByTestId('slide-controls')).toHaveCount(mode === 'slide' ? 1 : 0);
      expect.soft(await page.evaluate(() => document.documentElement.scrollWidth), mode + ' at ' + width).toBe(width);
      for (const pane of ['.coordinate-rail', '.coordinate-details', '.app-header']) {
        expect.soft(await page.locator(pane).evaluate(el => el.scrollWidth - el.clientWidth), pane + ' at ' + width).toBe(0);
      }
    }
  }
});
