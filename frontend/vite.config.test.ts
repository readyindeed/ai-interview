import { describe, expect, it } from 'vitest'
import config from './vite.config.ts'

// Guards the local-access decisions (M00 D11) against accidental edits.
describe('vite config', () => {
  it('binds the dev server to loopback on a fixed port', () => {
    expect(config.server?.host).toBe('127.0.0.1')
    expect(config.server?.port).toBe(5173)
    expect(config.server?.strictPort).toBe(true)
  })

  it('keeps the default host and CORS checks', () => {
    expect(config.server?.allowedHosts).toBeUndefined()
    expect(config.server?.cors).toBeUndefined()
  })

  it('proxies /api to the local backend without rewriting Host', () => {
    expect(config.server?.proxy).toEqual({
      '/api': { target: 'http://127.0.0.1:8000' },
    })
  })

  it('builds into dist', () => {
    expect(config.build?.outDir).toBe('dist')
  })

  // The Playwright specs in e2e/ need a running stack; Vitest must not pick them up.
  it('keeps the Playwright specs out of the unit test run', () => {
    expect(config.test?.exclude).toContain('e2e/**')
    expect(config.test?.exclude).toContain('**/node_modules/**')
  })
})
