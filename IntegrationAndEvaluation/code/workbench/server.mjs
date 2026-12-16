import { accessSync, constants, createReadStream } from 'node:fs';
import { mkdir, realpath, stat } from 'node:fs/promises';
import { extname, join, resolve } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createWorkbenchServer } from '../../../ConstraintModelingAgent/code/src/server.mjs';
import { WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';
import { WorkflowJobs } from './jobs.mjs';

const host = '127.0.0.1';
const runtime = fileURLToPath(new URL('./runtime-data/', import.meta.url));
const publicDirectory = fileURLToPath(new URL('./public', import.meta.url));
const font = fileURLToPath(new URL('../../../ConstraintModelingAgent/code/apps/pi-web/assets/fonts/noto-cjk.woff2', import.meta.url));
const types = new Map([
  ['.html', 'text/html; charset=utf-8'],
  ['.css', 'text/css; charset=utf-8'],
  ['.js', 'text/javascript; charset=utf-8'],
  ['.mjs', 'text/javascript; charset=utf-8'],
  ['.png', 'image/png'],
  ['.webp', 'image/webp'],
  ['.jpg', 'image/jpeg'],
  ['.svg', 'image/svg+xml'],
  ['.woff2', 'font/woff2'],
]);

async function staticPage(request, response, url) {
  if (!['GET', 'HEAD'].includes(request.method)) return false;
  const home = ['/', '/workflow', '/workflow/'].includes(url.pathname);
  const name = home ? '/index.html' : url.pathname;
  const type = types.get(extname(name));
  if (!type || !/^\/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*\/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*$/u.test(name)) return false;
  const filename = name === '/fonts/noto-cjk.woff2' ? font : join(publicDirectory, name.slice(1));
  let file;
  try {
    if (await realpath(filename) !== filename) return false;
    file = await stat(filename);
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    if (home) throw new WorkbenchError(503, 'workflow_page_missing', '未找到统一工作台的静态入口。');
    return false;
  }
  if (!file.isFile()) return false;
  response.writeHead(200, { 'content-type': type, 'content-length': file.size });
  if (request.method === 'HEAD') response.end();
  else await pipeline(createReadStream(filename), response);
  return true;
}

async function openDefaultIntake(options) {
  const { startIntake } = await import('./intake.mjs');
  return startIntake(options);
}

function defaultPython() {
  const installed = join(runtime, 'python', 'bin', 'python');
  try {
    accessSync(installed, constants.X_OK);
    return installed;
  } catch {
    return 'python3';
  }
}

function listen(server, port, onListen) {
  return new Promise((accept, reject) => {
    server.once('error', reject);
    server.listen(port, host, () => {
      server.off('error', reject);
      onListen();
      accept();
    });
  });
}

export async function startWorkflowWorkbench({
  port = Number(process.env.CORPUSFORGE_WEB_PORT ?? 4315),
  dataDir = process.env.CORPUSFORGE_WEB_DATA || runtime,
  python = process.env.CORPUSFORGE_PYTHON || defaultPython(),
  database = process.env.T2_DB,
  openIntake = openDefaultIntake,
} = {}) {
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error('CORPUSFORGE_WEB_PORT 需要有效的 TCP 端口。');
  await mkdir(dataDir, { recursive: true, mode: 0o700 });
  const directory = await realpath(dataDir);
  const intake = await openIntake({ dataDir: directory, python });
  let jobs;
  let server;
  let origin;
  let closing;
  const close = () => closing ??= (async () => {
    const httpClosed = server && new Promise((accept) => server.close(() => accept()));
    try {
      if (jobs) await jobs.close(httpClosed);
      else await httpClosed;
    } finally {
      await intake.close();
    }
  })();
  try {
    jobs = new WorkflowJobs({ dataDir: directory, python, resolveMaterial: (id, context) => intake.resolveMaterial(id, context) });
    const t2Database = database === ':memory:' ? database : resolve(database || join(directory, 't2-workbench.sqlite'));
    ({ server } = createWorkbenchServer({
      database: t2Database,
      t1SourceOrigin: intake.t1Origin ?? null,
      requestHandler: async (request, response, url, { workbench }) => {
        if (await staticPage(request, response, url)) return true;
        const context = { workbench, t2Origin: origin };
        return await jobs.handle(request, response, url, context) || await intake.handle(request, response, url, context);
      },
    }));
    await listen(server, port, () => { origin = `http://${host}:${server.address().port}`; });
    return { server, origin, dataDir: directory, close };
  } catch (error) {
    await close();
    throw error;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const service = await startWorkflowWorkbench();
  console.log(`CorpusForge 统一工作台 ${service.origin}`);
  const stop = () => void service.close().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
  process.once('SIGINT', stop);
  process.once('SIGTERM', stop);
}
