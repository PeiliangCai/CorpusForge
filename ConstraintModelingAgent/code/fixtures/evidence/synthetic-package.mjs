// Synthetic engineering data. These statements, source identifiers and review events are fictional.
import { createHash } from 'node:crypto';
import { gzipSync } from 'node:zlib';

const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const digest = value => sha(JSON.stringify(value));
const timestamp = '2026-01-02T00:00:00.000Z';
const pos = 'whole_textline_not_exact_glyph';
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/BAAAAABJRU5ErkJggg==', 'base64');

function fragment(text, version, block, page = 1, start = 2) {
  return { block_id: block, text_version: version, start, end: start + Array.from(text).length, exact_quote: text, occurrence: 0, physical_page: page,
    bbox: [10, 10, 30, 20], location_precision: pos };
}

export function archive(files, wrapper = '') {
  const chunks = [];
  for (const [path, input] of Object.entries(files)) {
    const bytes = Buffer.isBuffer(input) ? input : Buffer.from(typeof input === 'string' ? input : JSON.stringify(input));
    const header = Buffer.alloc(512);
    header.write(`./${wrapper}${path}`);
    header.write('0000644\0', 100);
    header.write(`${bytes.length.toString(8).padStart(11, '0')}\0`, 124);
    header.write('00000000000\0', 136);
    header.write('        ', 148);
    header[156] = 48;
    header.write('ustar  \0', 257);
    const sum = header.reduce((total, byte) => total + byte, 0);
    header.write(`${sum.toString(8).padStart(6, '0')}\0 `, 148);
    chunks.push(header, bytes, Buffer.alloc((512 - bytes.length % 512) % 512));
  }
  return gzipSync(Buffer.concat([...chunks, Buffer.alloc(1024)]));
}

