import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:http';
import test from 'node:test';
import { createWorkbenchServer } from '../src/server.mjs';

const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const selection = { text_version: 'page-v1', physical_page: 3, fragments: [{ block_id: 'line-1', exact_quote: 'lesion size' }] };
const excerpt = {
  schema_version: 't1-source-excerpt-1', kind: 'located_source_excerpt', document_id: 'paper-1', title: 'Route contract test',
  citation: { doi: 'mock-doi', uri: 'https://example.org/article', credit: 'Route contract fixture', license: 'CC BY 4.0',
    license_url: 'https://creativecommons.org/licenses/by/4.0/' },
  file_sha256: '1'.repeat(64), source_ir_sha256: '2'.repeat(64), text_version: 'page-v1', physical_page: 3, physical_page_count: 3,
  source_glyph_check: 'checked_no_detected_gaps', coverage: { scope: 'specified_fragments', full_recall_claimed: false },
  joiner: '\n', original_text: 'lesion size', model_extraction_performed: false, medical_quality_approved: false,
  fragments: [{ ...selection.fragments[0], text_version: 'page-v1', physical_page: 3, start: 5, end: 16,
    occurrence: 0, bbox: [1, 2, 10, 8], location_precision: 'whole_textline_not_exact_glyph' }],
};

async function listen(server) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return `http://127.0.0.1:${server.address().port}`;
}

test('T2 imports local T1 excerpt bytes as unconfirmed background and refuses a forged selection', async t => {
  let sourceBytes = JSON.stringify(excerpt);
  const upstream = createServer((request, response) => {
    if (request.method !== 'POST' || request.url !== '/api/workbench/papers/paper-1/source-excerpts') {
      response.writeHead(404).end();
      return;
    }
    request.resume();
    response.writeHead(200, { 'content-type': 'application/json' }).end(sourceBytes);
  });
  const t1SourceOrigin = await listen(upstream);
  t.after(() => new Promise(done => upstream.close(done)));
  const { server } = createWorkbenchServer({ database: ':memory:', t1SourceOrigin });
  const origin = await listen(server);
  t.after(() => new Promise(done => server.close(done)));

  async function post(path, body, status) {
    const response = await fetch(origin + path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    const value = await response.json();
    assert.equal(response.status, status, JSON.stringify(value));
    return value;
  }

  const task = await post('/api/tasks', { taskType: 'Recorded scope', mode: 'real', requestText: 'Record size.' }, 201);
  const route = `/api/tasks/${task.task.id}/imports/source-excerpts`;
  const payload = { revision: task.revision, documentId: 'paper-1', selection, excerptSha256: hash(sourceBytes) };
  assert.equal((await post(route, { ...payload, excerptSha256: '0'.repeat(64) }, 422)).code, 'source_excerpt_digest_mismatch');
  assert.equal((await post(route, { ...payload, originalText: 'fabricated' }, 422)).code, 'invalid_source_excerpt_selection');
  sourceBytes = JSON.stringify({ ...excerpt, medical_quality_approved: true });
  assert.equal((await post(route, { ...payload, excerptSha256: hash(sourceBytes) }, 422)).code, 'invalid_source_excerpt');
  sourceBytes = JSON.stringify(excerpt);
  const imported = await post(route, payload, 200);
  assert.deepEqual(imported.tendencies, []);
  assert.equal(imported.background.length, 1);
  assert.equal(imported.background[0].sourceType, 'literature');
  assert.deepEqual(imported.background[0].originalFragments, excerpt.fragments);
  assert.equal(imported.background[0].approval.medicalQualityApproved, false);
  assert.equal(imported.imports[0].source_digest, hash(sourceBytes));
  const retried = await post(route, { ...payload, revision: imported.revision }, 200);
  assert.deepEqual(retried, imported);
});
