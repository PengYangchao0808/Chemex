import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

/**
 * ChemEx v0.2.0 web workbench — build/test entry.
 *
 * Dev server: http://127.0.0.1:5173 (strict, fixed).
 * The local FastAPI service owns http://127.0.0.1:8765 and is reached
 * same-origin through the proxy below, so the UI never needs CORS and the
 * WebSocket live channel (/api/v2/live) upgrades through the same port.
 */
const LOCAL_SERVICE_ORIGIN = 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: LOCAL_SERVICE_ORIGIN,
        changeOrigin: true,
        ws: true,
      },
      '/ws': {
        target: LOCAL_SERVICE_ORIGIN,
        changeOrigin: true,
        ws: true,
      },
    },
  },
  preview: {
    // Must be explicit: Vite's preview server defaults to `localhost`, which on
    // Windows resolves to [::1] only, so Playwright's http://127.0.0.1:4173
    // webServer probe would be refused and the e2e gate would time out.
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: true,
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./tests/setup.ts'],
    include: ['tests/**/*.test.ts', 'tests/**/*.test.tsx'],
    exclude: ['node_modules/**', 'dist/**', 'tests/**/w1_e2e/**', 'tests/**/w2_e2e/**', 'tests/**/w3_cloud_e2e/**'],
    restoreMocks: true,
  },
})