export function makeRetainedFixture({ documentId = 'synthetic-paper', runId = 'synthetic-run', textVersion = 'synthetic-text-v1',
  sourceVersion = 'synthetic-pdf-edition-v1', fixture = true, controlledFixture = true, origin = 'controlled_fixture', historical = false,
  staleReview = false, figure = true, sourceKind = fixture ? 'synthetic' : 'retained_public_pdf' } = {}) {
  const fileSha = digest([documentId, sourceVersion]);
  const glyph = { status: fixture ? 'engineering_fixture' : 'checked_no_detected_gaps', detects_all_font_encoding_errors: false, source_page_review_still_required: true };
  const primaryId = 'synthetic-description';
  const backgroundId = 'synthetic-background';
  const figures = figure ? [{ figure_id: 'fig-synthetic', figure_number: '1', caption_segments: [fragment('图 1 合成图片。', textVersion, 'caption', 2)],
    panel_labels: [], native_picture_ids: [], regions: [{ asset_id: 'synthetic-png', path: 'original/synthetic.png', sha256: sha(png), mime_type: 'image/png',
      physical_page: 2, bbox: [4, 4, 66, 75], width_px: 1, height_px: 1, source_pdf_sha256: fileSha, visual_modification: 'none' }],
    verification: { status: 'whole_figure_checked', method: 'source_page_visual_check', actor: 'synthetic-reviewer', checked_at: timestamp,
      all_panels_included: true, caption_figure_identity_checked: true, human_approved: false } }] : [];
  const original = [fragment('本例右肺上叶结节边缘呈分叶状。', textVersion, 'primary', 1)];
  const background = [fragment('仅在增强期，', textVersion, 'background-a', 1), fragment('示例𠮷征象也可能不可见。', textVersion, 'background-b', 2)];
  const context = [fragment('合成的研究背景及扫描条件。', textVersion, 'context', 1)];
  const selections = [primaryId, backgroundId, 'synthetic-excluded'].map((id, index) => ({ record_id: id, record_version: 2, status: index === 2 ? 'excluded' : 'kept',
    revision: index === 2 ? 1 : 0, origin: index === 2 ? 'user' : 'default', decision_record_version: 2 }));
  function buildRecord(recordId, segments, index) {
    const selected = selections[index];
    const backgroundRole = index === 1;
    const actor = historical && !backgroundRole ? 'human' : 'automatic';
    const reviewStatus = actor === 'human' ? 'approved' : 'pending';
    const association = {
      status: !backgroundRole && figure ? 'paired' : 'no_explicit_reference', figure_ids: !backgroundRole && figure ? ['fig-synthetic'] : [],
      proposed_figure_ids: !backgroundRole && figure ? ['fig-synthetic'] : [], exact_markers: [], reasons: [], no_figure_claimed: false, human_approved: false,
    };
    const positions = segments.map(({ block_id, physical_page, bbox, location_precision }) => ({ block_id, physical_page, bbox, location_precision }));
    const joiner = segments.length > 1 ? '\n' : '';
    const source = {
      record_id: recordId, document_id: documentId, article_family_id: 'synthetic-family',
      bibliographic_identity: { title: '合成医学影像测试页', doi: null, pmid: null, identity_status: fixture ? 'synthetic' : 'unverified' },
      source_version: { file_sha256: fileSha, version: sourceVersion, source_kind: sourceKind, obtained_at: timestamp }, document_access: 'full_text',
      source_location: { kind: 'pdf_textline', ...positions[0], locations: positions }, text_version: textVersion,
      original_quote: segments.map(part => part.exact_quote).join(joiner), quote_span: { unit: 'unicode_code_point', interval: '[start,end)',
        segments, display_joiner: joiner, quote_kind: segments.length > 1 ? 'display_composite_of_source_segments' : 'single_source_segment', contiguous_source_quote: segments.length === 1 },
      context: { before: '', after: '', status: backgroundRole ? 'needs_context' : 'provided', fragments: context, source_attribution: { origin: 'unclear', cited_references: [], evidence: [] },
        structure_references: [], article_scope_status: 'within_provided_scope' },
      disease_or_lesion: { value: null, status: 'unknown', evidence: [] }, modality: { value: 'CT', status: 'source_observed', evidence: context }, sequence_or_phase: null,
      feature_category: index ? '内部组织特征' : '形态', assertion: { value: index ? 'uncertain' : 'affirmed', original_wording: index ? '可能不可见' : '', evidence: index ? [segments[1]] : [] },
      applicability: { status: index ? 'specified' : 'unknown', original_wording: index ? '仅在增强期' : '', evidence: index ? [segments[0]] : [] }, numeric_expressions: [],
      extraction_trace: { task_id: 'synthetic-task', run_id: runId, fixture, evidence_kind: fixture ? 'engineering_fixture' : 'real_paper', scope: { scope_version: '1' },
        source_binding: { task_id: 'synthetic-task', run_id: runId, document_id: documentId, file_sha256: fileSha, source_version: sourceVersion, text_version: textVersion } },
      review_status: reviewStatus, review_events: actor === 'human' ? [{ action: 'approve', actor: 'fictional-actor', reason: 'synthetic status exercise', timestamp,
        version: staleReview ? 1 : 2 }] : [], handoff_status: actor === 'human' ? 'approved_for_T2' : 'candidate_only',
    };
    const content = { record_id: recordId, record_version: 2, run_id: runId, document_id: documentId,
      original_fragments: segments, context_fragments: context, source_record_sha256: digest(source) };
    const base = { ...content, text_fingerprint: digest(content), figure_association: association, review_status: reviewStatus,
      ...(backgroundRole ? { primary_assessment: { policy_version: 'model-primary-assessment-1', value: 'context_only_suggested', status: 'reviewed_unapproved',
        model_id: 'synthetic', record_version: 2, source_record_sha256: content.source_record_sha256, record_actor: actor,
        effective_role: 'background_suggestion', human_approved: false } } : {}) };
    const delivered = { ...base, delivery_fingerprint: digest({ ...base, figure_content: !backgroundRole && figure ? figures : [] }),
      export_review_status: 'retained_unconfirmed', retention_selection: { ...selected }, medical_quality_approved: false,
      human_confirmation: null, legacy_text_review_events: [] };
    return { delivered, envelope: { record: source, version: 2, actor, status: 'active' }, annotation: { record_id: recordId, record_version: 2, labels: {}, deleted: false, reviewer: '', reason: '' } };
  }
  const records = [buildRecord(primaryId, original, 0), buildRecord(backgroundId, background, 1)];
  const manifest = { schema_version: 'verbatim-figure-export-1', mode: 'retained', document_id: documentId, run_id: runId, text_version: textVersion, file_sha256: fileSha,
    source_ir_sha256: digest([fileSha, textVersion]), figure_catalog_sha256: figure ? digest(figures) : null, origin, fixture, controlled_fixture: controlledFixture,
    record_level_human_confirmation: false, retained_records_are_medically_unconfirmed: true, medical_quality_approved: false, approved_by_model: false, full_recall_claimed: false,
    retention_selection_schema: 'workbench-retention-snapshot-1', retention_snapshot: 'retention.json', selection_at: timestamp, selection_run_event_seq: 3,
    current_record_count: 3, excluded_record_count: 1, record_count: 2, primary_candidate_count: 1, background_suggestion_count: 1, source_glyph_check: glyph,
    assets: figure ? [{ asset_id: 'synthetic-png', source_path: 'original/synthetic.png', package_path: 'figures/synthetic.png', sha256: sha(png) }] : [] };
  const coverage = { run_id: runId, state: 'partial', result_ready: true, controlled_fixture: controlledFixture, medical_quality_approved: false, automatic_resume: false,
    task_processing_complete: false, task_processing_blockers: ['summary_incomplete'], physical_pages: 2 };
  const delivery = { schema_version: 'verbatim-figure-delivery-1', document_id: documentId, text_version: textVersion, file_sha256: fileSha, fixture,
    records: [records[0].delivered], background_records: [records[1].delivered], figures, source_glyph_check: glyph, scope_snapshots: [{ scope_version: '1' }],
    medical_quality_approved: false, full_recall_claimed: false };
  const files = { 'manifest.json': manifest, 'coverage.json': coverage, 'delivery.json': delivery, 'records.csv': 'synthetic test: JSONL is authoritative\n',
    'background-records.csv': 'synthetic test: JSONL is authoritative\n', 'reviews.json': [],
    'retention.json': { schema_version: 'workbench-retention-snapshot-1', selected_at: timestamp, run_event_seq: 3, records: selections },
    'human-annotations.json': records.map(record => record.annotation),
    'sample-audit.json': { schema_version: 'output-sample-report-1', output_count: 2, verified_scope: { document_id: documentId, text_version: textVersion, file_sha256: fileSha,
      full_document_recall_measured: false } }, ...(figure ? { 'figures/synthetic.png': png } : {}),
  };
  return { files, manifest, coverage, records, selections, archive(wrapper = '', overrides = {}) {
    return archive({ ...files, 'records.jsonl': JSON.stringify(records[0].delivered) + '\n',
      'background-records.jsonl': JSON.stringify(records[1].delivered) + '\n',
      'source-record-versions.jsonl': records.map(record => JSON.stringify(record.envelope)).join('\n') + '\n', ...overrides }, wrapper);
  } };
}

export function makeBatchFixture(members, extraFiles = {}) {
  const manifest = { schema_version: 't1-batch-export-1', batch_id: 'synthetic-batch', task_title: '合成批量归档', selection: 'all_members_retained_results',
    source_isolation: 'each_member_owns_its_original_pages_figures_and_versions', members, medical_quality_approved: false };
  return archive({ ...extraFiles, 'manifest.json': manifest });
}
