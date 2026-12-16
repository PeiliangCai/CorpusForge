import { createServer } from 'node:http';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { WorkbenchStore } from './store.mjs';
import { Workbench } from './workbench.mjs';
import { isObject, requireRevision, WorkbenchError } from './workbench-config.mjs';
import { createFrontend, workbenchPolicy } from './frontend.mjs';
import { serializeHandoff } from './handoff.mjs';
import { sourceExcerptOrigin } from './evidence-source-excerpt.mjs';

const DEFAULT_DB = fileURLToPath(new URL('../runtime-data/t2-workbench.sqlite', import.meta.url));
const JSON_LIMIT = 16 * 1024 * 1024;
const PACKAGE_LIMIT = 128 * 1024 * 1024;

function sendJson(response, status, bytes, headers = {}) {
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', ...headers });
  response.end(bytes);
}

function json(response, status, value) {
  return sendJson(response, status, JSON.stringify(value));
}

async function readBody(request, limit) {
  if (Number(request.headers['content-length']) > limit) {
    throw new WorkbenchError(413, 'body_too_large', '提交内容超过工作台允许的大小。');
  }
  let length = 0;
  const chunks = [];
  for await (const chunk of request) {
    length += chunk.length;
    if (length > limit) throw new WorkbenchError(413, 'body_too_large', '提交内容超过工作台允许的大小。');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

function jsonBytes(request) {
  if (request.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
    throw new WorkbenchError(415, 'json_required', '请以 application/json 提交。');
  }
  return readBody(request, JSON_LIMIT);
}

async function bodyJson(request) {
  const bytes = await jsonBytes(request);
  let parsed;
  try {
    parsed = JSON.parse(bytes);
  } catch {
    throw new WorkbenchError(400, 'invalid_json', 'JSON 请求格式有误。');
  }
  if (!isObject(parsed)) throw new WorkbenchError(422, 'json_object_required', 'JSON 请求必须为对象。');
  return parsed;
}

function checkLocalRequest(request) {
  const host = request.headers.host;
  if (!/^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/i.test(host ?? '')
    || (request.headers.origin && request.headers.origin !== `http://${host}`)) {
    throw new WorkbenchError(403, 'local_origin_required', '工作台仅接受本机同源请求。');
  }
}

function revisionQuery(url) {
  const value = url.searchParams.get('revision');
  return value == null ? undefined : requireRevision(Number(value));
}

export function createWorkbenchServer({ database = DEFAULT_DB, store, evidence, modeling, modelingOptions = {},
  t1SourceOrigin = process.env.T2_SOURCE_EXCERPT_ORIGIN, requestHandler } = {}) {
  const excerptOrigin = t1SourceOrigin === null ? null : sourceExcerptOrigin(t1SourceOrigin);
  const owned = !store;
  const workbenchStore = store ?? new WorkbenchStore(database);
  const artifactDirectory = process.env.T2_ARTIFACT_DIR
    || (database === ':memory:' ? undefined : join(dirname(resolve(database)), 'artifacts'));
  const workbench = new Workbench({ store: workbenchStore, evidence, modeling, excerptOrigin,
    modelingOptions: { artifactDirectory, ...modelingOptions } });
  const serveFrontend = createFrontend();
  const server = createServer(async (request, response) => {
    response.setHeader('cache-control', 'no-store');
    response.setHeader('x-content-type-options', 'nosniff');
    response.setHeader('content-security-policy', workbenchPolicy);
    try {
      checkLocalRequest(request);
      const url = new URL(request.url, `http://${request.headers.host}`);
      if (requestHandler && await requestHandler(request, response, url, { workbench })) return;
      const parts = url.pathname.split('/').filter(Boolean);
      const method = request.method;
      if (await serveFrontend(url.pathname, method, response)) return;
      if (parts[0] === 'api' && parts[1] === 'tasks') {
        const [, , taskId, resource, recordId, action, childId, subaction] = parts;
        if (parts.length === 2 && method === 'GET') return json(response, 200, workbench.tasks());
        if (parts.length === 2 && method === 'POST') return json(response, 201, workbench.createTask(await bodyJson(request)));
        if (parts.length === 3 && taskId === 'example' && method === 'POST') return json(response, 201, await workbench.createExample());
        if (parts.length === 3 && method === 'GET') return json(response, 200, workbench.task(taskId, revisionQuery(url)));
        if (parts.length === 3 && method === 'PUT') return json(response, 200, workbench.save(taskId, await bodyJson(request)));
        if (parts.length === 4 && resource === 'proposal' && method === 'POST') {
          return json(response, 200, await workbench.propose(taskId, await bodyJson(request)));
        }
        if (parts.length === 5 && resource === 'proposal' && recordId === 'resolve' && method === 'POST') {
          return json(response, 200, workbench.resolveProposal(taskId, await bodyJson(request)));
        }
        if (parts.length === 4 && resource === 'sources' && method === 'POST') {
          return json(response, 200, await workbench.addSource(taskId, await bodyJson(request)));
        }
        if (parts.length === 4 && resource === 'sources' && method === 'DELETE') {
          return json(response, 200, workbench.removeSource(taskId, await bodyJson(request)));
        }
        if (parts.length === 4 && resource === 'imports' && method === 'POST') {
          const revision = requireRevision(revisionQuery(url));
          const name = url.searchParams.get('name') ?? 'retained-package.tar.gz';
          return json(response, 200, await workbench.importEvidence(taskId, revision, name, await readBody(request, PACKAGE_LIMIT)));
        }
        if (parts.length === 5 && resource === 'imports' && recordId === 'source-excerpts' && method === 'POST') {
          return json(response, 200, await workbench.importSourceExcerpt(taskId, await bodyJson(request)));
        }
        if (parts.length === 4 && resource === 'confirm' && method === 'POST') {
          return json(response, 200, workbench.confirm(taskId, await bodyJson(request)));
        }
        if (parts.length === 4 && resource === 'runs' && method === 'POST') {
          const run = await workbench.startRun(taskId, await bodyJson(request));
          return json(response, run.status === 'running' ? 202 : 200, run);
        }
        if (parts.length === 5 && resource === 'runs' && method === 'GET') {
          return json(response, 200, workbench.run(taskId, recordId));
        }
        if (parts.length === 6 && resource === 'runs' && action === 'stop' && method === 'POST') {
          return json(response, 200, workbench.stopRun(taskId, recordId));
        }
        if (resource === 'runs' && action === 'capability-reports') {
          if (parts.length === 6 && method === 'POST') {
            const revision = revisionQuery(url);
            return json(response, 200, workbench.reportCapability(taskId, recordId, await jsonBytes(request), revision));
          }
          if (method === 'GET' && (parts.length === 7 || (parts.length === 8 && subaction === 'source'))) {
            const { summary, reportBytes, sourceBytes } = workbench.archivedCapabilityReport(taskId, recordId, childId);
            const filename = subaction === 'source' ? `t2-${summary.source_purpose}-${recordId}.json` : `capability-${summary.sha256}.json`;
            return sendJson(response, 200, subaction === 'source' ? sourceBytes : reportBytes,
              { 'content-disposition': `attachment; filename="${filename}"` });
          }
        }
        if (parts.length === 6 && resource === 'runs' && action === 't5-batch') {
          if (method === 'GET') return json(response, 200, { batch: workbench.t5Batch(taskId, recordId) });
          if (method === 'POST') return json(response, 200, { batch: workbench.bindT5Batch(taskId, recordId, await bodyJson(request)) });
        }
        if (parts.length === 5 && resource === 'handoffs' && method === 'GET') {
          const bundle = workbench.handoff(taskId, recordId, url.searchParams.get('purpose') ?? 'review');
          return sendJson(response, 200, serializeHandoff(bundle),
            { 'content-disposition': `attachment; filename="t2-${bundle.purpose}-${bundle.run.id}.json"` });
        }
        if (parts.length === 4 && resource === 'feedback' && method === 'POST') {
          return json(response, 200, workbench.reportFeedback(taskId, await bodyJson(request)));
        }
        if (parts.length === 5 && resource === 'feedback' && recordId === 'batch' && method === 'POST') {
          return json(response, 200, { reports: workbench.reportFeedbackBatch(taskId, await bodyJson(request)) });
        }
        if (parts.length === 6 && resource === 'feedback' && action === 'rechecks' && method === 'POST') {
          return json(response, 200, workbench.bindRecheck(taskId, recordId, await bodyJson(request)));
        }
        if (parts.length === 8 && resource === 'feedback' && action === 'rechecks' && subaction === 'reports' && method === 'POST') {
          return json(response, 200, workbench.reportRecheck(taskId, recordId, childId, await bodyJson(request)));
        }
      }
      throw new WorkbenchError(404, 'not_found', '找不到请求的页面或接口。');
    } catch (error) {
      if (response.headersSent) return response.destroy();
      if (!(error instanceof WorkbenchError)) console.error(error);
      json(response, error.status ?? 500, {
        code: error.code ?? 'internal_error', message: error instanceof WorkbenchError ? error.message : '工作台无法完成该操作。',
        details: error instanceof WorkbenchError ? error.details : undefined,
      });
    }
  });
  if (owned) server.once('close', () => workbenchStore.close());
  return { server, workbench, store: workbenchStore };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const host = process.env.T2_HOST || '127.0.0.1';
  const port = Number(process.env.T2_PORT ?? 4312);
  if (!['127.0.0.1', '::1'].includes(host) || !Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error('T2_HOST 须为本机地址，T2_PORT 须为可用的 TCP 端口。');
  }
  const { server } = createWorkbenchServer({ database: process.env.T2_DB || DEFAULT_DB });
  server.listen(port, host, () => {
    console.log(`T2 需求确认工作台 http://${host.includes(':') ? `[${host}]` : host}:${server.address().port}`);
  });
}
