import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { configDefaults } from 'vitest/config'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // Loopback only. Never pass `--host` and never set `allowedHosts: true`.
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      // The browser only talks to the Vite origin; Vite forwards /api to the
      // backend. No `changeOrigin`: the backend sees the original Host header
      // and validates it against its allowlist.
      '/api': { target: 'http://127.0.0.1:8000' },
    },
  },
  build: {
    outDir: 'dist',
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    // e2e/ holds Playwright specs: they run against a live stack with
    // `npx playwright test`, never inside Vitest.
    exclude: [...configDefaults.exclude, 'e2e/**'],
  },
})
