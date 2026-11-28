import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

// Two builds:
// - default: served by the Flask server under /ui/ (src/web_server.py); `npm run dev` proxies the API to it.
// - `--mode offline`: one self-contained index.html in dist-offline/, the template for the owner's offline copy
//   (src/offline_copy.py puts an audit's data into it).
export default defineConfig(({ mode }) => {
  const offline = mode === 'offline';
  return {
    base: offline ? './' : '/ui/',
    plugins: offline ? [react(), viteSingleFile()] : [react()],
    server: { proxy: { '/api': 'http://localhost:8000', '/login': 'http://localhost:8000' } },
    build: { outDir: offline ? 'dist-offline' : 'dist', emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: offline ? 2000 : 500 },
    test: { environment: 'jsdom', globals: true, setupFiles: ['src/test/setup.ts'] },
  };
});
