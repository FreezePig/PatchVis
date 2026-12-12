import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { createPatchWorkspace } from './helpers/workspace';

async function openFixture(page: Page, request: APIRequestContext) {
  const { wid } = await createPatchWorkspace(request);
  await page.goto('/');
  await page.getByTestId('workspace-select').selectOption(wid);
  await page.getByTestId('mode-patch').click();
  await expect(page.getByTestId('gallery')).toBeVisible();
  await expect(page.getByTestId('patch-card-e2e-001')).toBeVisible({ timeout: 15000 });
}

test('gallery, eligible context, unbound image and comparison', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await openFixture(page, request);
  await page.getByTestId('patch-card-e2e-001').click();
  await expect(page.getByTestId('patch-detail').getByAltText('e2e-001 原图')).toHaveClass('image-ready');
  await expect(page.getByTestId('slide-context')).toBeVisible();
  await expect(page.getByTestId('patch-overlay')).toBeVisible();
  await page.getByRole('checkbox', { name: '比较 e2e-001', exact: true }).check();
  await page.getByRole('checkbox', { name: '比较 e2e-002', exact: true }).check();
  await expect(page.getByTestId('comparison').getByAltText('比较 e2e-001')).toHaveClass('image-ready');
  await page.getByTestId('patch-card-e2e-003').click();
  await expect(page.getByTestId('patch-detail').getByAltText('e2e-003 原图')).toHaveClass('image-ready');
  await expect(page.getByTestId('slide-context')).toHaveCount(0);
  await expect(page.getByTestId('patch-detail')).toContainText('未绑定位置');
  expect(errors).toEqual([]);
});

test('independent slide viewer opens DZI without creating patches and restores the view', async ({ page, request }) => {
  await openFixture(page, request);
  const wid = await page.getByTestId('workspace-select').inputValue();
  const count = await request.post(`/api/v1/workspaces/${encodeURIComponent(wid)}/patches/query`, { data: { limit: 1 } });
  const before = (await count.json()).total;
  await page.getByTestId('mode-slide').click();
  await expect(page.getByTestId('slide-viewer')).toBeVisible();
  await expect(page.getByTestId('slide-context')).toHaveCount(0);
  await expect(page.getByRole('status', { name: '' }).filter({ hasText: '读取 slide' })).toHaveCount(0);
  await page.getByRole('button', { name: '放大 slide' }).click();
  await page.getByRole('button', { name: '适应窗口', exact: true }).click();
  await expect.poll(async () => {
    const response = await request.get(`/api/v1/workspaces/${encodeURIComponent(wid)}/view-state`);
    return (await response.json()).viewer_mode;
  }).toBe('slide');
  await page.reload();
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('slide-viewer')).toBeVisible();
  const after = await request.post(`/api/v1/workspaces/${encodeURIComponent(wid)}/patches/query`, { data: { limit: 1 } });
  expect((await after.json()).total).toBe(before);
});

test('selection and comparison reopen, snapshot downloads, jobs are visible', async ({ page, request }) => {
  await openFixture(page, request);
  await page.getByTestId('patch-card-e2e-004').click();
  await page.getByRole('checkbox', { name: '比较 e2e-004', exact: true }).check();
  const wid = await page.getByTestId('workspace-select').inputValue();
  await expect.poll(async () => {
    const response = await request.get(`/api/v1/workspaces/${encodeURIComponent(wid)}/view-state`);
    const view = await response.json();
    return view.selected_patch_id && view.comparison_ids?.includes(view.selected_patch_id);
  }).toBe(true);
  await page.reload();
  await expect(page.getByTestId('patch-detail').getByAltText('e2e-004 原图')).toHaveClass('image-ready');
  await expect(page.getByRole('checkbox', { name: '比较 e2e-004', exact: true })).toBeChecked();
  const rail = page.getByRole('complementary', { name: '数据来源和集合' });
  const download = page.waitForEvent('download');
  await rail.getByRole('button', { name: '导出快照', exact: true }).click();
  expect((await download).suggestedFilename()).toMatch(/patchvis-.*-snapshot\.json/);
  await rail.getByTestId('jobs-button').click();
  await expect(page.getByTestId('jobs')).toBeVisible();
  await expect(page.getByTestId('jobs')).toContainText('已完成');
});

test('new workspace and small-screen workbench remain usable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  const workspaceSelect = page.getByTestId('workspace-select');
  await expect(workspaceSelect.locator('option').first()).toHaveAttribute('value', '__new_workspace__');
  await expect(workspaceSelect.locator('option').first()).toHaveText('新建工作区');
  await workspaceSelect.selectOption('__new_workspace__');
  const dialog = page.getByRole('dialog', { name: '新建工作区' });
  const name = `界面验收 ${Date.now()}`;
  await dialog.getByRole('textbox', { name: '工作区名称' }).fill(name);
  await expect(dialog.getByRole('button', { name: '创建工作区', exact: true })).toBeDisabled();
  await dialog.getByTestId('directory-root').first().click();
  await dialog.getByTestId('use-directory').click();
  await dialog.getByRole('button', { name: '创建工作区', exact: true }).click();
  await expect(workspaceSelect).toContainText(name);
  await expect(page.getByTestId('mode-patch')).toHaveText('Patch mode');
  await expect(page.getByTestId('mode-slide')).toHaveText('Slide mode');
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  await page.getByTestId('mode-patch').click();
  await expect(page.getByTestId('gallery')).toBeVisible();
  await expect(page.getByText('集合中还没有 patch')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole('complementary', { name: '数据来源和集合' }).getByRole('button', { name: '导入数据', exact: true }).click();
  await expect(page.getByRole('dialog', { name: '导入数据' })).toBeVisible();
  await page.getByRole('button', { name: '关闭面板', exact: true }).click();
});
