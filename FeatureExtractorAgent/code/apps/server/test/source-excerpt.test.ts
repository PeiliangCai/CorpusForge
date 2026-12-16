import test from 'node:test';
import assert from 'node:assert/strict';
import { RunStore } from '@t1/agent';
import { buildApp } from '../src/app.js';

const route = '/api/workbench/papers/MED03/source-excerpts';
const selection = {
  text_version: 's3v3-6e1961cd5ca78500bff2c384428b425d', physical_page: 3,
  fragments: [
    { block_id: 'fc4eb9d0723cbcb3b289-p0003-l000075', exact_quote: 'The "Report" section included data on lesion site, type,' },
    { block_id: 'fc4eb9d0723cbcb3b289-p0003-l000076', exact_quote: 'size,' },
  ],
};

test('registered source excerpt verifies the real PDF and anchors selected fragments on one page', async (t) => {
  const store = new RunStore();
  const app = buildApp(store);
  t.after(async () => { await app.close(); store.close(); });
  const valid = await app.inject({ method: 'POST', url: route, payload: selection });
  assert.equal(valid.statusCode, 200, valid.body);
  const excerpt = valid.json();
  assert.equal(excerpt.file_sha256, '36038f5e0ad453343334326a3ba03e6c94e3687ca88574640d54be7056ffa760');
  assert.equal(excerpt.physical_page_count, 9);
  assert.equal(excerpt.source_glyph_check, 'checked_no_detected_gaps');
  assert.equal(excerpt.original_text, selection.fragments.map(({ exact_quote }) => exact_quote).join('\n'));
  assert.deepEqual(excerpt.fragments.map(({ physical_page, start, end }: { physical_page: number; start: number; end: number }) => [physical_page, start, end]),
    [[3, 0, 56], [3, 0, 5]]);
  assert.deepEqual(excerpt.coverage, { scope: 'specified_fragments', full_recall_claimed: false });
  assert.equal(excerpt.model_extraction_performed, false);
  assert.equal(excerpt.medical_quality_approved, false);

  const stale = await app.inject({ method: 'POST', url: route, payload: { ...selection, text_version: 'other-text-version' } });
  assert.equal(stale.statusCode, 400);
  assert.equal(stale.json().error, 'source_excerpt_version_or_page_mismatch');
  const wrongPage = await app.inject({ method: 'POST', url: route, payload: { ...selection, physical_page: 4 } });
  assert.equal(wrongPage.statusCode, 400);
  assert.equal(wrongPage.json().error, 'source_excerpt_location_mismatch');
  const changedQuote = await app.inject({ method: 'POST', url: route, payload: { ...selection,
    fragments: [{ ...selection.fragments[1], exact_quote: 'maximum axial diameter' }],
  } });
  assert.equal(changedQuote.statusCode, 400);
  assert.equal(changedQuote.json().error, 'quote_not_in_source');
});
