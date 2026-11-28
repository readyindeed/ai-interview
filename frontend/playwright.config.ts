import { defineConfig, devices } from '@playwright/test'

// Browser smoke test (REA-14). It runs against a stack that is already up,
// normally the Compose smoke project that `scripts/e2e-smoke.sh` starts on
// port 18000. Playwright never starts a server itself (no `webServer`).
const baseURL = process.env.E2E_BASE_URL ?? 'http://127.0.0.1:18000'

export default defineConfig({
  testDir: './e2e',
  // A stray `test.only` must not silently shrink the CI run.
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: 'list',
  // Traces land here; CI uploads this folder only when a test failed.
  outputDir: 'test-results',
  use: {
    baseURL,
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
