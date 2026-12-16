import assert from 'node:assert/strict';
import test from 'node:test';
import { archive, makeBatchFixture, makeRetainedFixture } from '../fixtures/evidence/synthetic-package.mjs';
import { importRetainedPackage, makeManualTendency } from '../src/evidence.mjs';

test('retained T1 evidence keeps each complete description and all authoritative anchors in the correct role', async () => {
  const source = makeRetainedFixture();
  const imported = await importRetainedPackage(source.archive('evidence/'));
  assert.equal(imported.batchId, null);
  assert.equal(imported.documents[0].coverageStatus, 'incomplete');
  assert.equal(imported.documents[0].selectedRecordCount, 2);
  assert.equal(imported.documents[0].excludedRecordCount, 1);
  assert.equal(imported.documents[0].rejectedCount, 0);
  assert.equal(imported.documents[0].medicalQualityApproved, false);
  assert.equal(imported.tendencies.length, 1);
  assert.equal(imported.background.length, 1);
  assert.equal(imported.tendencies[0].role, 'primary_candidate');
  assert.equal(imported.background[0].role, 'background_suggestion');
  for (const row of [...imported.tendencies, ...imported.background]) {
    assert.equal(row.sourceType, 'literature');
    assert.equal(row.approval.medicalQualityApproved, false);
    assert.equal(row.approval.text, 'unconfirmed');
    assert.equal(row.approval.image, 'unconfirmed');
    assert.equal(row.retention.status, 'kept');
    assert.equal(row.retention.reviewStatus, 'retained_unconfirmed');
    assert.equal(row.provenance.engineeringOnly, true);
    assert.equal(row.provenance.fullRecallClaimed, false);
    assert.equal(row.sourceRef.sourceVersion, 'synthetic-pdf-edition-v1');
    assert.match(row.sourceRef.uri, /\/synthetic-paper\/pdf$/u);
    assert.equal(row.context.modality.value, 'CT');
    assert.equal(row.context.diseaseOrLesion.status, 'unknown');
  }
  assert.equal(imported.tendencies[0].originalText, source.records[0].envelope.record.original_quote);
  assert.deepEqual(imported.tendencies[0].originalFragments, source.records[0].delivered.original_fragments);
  assert.deepEqual(imported.tendencies[0].tags, ['形态', '边界']);
  assert.equal(imported.tendencies[0].locationSuggestion.status, 'proposed');
  assert.equal(imported.tendencies[0].locationSuggestion.suggestedText, '结节边缘呈分叶状。');
  assert.equal(imported.tendencies[0].locationSuggestion.applied, false);
  assert.equal(imported.background[0].originalText, '仅在增强期，\n示例𠮷征象也可能不可见。');
  assert.equal(imported.background[0].context.status, 'needs_context');
  assert.equal(imported.background[0].context.assertion.value, 'uncertain');
  assert.equal(imported.background[0].context.applicability.original_wording, '仅在增强期');
  assert.deepEqual(imported.background[0].sourceRef.pages, [1, 2]);
  assert.equal(imported.background[0].provenance.contiguousSourceQuote, false);
  assert.ok(imported.diagnostics.some(item => item.code === 'record_needs_context' && item.recordId === imported.background[0].sourceRef.recordId));
  assert.equal(imported.diagnostics.some(item => item.severity === 'error'), false);
});

test('text and whole figures are independent and corrupted image assets leave valid text available', async () => {
  const source = makeRetainedFixture();
  const valid = await importRetainedPackage(source.archive());
  assert.equal(valid.tendencies[0].figures.status, 'paired');
  assert.equal(valid.tendencies[0].figures.paired[0].captionFragments[0].exact_quote, '图 1 合成图片。');
  assert.equal(valid.tendencies[0].figures.paired[0].assets[0].packagePath, 'figures/synthetic.png');
  assert.equal(valid.tendencies[0].approval.image, 'unconfirmed');
  delete source.files['figures/synthetic.png'];
  const degraded = await importRetainedPackage(source.archive());
  assert.equal(degraded.tendencies[0].figures.status, 'pending');
  assert.equal(degraded.tendencies[0].figures.declaredStatus, 'paired');
  assert.deepEqual(degraded.tendencies[0].figures.paired, []);
  assert.deepEqual(degraded.tendencies[0].figures.proposedFigureIds, ['fig-synthetic']);
  assert.equal(degraded.tendencies[0].originalText, valid.tendencies[0].originalText);
  assert.ok(degraded.diagnostics.some(item => item.code === 'figure_pairing_pending'));
});

