import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The dev server forwards API and WebSocket calls to the FastAPI backend on port 8000, so the
// browser only talks to one origin (http://localhost:5173) and video range requests pass through.
const API = process.env.TENNEX_API || 'http://127.0.0.1:8000' // TENNEX_API: another backend address

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: API, changeOrigin: true },
      '/ws': { target: API.replace('http', 'ws'), ws: true },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test-setup.js',
  },
})
