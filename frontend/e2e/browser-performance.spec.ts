import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { createPatchWorkspace } from './helpers/workspace';

test.use({ headless: process.env.PATCHVIS_HEADED_PERF !== '1' });

test('foreground browser cached patch selection baseline, 200 visible switches', async ({ page, request, browserName }) => {
  test.setTimeout(180000);
  const { wid, patches } = await createPatchWorkspace(request);
  // Unbound images isolate patch switching from linked slide latency.
  for (const name of ['e2e-003', 'e2e-006']) {
    const patch = patches.find(p => p.external_patch_id === name)!;
    expect((await request.get(`/api/v1/workspaces/${wid}/patches/${patch.patch_id}/pixels/${patch.current_pixel_version}/image`)).ok()).toBeTruthy();
  }
  await page.goto('/');
  await page.bringToFront();
  await page.getByTestId('workspace-select').selectOption(wid);
  await expect(page.getByRole('status').filter({ hasText: '恢复工作区视图' })).toHaveCount(0);
  await page.getByTestId('mode-patch').click();
  await expect(page.getByTestId('patch-card-e2e-003')).toBeVisible();
  expect(await page.evaluate(() => document.visibilityState)).toBe('visible');
  const measure = (name: string) => page.evaluate(async externalId => {
    const button = document.querySelector<HTMLButtonElement>(`[data-testid="patch-card-${externalId}"]`);
    if (!button) throw new Error(`Patch not visible: ${externalId}`);
    const start = performance.now();
    button.click();
    return await new Promise<number>((resolve, reject) => {
      const deadline = start + 10000;
      const frame = () => {
        const image = document.querySelector<HTMLImageElement>(`[data-testid="patch-detail"] img[alt="${externalId} 原图"]`);
        if (image?.classList.contains('image-ready') && image.complete && image.naturalWidth > 0) {
          requestAnimationFrame(() => resolve(performance.now() - start));
        } else if (performance.now() > deadline) reject(new Error('Image did not reach a displayed frame'));
        else requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    });
  }, name);
  for (let i = 0; i < 10; i++) await measure(i % 2 ? 'e2e-003' : 'e2e-006');
  const values = [];
  for (let i = 0; i < 200; i++) values.push(await measure(i % 2 ? 'e2e-003' : 'e2e-006'));
  expect(await page.evaluate(() => document.visibilityState)).toBe('visible');
  values.sort((a, b) => a - b);
  const report = {
    browser: browserName, browserVersion: page.context().browser()?.version(), visibility: 'visible throughout start/end',
    viewport: page.viewportSize(), transport: 'Chromium -> Vite5173 proxy -> Uvicorn8000 loopback',
    cache: 'server derivative cache warmed; HTTP revalidation enabled; image load and displayed frames measured',
    pixels: '256x256 generated RGB PNG; display pipeline outputs sRGB', n: values.length,
    p50_ms: Number(((values[99] + values[100]) / 2).toFixed(3)), p95_ms: Number(values[190].toFixed(3)),
    initial_target_p95_ms: 200, target_met: values[190] <= 200,
    method: 'DOM click through selected image load, plus next animation frame; 10 warmups excluded',
    headless: process.env.PATCHVIS_HEADED_PERF !== '1', note: 'Automated page brought to foreground; loopback only, no external network claim',
  };
  const folder = path.resolve(process.cwd(), '..', 'reports');
  await fs.mkdir(folder, { recursive: true });
  await fs.writeFile(path.join(folder, 'browser-performance.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
});
