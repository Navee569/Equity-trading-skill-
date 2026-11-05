import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import packageInfo from './package.json';

const builtAt = new Date().toISOString();

export default defineConfig({
  plugins: [react()],
  define: {
    __APP_VERSION__: JSON.stringify(packageInfo.version),
    __BUILD_TIME__: JSON.stringify(builtAt),
  },
  server: {
    host: '127.0.0.1',
    proxy: { '/api': 'http://127.0.0.1:8765' },
  },
  build: { outDir: 'dist', emptyOutDir: true },
});
