import { defineConfig, type ProxyOptions } from 'vite'
import react from '@vitejs/plugin-react'

// The API rejects writes whose Origin does not match Host, so the proxy must keep the browser's Host.
// When the API is down, answer 502 rather than the 500 Vite would send for a server bug.
const api: ProxyOptions = {
  target: process.env.TRACE_DEV_API_TARGET || 'http://127.0.0.1:8301',
  changeOrigin: false,
  configure: (proxy) => {
    proxy.on('error', (_error, _request, response) => {
      if (!('headersSent' in response) || response.headersSent) return
      response.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8' })
      response.end('API unreachable')
    })
  },
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: process.env.TRACE_DEV_HOST || '127.0.0.1',
    port: 8300,
    strictPort: true,
    proxy: {
      '/api': api, '/mcp': api, '/.well-known': api,
      '/authorize': api, '/token': api, '/register': api, '/revoke': api,
    },
  },
})
