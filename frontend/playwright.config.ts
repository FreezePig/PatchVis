import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  reporter: [['list'], ['junit', { outputFile: '../reports/browser-tests.xml' }]],
  use: { baseURL: process.env.PATCHVIS_BASE_URL ?? 'http://127.0.0.1:5173', trace: 'retain-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], channel: process.env.PATCHVIS_BROWSER_CHANNEL } }],
});
