import { expect, test } from '@playwright/test';

// The dedicated service references the same previously loaded real WSI.
test.use({ baseURL: process.env.PATCHVIS_WSI_BASE_URL ?? 'http://127.0.0.1:8002' });

test('sidebar clear, cache cleanup and reload preserve the real slide and its view', async ({ page, request }) => {
  test.setTimeout(90000);
  const wid = 'slide-benchmark';
  const sources = (await (await request.get(`/api/v1/workspaces/${wid}/sources`)).json()).items;
  const resources = (await (await request.get(`/api/v1/workspaces/${wid}/sources/${sources[0].source_id}/resources`)).json()).items;
  const resource = resources[0];
  expect(resource.metadata.dimensions_l0).toEqual([70984, 46885]);
  const ref = Object.fromEntries(['source_id', 'slide_id', 'content_version'].map(key => [key, resource[key]]));
  expect((await request.post('/_benchmark/reset')).ok()).toBeTruthy();
  expect((await request.put(`/api/v1/workspaces/${wid}/view-state`, { data: {
    viewer_mode: 'slide', slide_view: { slide_ref: ref, viewport: { x: .35, y: .22, width: .12, height: .075 }, objective_power_override: 40 },
  } })).ok()).toBeTruthy();
  await page.addInitScript(id => localStorage.setItem('patchvis.workspace', id), wid);
  let tileRequests = 0;
  page.on('request', req => { if (req.url().includes('/zoom_files/')) tileRequests++; });
  const ready = async () => {
    await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'true', { timeout: 30000 });
    await expect(page.getByLabel('切片图像加载状态')).toHaveCount(0, { timeout: 30000 });
  };
  const view = async () => (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view;
  await page.goto('/');
  await ready();
  const controls = page.getByTestId('slide-controls');
  const oldCanvas = await page.getByTestId('slide-viewer').elementHandle();
  const scale = Number(await page.getByTestId('slide-magnification').getAttribute('data-value'));
  await controls.getByRole('button', { name: '清空当前视图', exact: true }).click();
  await expect(page.getByRole('heading', { name: '当前视图已清空', exact: true })).toBeVisible();
  expect(await oldCanvas!.evaluate(element => element.isConnected)).toBe(false);
  await expect.poll(async () => (await view()).paused).toBe(true);
  const saved = await view();
  expect(saved.slide_ref).toEqual(ref);
  expect(saved.objective_power_override).toBe(40);
  await page.reload();
  await expect(page.getByRole('heading', { name: '当前视图已清空', exact: true })).toBeVisible();
  const blankRequests = tileRequests;
  await page.waitForTimeout(500);
  expect(tileRequests).toBe(blankRequests);
  await controls.getByRole('button', { name: '重新加载', exact: true }).click();
  await ready();
  await expect.poll(async () => Number(await page.getByTestId('slide-magnification').getAttribute('data-value'))).toBeCloseTo(scale, 1);

  // Failure remains visible and retryable. The successful retry uses the real
  // endpoint (not a mock) and does not reload/refill until explicitly requested.
  let reject = true;
  await page.route('**/api/v1/cache?include_native=true', route => reject ? route.abort('connectionrefused') : route.continue());
  await controls.getByRole('button', { name: '清理缓存', exact: true }).click();
  await expect(controls.getByRole('alert')).toBeVisible();
  await expect(page.getByTestId('slide-viewer')).toHaveCount(0);
  reject = false;
  const cleared = page.waitForResponse(response => response.url().endsWith('/api/v1/cache?include_native=true') && response.request().method() === 'DELETE');
  await controls.getByRole('alert').getByRole('button', { name: '重试', exact: true }).click();
  expect((await (await cleared).json()).native_cleared).toBe(true);
  await expect(controls.getByRole('status', { name: '视图操作状态' })).toContainText('图像缓存已清理');
  await expect(page.getByTestId('slide-viewer')).toHaveCount(0);
  const beforeReload = tileRequests;
  await page.waitForTimeout(500);
  expect(tileRequests).toBe(beforeReload);
  await controls.getByRole('button', { name: '重新加载', exact: true }).click();
  await ready();
  const after = await view();
  expect(after.slide_ref).toEqual(ref);
  expect(after.objective_power_override).toBe(40);
  const patches = await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} });
  expect((await patches.json()).total).toBe(0);
  expect((await (await request.get(`/api/v1/workspaces/${wid}/sources/${sources[0].source_id}/resources`)).json()).items[0].content_version).toBe(resource.content_version);
  await page.screenshot({ path: '../reports/slide-actions/desktop.png' });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(controls.getByRole('button', { name: '清理缓存', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
