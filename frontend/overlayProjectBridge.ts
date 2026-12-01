import type { Plugin } from 'vite';

export function overlayProjectBridge(engineOrigin: string): Plugin {
  return {
    name: 'gcw-overlay-project-bridge',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const match = /^\/gcw-overlay-project\/([1-9]\d*)\/\?generation=([0-9a-f-]{36})$/.exec(req.url || '');
        if (req.method !== 'GET' || !match) return next();
        const id = match[1];
        try {
          const upstream = await fetch(new URL('/overlay-engine/', engineOrigin), {
            signal: AbortSignal.timeout(5000),
          });
          if (!upstream.ok) throw new Error('Overlay Studio unavailable');
          const html = await upstream.text();
          if (!html.includes('<title>Overlay Studio</title>') || !html.includes('<head>')) {
            throw new Error('Overlay Studio identity mismatch');
          }
          res.setHeader('Content-Type', 'text/html; charset=utf-8');
          res.setHeader('Cache-Control', 'no-store');
          res.end(html.replace('<head>', `<head><base href="/overlay-engine/"><script src="/gcw-overlay-storage.js" data-project="${id}" data-generation="${match[2]}"></script>`));
        } catch {
          res.statusCode = 502;
          res.end('Overlay Studio unavailable');
        }
      });
    },
  };
}
