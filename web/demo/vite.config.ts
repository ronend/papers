// A local demo: `npm run demo`. Made-up documents and a fake AI; no AWS and no sign-in.
import { spawn } from 'node:child_process';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';

const API = 'http://127.0.0.1:5174';

const demo: Plugin = {
  name: 'demo',
  configureServer() {
    const server = spawn('../papers/.venv/bin/python', ['demo/server.py'], { stdio: 'inherit' });
    server.on('error', () => console.error('The demo needs papers/.venv; see demo/server.py.'));
    process.on('exit', () => server.kill());
  },
  transformIndexHtml: () => [
    // Add ?sign-in to the address to see the sign-in form.
    {
      tag: 'script', injectTo: 'head-prepend',
      children: `if (location.search.includes('sign-in')) sessionStorage.removeItem('coo.session');
        else sessionStorage.setItem('coo.session', 'demo');`,
    },
    { tag: 'script', attrs: { type: 'module', src: '/demo/brightness.js' }, injectTo: 'body' },
  ],
};

export default defineConfig({
  plugins: [react(), demo],
  server: { host: 'localhost', port: 5173, strictPort: true, proxy: { '/api': API, '/demo-files': API } },
});
