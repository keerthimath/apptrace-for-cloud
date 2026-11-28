import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Served by the Flask server under /ui/ (src/web_server.py). `npm run dev` proxies the API to it.
export default defineConfig({
  base: '/ui/',
  plugins: [react()],
  server: { proxy: { '/api': 'http://localhost:8000', '/login': 'http://localhost:8000' } },
  build: { outDir: 'dist', emptyOutDir: true, sourcemap: false },
  test: { environment: 'jsdom', globals: true, setupFiles: ['src/test/setup.ts'] },
});
