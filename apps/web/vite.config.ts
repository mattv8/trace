import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The API rejects writes whose Origin does not match Host, so the proxy must keep the browser's Host.
const api = { target: 'http://127.0.0.1:8301', changeOrigin: false }

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 8300, strictPort: true, proxy: { '/api': api, '/mcp': api } },
})
