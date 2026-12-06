import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Same plugin set as frontend/vite.config.ts. Only the production build is
// used: the CSP header comes from server.mjs, which Vite's dev server lacks.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: 'dist',
  },
})