test('historical text confirmation uses only a human event bound to the original record version', async () => {
  // A production-shaped schema is exercised only inside this synthetic unit test.
  const flags = { fixture: false, controlledFixture: false, origin: 'historical_compatibility_replay', historical: true };
  const bound = await importRetainedPackage(makeRetainedFixture(flags).archive());
  assert.equal(bound.tendencies[0].approval.text, 'historical_approved');
  assert.equal(bound.tendencies[0].approval.historicalReviews[0].scope, 'text_only');
  assert.equal(bound.tendencies[0].approval.historicalReviews[0].recordVersion, 2);
  assert.equal(bound.tendencies[0].approval.historicalReviews[0].textFingerprint, bound.tendencies[0].sourceRef.textFingerprint);
  assert.equal(bound.tendencies[0].approval.image, 'unconfirmed');
  assert.equal(bound.tendencies[0].approval.medicalQualityApproved, false);
  for (const overrides of [{ staleReview: true }, { fixture: true }, { controlledFixture: true }, { origin: 'example' }, { sourceKind: 'engineering_fixture' }]) {
    const fixture = await importRetainedPackage(makeRetainedFixture({ ...flags, ...overrides }).archive());
    const approval = fixture.tendencies[0].approval;
    assert.equal(approval.text, 'unconfirmed');
    assert.equal(approval.image, 'unconfirmed');
    assert.deepEqual(approval.historicalReviews, []);
    assert.equal(approval.sourceReviewEvents.length, 1);
  }
});

test('delivered source bindings, original fragments, and the two fingerprints are checked independently', async () => {
  const mutations = [
    ['record_source_mismatch', row => { row.envelope.record.extraction_trace.source_binding.run_id = 'another-run'; }],
    ['source_record_fingerprint_mismatch', row => { row.envelope.record.context.after = 'rewritten'; }],
    ['fragment_invalid', row => { row.delivered.original_fragments[0].physical_page = 0; }],
    ['original_mismatch', row => { row.delivered.original_fragments[0] = { ...row.delivered.original_fragments[0], exact_quote: '甲'.repeat(17), end: 19 }; }],
    ['text_fingerprint_mismatch', row => { row.delivered.text_fingerprint = 'a'.repeat(64); }],
    ['delivery_fingerprint_mismatch', row => { row.delivered.delivery_fingerprint = 'a'.repeat(64); }],
    ['record_retention_mismatch', row => { row.delivered.human_confirmation = { decision: 'approved' }; }],
    ['annotation_mismatch', row => { row.annotation.deleted = true; }],
  ];
  for (const [code, edit] of mutations) {
    const source = makeRetainedFixture();
    const row = source.records[0];
    row.delivered.original_fragments = structuredClone(row.delivered.original_fragments);
    edit(row);
    const imported = await importRetainedPackage(source.archive());
    assert.equal(imported.tendencies.length, 0, code);
    assert.equal(imported.background.length, 1, code);
    assert.equal(imported.documents[0].status, 'partial', code);
    assert.ok(imported.diagnostics.some(item => item.code === code && item.severity === 'error'), code);
  }
});

test('records excluded in the current snapshot are isolated even if accidentally added to a delivery', async () => {
  const source = makeRetainedFixture();
  const excluded = { ...source.records[0].delivered, record_id: 'synthetic-excluded' };
  source.files['delivery.json'].records.push(excluded);
  const result = await importRetainedPackage(source.archive());
  assert.equal(result.tendencies.length, 1);
  assert.equal(result.tendencies[0].sourceRef.recordId, 'synthetic-description');
  assert.ok(result.diagnostics.some(item => item.code === 'excluded_record_in_output'));
  assert.equal(result.documents[0].status, 'partial');
});

test('malformed or overnested authoritative JSONL lines leave valid sibling records visible', async () => {
  const source = makeRetainedFixture();
  const inputs = [['{"truncated":\n', 'invalid_jsonl_record'], ['['.repeat(65) + ']'.repeat(65) + '\n', 'entry_limit']];
  for (const [line, code] of inputs) {
    const result = await importRetainedPackage(source.archive('', { 'records.jsonl': line }));
    assert.equal(result.documents[0].status, 'partial');
    assert.equal(result.tendencies.length, 0);
    assert.equal(result.background.length, 1);
    assert.ok(result.diagnostics.some(item => item.code === code && item.line === 1 && item.entry === 'records.jsonl'));
  }
});

