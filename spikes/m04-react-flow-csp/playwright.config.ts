import { defineConfig, devices } from '@playwright/test'

// Runs the CSP check against the production build served by server.mjs.
// `npm run build` must run first; the server exits if dist/ is missing.
const port = 4317
const baseURL = `http://127.0.0.1:${String(port)}`

export default defineConfig({
  testDir: './e2e',
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: 'list',
  outputDir: 'test-results',
  use: {
    baseURL,
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'node server.mjs',
    url: baseURL,
    reuseExistingServer: false,
    env: { SPIKE_PORT: String(port) },
  },
})
