import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

async function workspace(request: APIRequestContext, page: Page, view = {}) {
  const created = await request.post('/api/v1/workspaces', { data: { name: `连接恢复验收 ${Date.now()}` } });
  expect(created.ok()).toBeTruthy();
  const wid = (await created.json()).workspace_id as string;
  expect((await request.put(`/api/v1/workspaces/${wid}/view-state`, { data: view })).ok()).toBeTruthy();
  await page.addInitScript(id => localStorage.setItem('patchvis.workspace', id), wid);
  return wid;
}

async function saved(request: APIRequestContext, wid: string) {
  const response = await request.get(`/api/v1/workspaces/${wid}/view-state`);
  expect(response.ok()).toBeTruthy();
  return response.json();
}

test('manual retry checks availability, retains local changes and resumes saving without a reload', async ({ page, request }) => {
  const wid = await workspace(request, page);
  let offline = false, saves = 0, checks = 0;
  await page.route('**/api/v1/**', route => {
    const req = route.request();
    if (req.url().endsWith('/service')) checks++;
    if (req.url().endsWith('/view-state') && req.method() === 'PUT') saves++;
    return offline ? route.abort('connectionrefused') : route.continue();
  });
  await page.goto('/');
  await expect(page.getByTestId('gallery')).toBeVisible();
  offline = true;
  await page.getByTestId('mode-slide').click();
  const viewFailure = page.getByRole('alert').filter({ hasText: '视图保存失败' });
  await expect(viewFailure).toBeVisible();
  const attempts = saves;
  // A failed retry remains actionable and never pretends the backend restarted.
  await viewFailure.getByRole('button', { name: '重试', exact: true }).click();
  await expect.poll(() => saves).toBeGreaterThan(attempts);
  await expect(viewFailure).toBeVisible();
  offline = false;
  await viewFailure.getByRole('button', { name: '重试', exact: true }).click();
  await expect(viewFailure).toHaveCount(0);
  await expect.poll(async () => (await saved(request, wid)).viewer_mode).toBe('slide');
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  expect(checks).toBeGreaterThan(0);
});

test('health recovery automatically resends the unsaved current view and clears connection errors', async ({ page, request }) => {
  const wid = await workspace(request, page);
  let offline = false, failedChecks = 0;
  await page.route('**/api/v1/**', route => {
    if (offline && route.request().url().endsWith('/service')) failedChecks++;
    return offline ? route.abort('connectionrefused') : route.continue();
  });
  // Install before navigation so the app's health interval is clock-controlled.
  await page.clock.install();
  await page.goto('/');
  await expect(page.getByTestId('gallery')).toBeVisible();
  offline = true;
  await page.getByTestId('mode-slide').click();
  await page.clock.runFor(16000);
  await expect(page.getByRole('alert').filter({ hasText: '视图保存失败' })).toBeVisible();
  await expect(page.getByTestId('service-button')).toContainText('离线');
  const topRetry = page.locator('.app-shell > .error-notice').filter({ hasNotText: '视图保存失败' }).getByRole('button', { name: '重试', exact: true });
  const failuresBeforeRetry = failedChecks;
  await topRetry.click();
  await expect.poll(() => failedChecks).toBeGreaterThan(failuresBeforeRetry);
  await expect(topRetry).toBeEnabled();
  await expect(page.getByTestId('service-button')).toContainText('离线');
  offline = false;
  await page.clock.runFor(16000);
  await expect(page.getByTestId('service-button')).toContainText('已连接');
  await expect(page.locator('.app-shell > .error-notice')).toHaveCount(0);
  await expect.poll(async () => (await saved(request, wid)).viewer_mode).toBe('slide');
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
});

test('a brief outage between healthy checks still retries the unsaved view on the next check', async ({ page, request }) => {
  const wid = await workspace(request, page);
  let offline = false, failedChecks = 0;
  await page.route('**/api/v1/**', route => {
    if (offline && route.request().url().endsWith('/service')) failedChecks++;
    return offline ? route.abort('connectionrefused') : route.continue();
  });
  await page.clock.install();
  await page.goto('/');
  await expect(page.getByTestId('gallery')).toBeVisible();
  await expect(page.getByTestId('service-button')).toContainText('已连接');
  offline = true;
  await page.getByTestId('mode-slide').click();
  await page.clock.runFor(1000);
  await expect(page.getByRole('alert').filter({ hasText: '视图保存失败' })).toBeVisible();
  offline = false;
  await page.clock.runFor(16000);
  await expect(page.locator('.app-shell > .error-notice')).toHaveCount(0);
  await expect.poll(async () => (await saved(request, wid)).viewer_mode).toBe('slide');
  expect(failedChecks).toBe(0);
});

test('failed initial restore cannot save an empty view over the existing view; retry restores it', async ({ page, request }) => {
  const wid = await workspace(request, page, { viewer_mode: 'slide', search: 'preserved server view' });
  let offline = true, putCount = 0;
  await page.route('**/view-state', route => {
    if (route.request().method() === 'PUT') putCount++;
    return offline ? route.abort('connectionrefused') : route.continue();
  });
  await page.goto('/');
  const failure = page.getByRole('alert').filter({ hasText: '视图恢复失败' });
  await expect(failure).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: '恢复工作区视图' })).toBeVisible();
  await page.waitForTimeout(800);
  expect(putCount).toBe(0);
  expect((await saved(request, wid)).search).toBe('preserved server view');
  offline = false;
  await failure.getByRole('button', { name: '重试', exact: true }).click();
  await expect(failure).toHaveCount(0);
  await expect(page.getByTestId('mode-slide')).toHaveAttribute('aria-pressed', 'true');
  expect((await saved(request, wid)).search).toBe('preserved server view');
});