test('batch import uses declared member paths, maintains version isolation and continues past invalid and empty papers', async () => {
  const first = makeRetainedFixture({ runId: 'synthetic-run-first' });
  const second = makeRetainedFixture({ runId: 'synthetic-run-second', textVersion: 'synthetic-text-v2', sourceVersion: 'synthetic-pdf-edition-v2' });
  const members = [
    { run_id: 'synthetic-run-first', document_id: 'synthetic-paper', original_filename: 'example-v1.pdf', package: 'nested/synthetic-run-first.tar.gz', kept_count: 2 },
    { run_id: 'synthetic-broken', document_id: 'synthetic-paper', original_filename: 'example-broken.pdf', package: 'synthetic-broken.tar.gz', kept_count: 2 },
    { run_id: 'synthetic-run-second', document_id: 'synthetic-paper', original_filename: 'example-v2.pdf', package: 'synthetic-run-second.tar.gz', kept_count: 2 },
    { run_id: 'synthetic-empty', document_id: 'synthetic-paper-empty', original_filename: 'example-empty.pdf', package: null, kept_count: 0, empty_reason: 'no_retained_records' },
  ];
  const result = await importRetainedPackage(makeBatchFixture(members, {
    'nested/synthetic-run-first.tar.gz': first.archive('inner/'), 'synthetic-broken.tar.gz': Buffer.from('broken gzip'), 'synthetic-run-second.tar.gz': second.archive(),
  }));
  assert.equal(result.batchId, 'synthetic-batch');
  assert.deepEqual(result.documents.map(document => document.status), ['imported', 'rejected', 'imported', 'empty']);
  assert.equal(result.tendencies.length, 2);
  assert.equal(result.background.length, 2);
  assert.equal(result.tendencies[0].sourceRef.recordId, result.tendencies[1].sourceRef.recordId);
  assert.notEqual(result.tendencies[0].id, result.tendencies[1].id);
  assert.notEqual(result.tendencies[0].sourceRef.fileSha256, result.tendencies[1].sourceRef.fileSha256);
  assert.equal(result.tendencies[0].figures.paired[0].assets[0].archiveMember, 'nested/synthetic-run-first.tar.gz');
  assert.equal(result.tendencies[0].figures.paired[0].assets[0].archivePath, 'inner/figures/synthetic.png');
  assert.ok(result.diagnostics.some(item => item.code === 'invalid_archive' && item.runId === 'synthetic-broken'));
  assert.ok(result.diagnostics.some(item => item.code === 'no_retained_records' && item.runId === 'synthetic-empty'));
  const onlyOne = await importRetainedPackage(first.archive());
  assert.equal(onlyOne.tendencies[0].id, result.tendencies[0].id);
});

test('batch members cannot substitute another run even when all its files parse', async () => {
  const source = makeRetainedFixture();
  const membership = [{ run_id: 'another-run', document_id: 'synthetic-paper', original_filename: 'synthetic.pdf', package: 'another-run.tar.gz', kept_count: 2 }];
  const result = await importRetainedPackage(makeBatchFixture(membership, { 'another-run.tar.gz': source.archive() }));
  assert.equal(result.tendencies.length, 0);
  assert.ok(result.diagnostics.some(item => item.code === 'batch_member_binding_mismatch'));
});

test('wrong delivery mode, bad coverage identity, unscoped review, and bad retention snapshots cannot contribute evidence', async () => {
  const mutations = [
    ['wrong_package_mode', source => { source.manifest.mode = 'candidates'; }],
    ['coverage_binding_invalid', source => { source.coverage.run_id = 'another-run'; }],
    ['retained_reviews_invalid', source => { source.files['reviews.json'] = [{ decision: 'approved' }]; }],
    ['retention_snapshot_mismatch', source => { source.selections[2].status = 'kept'; }],
    ['source_glyph_unchecked', source => { source.manifest.source_glyph_check.status = 'legacy_not_checked'; }],
    ['missing_entry', source => { delete source.files['sample-audit.json']; }],
  ];
  for (const [code, edit] of mutations) {
    const source = makeRetainedFixture();
    edit(source);
    const result = await importRetainedPackage(source.archive());
    assert.deepEqual(result.tendencies, [], code);
    assert.deepEqual(result.background, [], code);
    assert.ok(result.diagnostics.some(item => item.code === code && item.severity === 'error'), code);
  }
});

