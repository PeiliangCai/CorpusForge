import { createHash } from 'node:crypto';
import { canonicalJson, isObject, WorkbenchError } from './workbench-config.mjs';

export const CAPABILITY_OUTCOMES = [
  'numeric_candidate_found', 'candidate_pending_independent_review', 'no_feasible_candidate_within_budget', 'unavailable',
];
export const hasText = (value) => typeof value === 'string' && value.trim().length > 0;
export const isSha256 = (value) => typeof value === 'string' && /^[0-9a-f]{64}$/u.test(value);
export const nonnegativeInteger = (value) => Number.isSafeInteger(value) && value >= 0;
export const nonnegativeNumber = (value) => Number.isFinite(value) && value >= 0;
export const positiveNumber = (value) => Number.isFinite(value) && value > 0;
export const same = (left, right) => canonicalJson(left) === canonicalJson(right);
export const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
export const ctModality = (value) => hasText(value) && value.trim().toUpperCase() === 'CT';
export const axialSlice = (value) => hasText(value)
  && /^(?:single[-_ ]axial[-_ ]slice|axial[-_ ]slice|(?:单张|单幅|单个|单)?轴位(?:\s*CT\s*)?(?:切片|图像|层面)|轴位单(?:切片|层面))$/iu.test(value.trim());
export const pair = (value, valid) => Array.isArray(value) && value.length === 2 && value.every(valid);
export const exactFields = (value, fields) => isObject(value) && Object.keys(value).length === fields.length
  && fields.every((field) => Object.hasOwn(value, field));

export function t3Float(value) {
  const magnitude = Math.abs(value);
  if (magnitude === 0) return Object.is(value, -0) ? '-0.0' : '0.0';
  if (magnitude < 1e-4 || magnitude >= 1e16) return value.toExponential().replace(/e([+-])(\d)$/u, (_match, sign, digit) => `e${sign}0${digit}`);
  return Number.isInteger(value) ? `${value}.0` : String(value);
}

export function check(condition, field) {
  if (!condition) throw new WorkbenchError(422, 'invalid_capability_report', 'T3 能力报告字段无效或与已确认的运行及试算证据不一致。', { field });
}

export function readJsonBytes(value, field) {
  check(typeof value === 'string' || value instanceof Uint8Array, field);
  const bytes = Buffer.from(value);
  let document;
  let json;
  try {
    json = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
    document = JSON.parse(json, (_key, item) => {
      check(typeof item !== 'number' || Number.isFinite(item), field);
      return item;
    });
  } catch {
    check(false, field);
  }
  check(isObject(document), field);
  // At this point the JSON grammar has been checked. Track object keys to reject
  // duplicates, including a literal key repeated with another escape spelling.
  const containers = [];
  let previous;
  for (const [token] of json.matchAll(/"(?:[^"\\]|\\.)*"|[{}[\]:,]|[^\s{}[\]:,"]+/gu)) {
    if (token === '{' || token === '[') containers.push(token === '{' ? new Set() : null);
    if (token === '}' || token === ']') containers.pop();
    const keys = containers.at(-1);
    if (token.startsWith('"') && keys && (previous === '{' || previous === ',')) {
      const key = JSON.parse(token);
      check(!keys.has(key), field);
      keys.add(key);
    }
    previous = token;
  }
  return { bytes, document };
}
