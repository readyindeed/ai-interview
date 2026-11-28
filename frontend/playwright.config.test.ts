// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest'

// Guards the e2e decisions (REA-14) against accidental edits. The config reads
// E2E_BASE_URL when it is imported, so each test imports a fresh copy.
async function loadConfig() {
  vi.resetModules()
  return (await import('./playwright.config.ts')).default
}

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('playwright config', () => {
  it('targets the smoke stack port by default', async () => {
    vi.stubEnv('E2E_BASE_URL', undefined)
    const config = await loadConfig()
    expect(config.use?.baseURL).toBe('http://127.0.0.1:18000')
  })

  it('takes the base URL from E2E_BASE_URL', async () => {
    vi.stubEnv('E2E_BASE_URL', 'http://127.0.0.1:18123')
    const config = await loadConfig()
    expect(config.use?.baseURL).toBe('http://127.0.0.1:18123')
  })

  it('runs only Chromium, from e2e/, without starting a server itself', async () => {
    const config = await loadConfig()
    expect(config.testDir).toBe('./e2e')
    expect(config.projects?.map((project) => project.name)).toEqual([
      'chromium',
    ])
    expect(config.webServer).toBeUndefined()
  })

  it('keeps a trace only for failed tests', async () => {
    const config = await loadConfig()
    expect(config.use?.trace).toBe('retain-on-failure')
    expect(config.outputDir).toBe('test-results')
  })
})