test('coverage must be a terminal ready snapshot and isolated glyph blocks cannot support delivered records', async () => {
  const source = makeRetainedFixture();
  source.coverage.state = 'extracting';
  source.coverage.result_ready = false;
  source.coverage.task_processing_complete = true;
  source.coverage.task_processing_blockers = [];
  const pending = await importRetainedPackage(source.archive());
  assert.equal(pending.documents[0].coverageStatus, 'pending');
  assert.equal(pending.tendencies[0].provenance.fullRecallClaimed, false);
  source.coverage.source_glyph_quarantined_block_ids = ['primary'];
  const quarantined = await importRetainedPackage(source.archive());
  assert.equal(quarantined.tendencies.length, 0);
  assert.equal(quarantined.background.length, 1);
  assert.ok(quarantined.diagnostics.some(item => item.code === 'fragment_quarantined'));
});

test('invalid gzip, parent-crossing tar paths, duplicate paths, and oversized inventories are rejected in memory', async () => {
  const source = makeRetainedFixture().archive();
  const malformed = [source.subarray(0, source.length - 4), archive({ '../manifest.json': {} }), archive({ 'manifest.json': {}, './manifest.json': {} })];
  for (const input of malformed) {
    const result = await importRetainedPackage(input);
    assert.deepEqual(result.tendencies, []);
    assert.ok(result.diagnostics.some(item => item.code === 'invalid_archive'));
  }
  const many = archive(Object.fromEntries(Array.from({ length: 4097 }, (_, index) => [`sample-${index}`, ''])));
  const bounded = await importRetainedPackage(many);
  assert.ok(bounded.diagnostics.some(item => item.code === 'archive_limit'));
});

test('doctor and user descriptions stand alone with preserved wording, source, conditions and multiple tags', () => {
  const text = '病灶呈椭圆形，边界清楚。无明显坏死，但可能有局灶强化。';
  const doctor = makeManualTendency({ sourceType: 'doctor', text, sourceRef: '合成医生交流记录，条目 2', cancer: '合成病例癌种', modality: 'MRI',
    applicability: '仅用于增强序列', context: '以读片任务标注范围为条件。', fixture: true });
  const user = makeManualTendency({ sourceType: 'user', text, sourceRef: { uri: 'urn:synthetic:submission:1', locator: '合成提交记录，条目 1' }, tags: ['人工分类'], origin: 'example' });
  assert.notEqual(doctor.id, user.id);
  for (const tendency of [doctor, user]) {
    assert.equal(tendency.originalText, text);
    assert.match(tendency.sourceRef.locator, /记录/u);
    assert.ok(tendency.tags.includes('形态') && tendency.tags.includes('边界') && tendency.tags.includes('内部组织特征'));
    assert.equal(tendency.provenance.engineeringOnly, true);
    assert.equal(tendency.approval.text, 'unconfirmed');
  }
  assert.equal(doctor.context.diseaseOrLesion.value, '合成病例癌种');
  assert.equal(doctor.context.modality.value, 'MRI');
  assert.equal(doctor.context.applicability.original_wording, '仅用于增强序列');
  assert.equal(user.context.diseaseOrLesion.status, 'unknown');
  assert.equal(user.context.modality.status, 'unknown');
  assert.equal(user.context.applicability.status, 'unknown');
  assert.equal(user.sourceRef.uri, 'urn:synthetic:submission:1');
  assert.ok(user.tags.includes('人工分类'));
  assert.notEqual(user.id, makeManualTendency({ sourceType: 'user', text, sourceRef: user.sourceRef, modality: 'CT' }).id);
  assert.throws(() => makeManualTendency({ sourceType: 'doctor', text }), /出处/u);
});

test('explicit case-location changes are editable suggestions and relational, negated, directional or conditional cases ask for clarification', () => {
  const make = text => makeManualTendency({ sourceType: 'user', text, sourceRef: '合成 位置规则测试', fixture: true });
  const possible = make('本例右肺上叶结节边缘呈分叶状');
  assert.equal(possible.locationSuggestion.suggestedText, '结节边缘呈分叶状');
  assert.equal(possible.locationSuggestion.applied, false);
  for (const text of ['本例右肺上叶结节紧邻胸膜', '本例右肺上叶结节可能呈椭圆形', '本例右肺上叶结节未见明显强化',
    '本例右肺上叶结节仅在延迟期显示不均匀强化', '本例右肺上叶结节朝头侧伸展，边界清楚']) {
    const description = make(text);
    assert.equal(description.originalText, text);
    assert.equal(description.locationSuggestion.status, 'clarification_required', text);
    assert.equal(description.locationSuggestion.suggestedText, null, text);
  }
  assert.equal(make('右肺上叶结节呈分叶状').locationSuggestion, null);
});
