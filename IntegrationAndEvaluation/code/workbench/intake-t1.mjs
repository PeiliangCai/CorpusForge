import { fork } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, realpath } from 'node:fs/promises';
import { isAbsolute, relative, resolve, sep } from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import { WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';

const t1Code = fileURLToPath(new URL('../../../FeatureExtractorAgent/code/', import.meta.url));
const t1Host = fileURLToPath(new URL('./t1-host.mts', import.meta.url));
const maxPdfBytes = 50 * 1024 * 1024;
const upstreamTimeout = 60_000;
const routeId = /^[A-Za-z0-9_:-]{1,160}$/u;

export function t1Id(value) {
  return typeof value === 'string' && routeId.test(value);
}

function localOrigin(value) {
  const url = new URL(value);
  if (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
    || url.username || url.password || url.href !== `${url.origin}/`) throw new TypeError('invalid_t1_origin');
  if (url.hostname === 'localhost') url.hostname = '127.0.0.1';
  return url.origin;
}

function within(root, path) {
  const rel = relative(root, path);
  return Boolean(rel && !isAbsolute(rel) && rel !== '..' && !rel.startsWith(`..${sep}`));
}

async function localDataDir(dataDir, override) {
  const root = await realpath(t1Code);
  const digest = createHash('sha256').update(resolve(dataDir)).digest('hex').slice(0, 24);
  const directory = resolve(root, override ?? `runtime-data/unified-workbench/${digest}`);
  if (!within(root, directory)) throw new TypeError('t1_data_directory_outside_code');
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const actual = await realpath(directory);
  if (!within(root, actual)) throw new TypeError('t1_data_directory_outside_code');
  return actual;
}

function childOrigin(child) {
  return new Promise((accept, reject) => {
    const timer = setTimeout(() => finish(new Error('t1_start_timeout')), 20_000);
    const onExit = () => finish(new Error('t1_service_start_failed'));
    const onError = () => finish(new Error('t1_service_start_failed'));
    function onMessage(value) {
      if (value?.error) return finish(new Error(value.error));
      try { finish(null, localOrigin(value?.origin)); }
      catch { finish(new Error('t1_service_start_failed')); }
    }
    function finish(error, origin) {
      clearTimeout(timer);
      child.off('error', onError).off('exit', onExit).off('message', onMessage);
      if (error) reject(error);
      else accept(origin);
    }
    child.on('error', onError).on('exit', onExit).on('message', onMessage);
  });
}

function closeChild(child) {
  return new Promise(accept => {
    if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return accept();
    const timer = setTimeout(() => child.kill('SIGKILL'), 10_000);
    child.once('exit', () => { clearTimeout(timer); accept(); });
    if (child.connected) child.disconnect();
    else child.kill('SIGTERM');
  });
}

export async function openT1({ dataDir, t1Origin, t1DataDir, environment }) {
  if (t1Origin !== undefined) {
    try { return { origin: localOrigin(t1Origin), mode: 'configured', close: async () => {} }; }
    catch { return { mode: 'configured', unavailableReason: 'invalid_t1_origin', close: async () => {} }; }
  }
  let child;
  try {
    const directory = await localDataDir(dataDir, t1DataDir);
    child = fork(t1Host, [directory], { cwd: t1Code, execArgv: ['--import', 'tsx'],
      env: environment, stdio: ['ignore', 'ignore', 'ignore', 'ipc'] });
    const origin = await childOrigin(child);
    let closing;
    return { origin, mode: 'local', close: () => closing ??= closeChild(child) };
  } catch (error) {
    await closeChild(child);
    return { mode: 'local', unavailableReason: ['t1_data_directory_outside_code', 't1_registered_sources_unavailable'].includes(error.message)
      ? error.message : 't1_service_start_failed', close: async () => {} };
  }
}

export async function callT1(t1, path, options = {}) {
  if (!t1.origin) throw new WorkbenchError(503, t1.unavailableReason ?? 't1_unavailable', '本机 T1 服务当前不可用。');
  try {
    return await fetch(t1.origin + path, { ...options, redirect: 'error', signal: AbortSignal.timeout(upstreamTimeout) });
  } catch {
    throw new WorkbenchError(503, 't1_unavailable', '无法连接已配置的本机 T1 服务。');
  }
}

export async function t1Failure(response, message) {
  const result = await response.json().catch(() => ({}));
  return new WorkbenchError(response.status, result.error ?? result.code ?? 't1_request_failed', result.message ?? message, result);
}

export async function t1Status(t1) {
  try {
    const results = await Promise.all(['/health', '/api/workbench/capabilities', '/api/workbench/models'].map(async path => {
      const response = await callT1(t1, path);
      if (!response.ok) throw await t1Failure(response, '无法读取 T1 服务状态。');
      return response.json();
    }));
    const [health, capabilities, models] = results;
    if (health?.service !== 't1-workbench' || capabilities?.schema_version !== 't1-workbench-capabilities-1') {
      throw new WorkbenchError(503, 't1_service_identity_mismatch', '已配置的服务未返回 T1 工作台标识。');
    }
    return { available: true, mode: t1.mode, runtimeMode: health.runtime_mode, capabilities, models };
  } catch (error) {
    return { available: false, mode: t1.mode, unavailableReason: error.code ?? 't1_unavailable', capabilities: null, models: null };
  }
}

export async function readBody(request, limit) {
  if (Number(request.headers['content-length']) > limit) throw new WorkbenchError(413, 'body_too_large', '提交内容超过允许的大小。');
  const chunks = [];
  let length = 0;
  for await (const chunk of request) {
    length += chunk.length;
    if (length > limit) throw new WorkbenchError(413, 'body_too_large', '提交内容超过允许的大小。');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

const routes = [
  ['GET', /^\/(?:capabilities|catalog|models|papers|runs)$/u],
  ['GET', /^\/papers\/ID(?:\/(?:pdf|source-lines|figures\/ID))?$/u],
  ['POST', /^\/papers$/u, 'pdf'],
  ['POST', /^\/papers\/ID\/(?:runs|source-excerpts)$/u, 'json'],
  ['GET', /^\/runs\/ID(?:\/(?:figures\/ID|exports\/retained_package))?$/u],
  ['POST', /^\/runs\/ID\/records\/ID\/retention$/u, 'json'],
  ['POST', /^\/runs\/ID\/cancel$/u],
  ['GET', /^\/batches\/ID\/exports\/retained_package$/u],
].map(([method, pattern, kind]) => [method, new RegExp(pattern.source.replaceAll('ID', '[A-Za-z0-9_:-]{1,160}'), 'u'), kind]);

function sameOriginLinks(value) {
  if (Array.isArray(value)) value.forEach(sameOriginLinks);
  else if (value && typeof value === 'object') {
    for (const [key, item] of Object.entries(value)) {
      if (key === 'pdf_url' || key === 'url') {
        if (typeof item === 'string' && item.startsWith('/api/t1/workbench/')) {
          value[key] = item.replace('/api/t1/workbench/', '/api/workflow/t1/');
        }
      } else sameOriginLinks(item);
    }
  }
  return value;
}

export async function proxyT1(t1, request, response, url, path) {
  let segments;
  try { segments = path.split('/').map(decodeURIComponent); }
  catch { throw new WorkbenchError(422, 'invalid_t1_path', 'T1 接口的地址无效。'); }
  const decoded = segments.join('/');
  const route = !segments.some(segment => segment.includes('/')) && routes.find(([method, pattern]) => method === request.method && pattern.test(decoded));
  if (!route) throw new WorkbenchError(404, 't1_route_not_found', '统一工作台没有这一项 T1 操作。');
  const allowedQuery = decoded.endsWith('/source-lines') ? ['page', 'text_version'] : [];
  if ([...url.searchParams.keys()].some(key => !allowedQuery.includes(key) || url.searchParams.getAll(key).length !== 1)) {
    throw new WorkbenchError(422, 'invalid_t1_query', 'T1 接口的查询参数无效。');
  }
  const [, , kind] = route;
  const headers = {};
  let body;
  if (kind) {
    const contentType = kind === 'pdf' ? 'application/pdf' : 'application/json';
    if (request.headers['content-type']?.split(';')[0].trim().toLowerCase() !== contentType) {
      throw new WorkbenchError(415, `${kind}_required`, kind === 'pdf' ? '请上传 PDF。' : '请以 JSON 提交。');
    }
    headers['content-type'] = contentType;
    for (const key of ['x-t1-filename', 'x-t1-title', 'x-t1-request-id']) {
      const value = request.headers[key];
      if (typeof value === 'string') headers[key] = value;
    }
    body = await readBody(request, kind === 'pdf' ? maxPdfBytes : 32_768);
  }
  const upstream = await callT1(t1, '/api/workbench' + decoded + url.search, { method: request.method, body, headers });
  const type = upstream.headers.get('content-type')?.split(';')[0];
  if (type === 'application/json') {
    const value = await upstream.json();
    response.writeHead(upstream.status, { 'content-type': 'application/json; charset=utf-8' });
    response.end(JSON.stringify(sameOriginLinks(value)));
    return;
  }
  if (!['application/pdf', 'application/gzip', 'image/png'].includes(type) || !upstream.body) {
    await upstream.body?.cancel();
    throw new WorkbenchError(502, 't1_response_invalid', 'T1 返回了无法读取的响应。');
  }
  const disposition = upstream.headers.get('content-disposition');
  response.writeHead(upstream.status, { 'content-type': type, 'x-content-type-options': 'nosniff',
    ...(disposition ? { 'content-disposition': disposition } : {}) });
  await pipeline(Readable.fromWeb(upstream.body), response);
}
