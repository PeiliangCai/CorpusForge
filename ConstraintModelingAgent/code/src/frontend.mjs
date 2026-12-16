import { createHash } from 'node:crypto';
import { readFile, realpath } from 'node:fs/promises';
import { extname, join, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const exportDirectory = fileURLToPath(new URL('../apps/pi-web/out', import.meta.url));
export const workbenchPolicy = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'";

const assetTypes = new Map([
  ['.css', 'text/css; charset=utf-8'],
  ['.js', 'text/javascript; charset=utf-8'],
  ['.png', 'image/png'],
  ['.woff2', 'font/woff2'],
]);

function isAsset(pathname) {
  return pathname === '/icon.png' || (
    pathname.startsWith('/_next/static/') &&
    /^\/_next\/static\/(?:[A-Za-z0-9_@.-]+\/)*[A-Za-z0-9_@.-]+$/.test(pathname) &&
    pathname.split('/').every(part => part !== '.' && part !== '..') &&
    assetTypes.has(extname(pathname))
  );
}

async function exportedPage() {
  const directory = await realpath(exportDirectory);
  const filename = await realpath(join(directory, 'index.html'));
  if (!filename.startsWith(directory + sep)) throw new Error('Frontend entry is outside the static export');
  const html = await readFile(filename, 'utf8');
  const scripts = new Set();
  // App Router emits inline hydration blocks. Bind their exact bytes to this export's policy.
  for (const [, source] of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)) {
    if (source) scripts.add(`'sha256-${createHash('sha256').update(source).digest('base64')}'`);
  }
  return { html, policy: `${workbenchPolicy}; ${['script-src', "'self'", ...scripts].join(' ')}` };
}

export function createFrontend() {
  let page;
  return async function serveFrontend(pathname, method, response) {
    if (method !== 'GET' && method !== 'HEAD') return false;
    if (pathname === '/') {
      page ??= exportedPage().catch((error) => {
        page = undefined;
        if (error.code === 'ENOENT') return null;
        throw error;
      });
      const document = await page;
      if (!document) {
        response.writeHead(503, { 'content-type': 'text/plain; charset=utf-8' });
        response.end(method === 'HEAD' ? undefined : '请运行 npm run build 构建 T2 Pi Web 工作台。');
        return true;
      }
      response.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'content-security-policy': document.policy });
      response.end(method === 'HEAD' ? undefined : document.html);
      return true;
    }
    if (!isAsset(pathname)) return false;
    let bytes;
    try {
      const directory = await realpath(exportDirectory);
      const filename = await realpath(join(directory, pathname));
      if (!filename.startsWith(directory + sep)) return false;
      bytes = await readFile(filename);
    } catch (error) {
      if (['ENOENT', 'ENOTDIR', 'EISDIR'].includes(error.code)) return false;
      throw error;
    }
    response.writeHead(200, {
      'content-type': assetTypes.get(extname(pathname)),
      'content-length': bytes.length,
      ...(pathname.startsWith('/_next/static/') && { 'cache-control': 'public, max-age=31536000, immutable' }),
    });
    response.end(method === 'HEAD' ? undefined : bytes);
    return true;
  };
}
