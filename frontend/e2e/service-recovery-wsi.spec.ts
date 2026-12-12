import { expect, test } from '@playwright/test';

// The isolated service's prepare() references the previously loaded large WSI.
// Its reset route is test-only and clears BOTH encoded and native caches.
test.use({ baseURL: process.env.PATCHVIS_WSI_BASE_URL ?? 'http://127.0.0.1:8002' });

test('the previously loaded WSI resumes at its offline-edited viewport after connection recovery', async ({ page, request }) => {
  test.setTimeout(90000);
  const wid = 'slide-benchmark';
  const sources = await request.get(`/api/v1/workspaces/${wid}/sources`);
  expect(sources.ok()).toBeTruthy();
  const sid = (await sources.json()).items[0].source_id;
  const resources = await request.get(`/api/v1/workspaces/${wid}/sources/${sid}/resources`);
  const slide = (await resources.json()).items[0];
  expect(slide.metadata.dimensions_l0).toEqual([70984, 46885]);
  const ref = Object.fromEntries(['source_id', 'slide_id', 'content_version'].map(key => [key, slide[key]]));
  expect((await request.post('/_benchmark/reset')).ok()).toBeTruthy();
  expect((await request.put(`/api/v1/workspaces/${wid}/view-state`, { data: {
    viewer_mode: 'slide', slide_view: { slide_ref: ref, viewport: { x: .35, y: .22, width: .12, height: .075 } },
  } })).ok()).toBeTruthy();
  await page.addInitScript(id => localStorage.setItem('patchvis.workspace', id), wid);
  let offline = false;
  let pendingViewport: { x: number; y: number; width: number; height: number } | undefined;
  await page.route('**/api/v1/**', route => {
    const req = route.request();
    if (offline && req.method() === 'PUT' && req.url().endsWith('/view-state')) {
      pendingViewport = req.postDataJSON().slide_view?.viewport;
    }
    return offline ? route.abort('connectionrefused') : route.continue();
  });
  const ready = async () => {
    await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'true', { timeout: 30000 });
    await expect(page.getByLabel('切片图像加载状态')).toHaveCount(0, { timeout: 30000 });
  };
  await page.goto('/');
  await ready();
  const oldCanvas = await page.getByTestId('slide-viewer').elementHandle();
  expect(oldCanvas).not.toBeNull();
  offline = true;
  await page.getByRole('button', { name: '放大 slide', exact: true }).click();
  await expect(page.getByRole('alert').filter({ hasText: '视图保存失败' })).toBeVisible();
  await expect.poll(() => pendingViewport?.width).toBeLessThan(.12);
  await expect(page.getByTestId('service-button')).toContainText('离线', { timeout: 20000 });
  const expected = pendingViewport!;
  offline = false;
  await page.locator('.app-shell > .error-notice').filter({ hasNotText: '视图保存失败' }).getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByTestId('service-button')).toContainText('已连接');
  // Health can recover before its asynchronous save/refetch work completes.
  // Wait for the old viewer to be replaced before checking the new pixels.
  await expect.poll(() => oldCanvas!.evaluate(element => element.isConnected)).toBe(false);
  await ready();
  await expect(page.locator('.app-shell > .error-notice')).toHaveCount(0);
  const persisted = (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view;
  expect(persisted.slide_ref).toEqual(ref);
  // Error banners resize the canvas, so OSD normalizes its rectangle. Retain
  // the exact image center and the chosen zoom, rather than requiring an
  // identical rectangle across two different canvas aspect ratios.
  expect(persisted.viewport.x + persisted.viewport.width / 2).toBeCloseTo(expected.x + expected.width / 2, 5);
  expect(persisted.viewport.y + persisted.viewport.height / 2).toBeCloseTo(expected.y + expected.height / 2, 5);
  expect(Math.abs(persisted.viewport.width - expected.width) / expected.width).toBeLessThan(.03);
  expect(persisted.viewport.width).toBeLessThan(.12);
  await page.screenshot({ path: '../reports/service-recovery/wsi-restored.png' });
});
