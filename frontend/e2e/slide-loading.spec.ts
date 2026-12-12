import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import { createSlideWorkspace } from './helpers/workspace';

async function open(page: Page, wid: string) {
  await page.goto('/');
  await page.getByTestId('workspace-select').selectOption(wid);
  await expect(page.getByTestId('slide-viewer')).toBeVisible();
}
async function ready(page: Page) {
  await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'true', { timeout: 15000 });
  await expect(page.getByRole('status').filter({ hasText: /(?:读取|细化) slide/ })).toHaveCount(0, { timeout: 15000 });
}

test('metadata does not signal tile readiness; zoom and viewport saves preserve viewer and cached imagery', async ({ page, request }) => {
  const { wid } = await createSlideWorkspace(request, 'Slide loading');
  const errors: string[] = [], requests = new Map<string, number>();
  page.on('pageerror', error => errors.push(error.message));
  let descriptors = 0;
  page.on('request', event => {
    if (!event.url().includes(`/workspaces/${wid}/`)) return;
    if (event.url().endsWith('/zoom.dzi')) descriptors++;
    if (event.url().includes('/zoom_files/')) requests.set(event.url(), (requests.get(event.url()) ?? 0) + 1);
  });
  let release!: () => void;
  const tilesAllowed = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/zoom_files/**', async route => { await tilesAllowed; await route.continue(); });
  await open(page, wid);
  await expect.poll(() => requests.size).toBeGreaterThan(0);
  await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'false');
  await expect(page.getByRole('status').filter({ hasText: '读取 slide' })).toBeVisible();
  release();
  await ready(page);
  // Vite's React StrictMode may open twice on mount; navigation must add none.
  const openedDescriptors = descriptors;
  expect(openedDescriptors).toBeGreaterThan(0);
  const canvas = await page.getByTestId('slide-viewer').elementHandle();
  const navigator = await page.locator('[data-testid="slide-viewer"] .navigator').elementHandle();
  expect(canvas).not.toBeNull(); expect(navigator).not.toBeNull();
  const view = async () => (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view.viewport;
  await expect.poll(async () => (await view())?.width).toBeGreaterThan(0);
  const original = await view();
  await page.getByRole('button', { name: '放大 slide' }).click();
  await expect.poll(async () => (await view())?.width).toBeLessThan(original.width * .9);
  await ready(page);
  const zoomed = await view(), cached = new Map(requests);
  await page.getByRole('button', { name: '放大 slide' }).click();
  await expect.poll(async () => (await view())?.width).toBeLessThan(zoomed.width * .9);
  await ready(page);
  await page.getByRole('button', { name: '缩小 slide' }).click();
  // 1.5 * .67 returns within .5% of the previous view, reusing its decoded tiles.
  await expect.poll(async () => Math.abs((await view()).width - zoomed.width) / zoomed.width).toBeLessThan(.02);
  await ready(page);
  expect(await canvas!.evaluate(node => node.isConnected)).toBe(true);
  expect(await navigator!.evaluate(node => node.isConnected)).toBe(true);
  expect(descriptors).toBe(openedDescriptors);
  for (const [url, count] of cached) expect(requests.get(url), `cached tile fetched again: ${url}`).toBe(count);
  await page.getByRole('button', { name: '适应窗口', exact: true }).click();
  await expect.poll(async () => (await view()).width).toBeGreaterThan(zoomed.width);
  await page.reload();
  await ready(page);
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  const patches = await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} });
  expect((await patches.json()).total).toBe(0);
  expect(errors).toEqual([]);
});

test('a fixed 40x view requests its full-resolution tiles before declaring main imagery ready', async ({ page, request }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const { wid, slideRef } = await createSlideWorkspace(request, '40x resolution priority');
  const width = 1212 / 2048, height = 866 / 2048;
  await expect(await request.put(`/api/v1/workspaces/${wid}/view-state`, { data: {
    viewer_mode: 'slide', slide_view: { slide_ref: slideRef, objective_power_override: 40,
      viewport: { x: .5 - width / 2, y: .375 - height / 2, width, height } },
  } })).toBeOK();
  let targetRequests = 0, release!: () => void;
  const allowed = new Promise<void>(resolve => { release = resolve; });
  // 2048px has DZI max level 11. A fit-to-window navigator uses lower levels;
  // holding level 11 tests whether the main viewer slips through a blurry ladder.
  await page.route('**/zoom_files/11/**', async route => { targetRequests++; await allowed; await route.continue(); });
  try {
    await open(page, wid);
    await expect.poll(() => targetRequests).toBeGreaterThan(0);
    await page.waitForTimeout(250);
    await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'false');
    await expect(page.getByTestId('slide-magnification')).toHaveAttribute('data-value', '40');
  } finally { release(); }
  await ready(page);
  expect((await (await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} })).json()).total).toBe(0);
});

test('transient tile failures recover through bounded native retries without a permanent alert', async ({ page, request }) => {
  const { wid } = await createSlideWorkspace(request, 'Slide loading');
  let failedUrl: string | undefined, failures = 0;
  await page.route('**/zoom_files/**', async route => {
    // In this 2048px fit view, level 10 belongs to the main image. The
    // navigator's lower-level failures must not gate main-view readiness.
    const url = route.request().url();
    if (!failedUrl && /\/zoom_files\/10\//.test(url)) failedUrl = url;
    if (url === failedUrl && failures < 2) {
      failures++;
      await route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":{"code":"busy","message":"temporary fixture failure"}}' });
    } else await route.continue();
  });
  await open(page, wid);
  await expect.poll(() => failures).toBe(2);
  await ready(page);
  expect(failures).toBe(2);
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect((await (await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} })).json()).total).toBe(0);
});
