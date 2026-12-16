import { enc } from './components.js';

export class RequestError extends Error {
  constructor(status, data) {
    super(data.message || '本机工作台请求失败。');
    this.status = status;
    this.code = data.code ?? data.error;
    this.details = data.details;
  }
}

export async function api(path, options) {
  let response;
  try {
    response = await fetch(path, { cache: 'no-store', ...options });
  } catch {
    throw new RequestError(0, { message: '无法连接本机工作台，请检查连接或重试。' });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new RequestError(response.status, data);
  return data;
}

export function send(path, body, method = 'POST', headers = {}) {
  return api(path, {
    method, headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export const taskPath = (id) => `/api/tasks/${enc(id)}`;
export const modelPath = (task, run) => `${taskPath(task)}/runs/${enc(run)}`;
export const jobPath = (task, run) => `/api/workflow/tasks/${enc(task)}/runs/${enc(run)}/job`;
export const intakePath = (task, operation) => `/api/workflow/intake/tasks/${enc(task)}/${operation}`;
export const t1Path = '/api/workflow/t1';
