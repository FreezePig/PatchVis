import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { createSlideWorkspace } from './helpers/workspace';

async function open(page: Page, wid: string) {
  await page.goto('/');
  await page.getByTestId('workspace-select').selectOption(wid);
  await expect(page.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'true');
}

test('full-height image, sidebar tools, exact presets and custom magnification retain viewport across reload', async ({ page, request }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const { wid } = await createSlideWorkspace(request, '倍率面板验收');
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/versions/*/metadata', async route => {
    const response = await route.fetch(); const data = await response.json();
    await route.fulfill({ response, json: { ...data, display_name: 'calibrated-example.svs', metadata: { ...data.metadata, objective_power: 40 } } });
  });
  await open(page, wid);
  const rail = page.getByRole('complementary', { name: '数据来源和集合' });
  await expect(rail.getByTestId('current-slide-name')).toHaveText('calibrated-example.svs');
  await expect(rail.getByRole('button', { name: '适应窗口', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Slide 浏览器', exact: true })).toHaveCount(0);
  const bounds = await page.getByTestId('slide-viewer').boundingBox();
  const workbench = await page.locator('.workbench-slide').boundingBox();
  expect(bounds!.y).toBeCloseTo(workbench!.y, 0);
  expect(bounds!.height).toBeGreaterThan(850);
  expect(await page.getByTestId('slide-magnification').evaluate(el => parseFloat(getComputedStyle(el.querySelector('strong')!).fontSize))).toBeGreaterThanOrEqual(36);
  for (const value of [1, 10, 20, 40]) {
    await rail.getByRole('button', { name: `放大到 ${value} 倍`, exact: true }).click();
    await expect.poll(async () => Number(await rail.getByTestId('slide-magnification').getAttribute('data-value'))).toBeCloseTo(value, 1);
  }
  await rail.getByRole('spinbutton', { name: '指定倍率' }).fill('12.5');
  await rail.getByRole('button', { name: '应用', exact: true }).click();
  await expect.poll(async () => Number(await rail.getByTestId('slide-magnification').getAttribute('data-value'))).toBeCloseTo(12.5, 1);
  await expect.poll(async () => (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view.viewport?.width).toBeGreaterThan(0);
  // Save reflects the requested zoom, not an earlier completed animation.
  const initial = Number(await rail.getByTestId('slide-magnification').getAttribute('data-value'));
  await expect.poll(async () => {
    const v = (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view.viewport;
    const canvasWidth = (await page.getByTestId('slide-viewer').boundingBox())!.width;
    return v ? 40 * canvasWidth / (2048 * v.width) : 0;
  }).toBeCloseTo(initial, 1);
  await page.reload();
  await expect.poll(async () => Number(await page.getByTestId('slide-magnification').getAttribute('data-value'))).toBeCloseTo(12.5, 1);
  expect((await (await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} })).json()).total).toBe(0);
  expect(errors).toEqual([]);
});

test('unknown objective requires manual calibration and mobile controls do not overflow', async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { wid } = await createSlideWorkspace(request, '倍率面板验收');
  await open(page, wid);
  const controls = page.getByTestId('slide-controls');
  await expect(controls.getByRole('button', { name: '放大到 40 倍' })).toBeDisabled();
  await controls.getByRole('spinbutton', { name: '原始倍率' }).fill('20');
  await controls.getByRole('button', { name: '应用标定' }).click();
  await controls.getByRole('button', { name: '放大到 40 倍' }).click();
  await expect.poll(async () => Number(await controls.getByTestId('slide-magnification').getAttribute('data-value'))).toBeCloseTo(40, 1);
  await expect.poll(async () => (await (await request.get(`/api/v1/workspaces/${wid}/view-state`)).json()).slide_view.objective_power_override).toBe(20);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.reload();
  await expect(page.getByText('原始 20×（手动标定）')).toBeVisible();
});
