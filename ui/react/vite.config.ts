import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig, loadEnv } from 'vite'
import path from 'node:path'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, path.resolve(import.meta.dirname, '../..'), '')
  const apiPort = env.PY_STREMIO_API_PORT ?? '8765'
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: {
        '@': path.resolve(import.meta.dirname, './src'),
      },
    },
    server: {
      host: '127.0.0.1',
      port: Number(env.PY_STREMIO_FRONTEND_PORT ?? '5173'),
      strictPort: true,
      proxy: {
        '/api': { target: `http://127.0.0.1:${apiPort}`, ws: true },
      },
    },
    build: {
      outDir: '../../py_stremio/api/static',
      emptyOutDir: true,
    },
  }
})
