import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { EvidenceInputError, makeArchiveBudget, manifestPath, openArchive, safeArchivePath, utf8 } from './evidence-archive.mjs';
import { dateString, hashString, literatureTendency, nonnegativeInteger, positiveInteger, requireEvidence } from './evidence-record.mjs';
import { digest, nonempty, object } from './evidence-tendency.mjs';

export { makeManualTendency } from './evidence-tendency.mjs';

const TERMINAL_STATES = new Set(['completed', 'partial', 'failed', 'cancelled', 'interrupted']);
const REAL_ORIGINS = new Set(['workbench_run', 'historical_compatibility_replay']);
const GLYPH_STATES = new Set(['engineering_fixture', 'checked_with_gaps', 'checked_no_detected_gaps']);
const SELECTION_SCHEMA = 'workbench-retention-snapshot-1';
const MAX_DATA_FILE_BYTES = 48 * 1024 * 1024;
const MAX_RECORDS_PER_DOCUMENT = 20_000;
const MAX_JSON_DEPTH = 64;

function textEntry(entries, path) {
  const bytes = entries.get(path);
  requireEvidence(bytes, 'missing_entry', `归档缺少 ${path}。`, path);
  requireEvidence(bytes.length <= MAX_DATA_FILE_BYTES, 'entry_limit', `归档成员 ${path} 超出读取上限。`, path);
  return utf8(bytes, path);
}

function checkJsonDepth(value, path, depth = 0) {
  if (value === null || typeof value !== 'object') return;
  requireEvidence(depth < MAX_JSON_DEPTH, 'entry_limit', `归档成员 ${path} 的 JSON 嵌套过深。`, path);
  if (Array.isArray(value)) {
    for (const item of value) checkJsonDepth(item, path, depth + 1);
    return;
  }
  for (const key of Object.keys(value)) checkJsonDepth(value[key], path, depth + 1);
}

function parseJson(text, path) {
  const value = JSON.parse(text);
  checkJsonDepth(value, path);
  return value;
}

function readJson(entries, path) {
  const text = textEntry(entries, path);
  try {
    return parseJson(text, path);
  } catch (error) {
    if (error instanceof EvidenceInputError) throw error;
    throw new EvidenceInputError('invalid_json', `归档成员 ${path} 不是有效 JSON。`, path);
  }
}

function readJsonLines(entries, path, report) {
  const lines = textEntry(entries, path).split('\n', MAX_RECORDS_PER_DOCUMENT + 2);
  requireEvidence(lines.length <= MAX_RECORDS_PER_DOCUMENT + 1, 'entry_limit', `归档成员 ${path} 的记录数超出读取上限。`, path);
  const rows = [];
  for (const [index, line] of lines.entries()) {
    if (!line.trim()) continue;
    try {
      rows.push(parseJson(line, path));
    } catch (error) {
      const limited = error instanceof EvidenceInputError;
      report('error', limited ? error.code : 'invalid_jsonl_record', limited ? error.message : 'JSONL 行无法读取。', { entry: path, line: index + 1 });
    }
  }
  return rows;
}

function prefixFor(entry) {
  return entry.slice(0, -'manifest.json'.length);
}

function documentInfo(manifest, expected, archiveMember, packageSha256) {
  requireEvidence(object(manifest) && manifest.schema_version === 'verbatim-figure-export-1' && manifest.mode === 'retained',
    'wrong_package_mode', '此处只接收 T1 的 retained_package 保留结果。', 'manifest.json');
  requireEvidence(nonempty(manifest.document_id) && nonempty(manifest.run_id) && nonempty(manifest.text_version) && hashString(manifest.file_sha256) &&
    hashString(manifest.source_ir_sha256) && (manifest.figure_catalog_sha256 === null || hashString(manifest.figure_catalog_sha256)) &&
    nonempty(manifest.origin) && typeof manifest.fixture === 'boolean' && typeof manifest.controlled_fixture === 'boolean',
  'manifest_binding_invalid', '清单缺少论文、运行、来源版本、摘要或归档来源标记。', 'manifest.json');
  requireEvidence(manifest.record_level_human_confirmation === false && manifest.retained_records_are_medically_unconfirmed === true &&
    manifest.medical_quality_approved === false && manifest.full_recall_claimed === false && manifest.approved_by_model === false &&
    manifest.retention_selection_schema === SELECTION_SCHEMA && manifest.retention_snapshot === 'retention.json' &&
    dateString(manifest.selection_at) && nonnegativeInteger(manifest.selection_run_event_seq) && positiveInteger(manifest.record_count) &&
    nonnegativeInteger(manifest.excluded_record_count) && manifest.current_record_count === manifest.record_count + manifest.excluded_record_count,
  'manifest_selection_invalid', '归档清单的保留记录数、选择快照或未确认状态无效。', 'manifest.json');
  if (expected) requireEvidence(expected.run_id === manifest.run_id && expected.document_id === manifest.document_id && expected.kept_count === manifest.record_count,
    'batch_member_binding_mismatch', '该论文归档的运行、论文标识或保留条数与批量总清单不符。', 'manifest.json');
  const glyph = manifest.source_glyph_check;
  requireEvidence(object(glyph) && GLYPH_STATES.has(glyph.status) && glyph.detects_all_font_encoding_errors === false &&
    typeof glyph.source_page_review_still_required === 'boolean', 'source_glyph_unchecked', '归档缺少 T1 要求的来源字形检查。', 'manifest.json');
  return {
    documentId: manifest.document_id, runId: manifest.run_id, textVersion: manifest.text_version,
    fileSha256: manifest.file_sha256, sourceIrSha256: manifest.source_ir_sha256, figureCatalogSha256: manifest.figure_catalog_sha256,
    origin: manifest.origin, fixture: manifest.fixture, controlledFixture: manifest.controlled_fixture,
    engineeringOnly: manifest.fixture || manifest.controlled_fixture || glyph.status === 'engineering_fixture' || !REAL_ORIGINS.has(manifest.origin),
    sourceGlyphCheck: glyph, selectedAt: manifest.selection_at, selectionRunEventSeq: manifest.selection_run_event_seq,
    currentRecordCount: manifest.current_record_count, selectedRecordCount: manifest.record_count, excludedRecordCount: manifest.excluded_record_count,
    fullRecallClaimed: false, medicalQualityApproved: false, originalFilename: expected?.original_filename ?? null, archiveMember, packageSha256,
  };
}

function readCoverage(coverage, document, report) {
  requireEvidence(object(coverage) && coverage.run_id === document.runId && nonempty(coverage.state) && typeof coverage.result_ready === 'boolean' &&
    coverage.controlled_fixture === document.controlledFixture && coverage.medical_quality_approved === false && coverage.automatic_resume === false &&
    (coverage.physical_pages === undefined || positiveInteger(coverage.physical_pages)) &&
    (coverage.task_processing_complete === undefined || typeof coverage.task_processing_complete === 'boolean'),
  'coverage_binding_invalid', '覆盖快照无法与清单中的运行与状态绑定。', 'coverage.json');
  const final = coverage.result_ready && TERMINAL_STATES.has(coverage.state);
  if (!final) report('warning', 'coverage_not_final', 'T1 覆盖范围仍处于运行中或尚未最终保存。', { entry: 'coverage.json' });
  const blockers = coverage.task_processing_blockers;
  requireEvidence(blockers === undefined || Array.isArray(blockers) && blockers.every(nonempty), 'coverage_binding_invalid', '覆盖阻塞项结构无效。', 'coverage.json');
  const complete = ['completed', 'partial'].includes(coverage.state) && coverage.task_processing_complete === true && !blockers?.length &&
    coverage.selected_source_block_processing_complete !== false && coverage.whole_document_summary_complete !== false && coverage.delivery_validation_status !== 'rejected';
  let coverageStatus = 'pending';
  if (final) {
    coverageStatus = complete ? 'complete' : (coverage.task_processing_complete === undefined ? 'unknown' : 'incomplete');
    if (!complete) report('warning', 'coverage_incomplete', 'T1 最终快照未提供完整的任务范围处理依据。', { entry: 'coverage.json' });
  }
  const quarantinedBlocks = new Set();
  for (const ids of [coverage.source_glyph_quarantined_block_ids, coverage.quarantined_source_block_ids]) {
    requireEvidence(ids === undefined || Array.isArray(ids) && ids.every(nonempty), 'coverage_binding_invalid', '覆盖快照中的隔离位置无效。', 'coverage.json');
    for (const id of ids ?? []) quarantinedBlocks.add(id);
  }
  if (document.sourceGlyphCheck.status === 'checked_with_gaps' || quarantinedBlocks.size) {
    report('warning', 'source_glyph_gaps', 'T1 报告来源字形缺口，保留可定位的记录及其覆盖说明。', { entry: 'coverage.json' });
  }
  return { coverageStatus, final, quarantinedBlocks };
}

function glyphAudit(read, manifest, document) {
  const ranges = new Map();
  if (manifest.source_glyph_audit === undefined) return ranges;
  requireEvidence(manifest.source_glyph_audit === 'source-glyph-audit.json', 'source_glyph_audit_invalid', '来源字形审计归档位置无效。');
  const audit = read(manifest.source_glyph_audit);
  requireEvidence(object(audit) && audit.schema_version === 'source-font-glyph-audit-1' && audit.document_id === document.documentId &&
    audit.file_sha256 === document.fileSha256 && audit.historical_text_version === document.textVersion && audit.original_ir_rewritten === false &&
    Array.isArray(audit.uncertain_source_spans), 'source_glyph_audit_invalid', '来源字形审计与论文或文字版本不一致。', manifest.source_glyph_audit);
  for (const span of audit.uncertain_source_spans) {
    requireEvidence(object(span) && nonempty(span.block_id) && nonnegativeInteger(span.start) && positiveInteger(span.end) && span.end > span.start,
      'source_glyph_audit_invalid', '来源字形审计中的范围无效。', manifest.source_glyph_audit);
    const positions = ranges.get(span.block_id) ?? [];
    positions.push(span);
    ranges.set(span.block_id, positions);
  }
  return ranges;
}

function readSelection(snapshot, document) {
  requireEvidence(object(snapshot) && snapshot.schema_version === SELECTION_SCHEMA && snapshot.selected_at === document.selectedAt &&
    snapshot.run_event_seq === document.selectionRunEventSeq && Array.isArray(snapshot.records) &&
    snapshot.records.length === document.currentRecordCount && snapshot.records.length <= MAX_RECORDS_PER_DOCUMENT,
  'retention_snapshot_mismatch', '保留快照与清单的选择版本或条数不一致。', 'retention.json');
  const records = new Map();
  let kept = 0;
  for (const record of snapshot.records) {
    requireEvidence(object(record) && nonempty(record.record_id) && positiveInteger(record.record_version) && ['kept', 'excluded'].includes(record.status) &&
      nonnegativeInteger(record.revision) && ['default', 'user', 'legacy_review'].includes(record.origin) && positiveInteger(record.decision_record_version) &&
      record.decision_record_version <= record.record_version && !records.has(record.record_id),
    'retention_snapshot_mismatch', '保留快照存在重复记录或无效的当前版本、取舍或修订版本。', 'retention.json');
    records.set(record.record_id, record);
    if (record.status === 'kept') kept++;
  }
  requireEvidence(kept === document.selectedRecordCount, 'retention_snapshot_mismatch', '保留快照的实际保留条数与清单不符。', 'retention.json');
  return records;
}

function readDelivery(delivery, document) {
  requireEvidence(object(delivery) && delivery.schema_version === 'verbatim-figure-delivery-1' && delivery.document_id === document.documentId &&
    delivery.file_sha256 === document.fileSha256 && delivery.text_version === document.textVersion && delivery.fixture === document.fixture &&
    delivery.medical_quality_approved === false && delivery.full_recall_claimed === false && Array.isArray(delivery.records) &&
    (delivery.background_records === undefined || Array.isArray(delivery.background_records)) && Array.isArray(delivery.figures) &&
    Array.isArray(delivery.scope_snapshots) && delivery.scope_snapshots.length > 0 && delivery.scope_snapshots.every(object) &&
    isDeepStrictEqual(delivery.source_glyph_check, document.sourceGlyphCheck), 'delivery_binding_invalid', '投递快照与清单所绑定的论文、字形或确认状态不一致。', 'delivery.json');
}

function shownRows(primary, background) {
  return [...primary.map(record => ({ record, role: 'primary_candidate' })), ...background.map(record => ({ record, role: 'background_suggestion' }))];
}

function selectionIndex(rows, identify, selection, entry, report) {
  const valid = new Map();
  const duplicates = new Set();
  for (const row of rows) {
    const recordId = identify(row);
    if (!nonempty(recordId)) {
      report('error', 'record_identity_missing', '记录缺少来源标识。', { entry });
    } else if (selection.get(recordId)?.status !== 'kept') {
      const excluded = selection.get(recordId)?.status === 'excluded';
      report('error', excluded ? 'excluded_record_in_output' : 'unexpected_record_in_output',
        excluded ? '归档包含已排除的记录。' : '归档包含保留快照中不存在的记录。', { entry, recordId });
    } else if (valid.has(recordId) || duplicates.has(recordId)) {
      if (!duplicates.has(recordId)) report('error', 'duplicate_record', '记录在同一论文归档内重复。', { entry, recordId });
      valid.delete(recordId);
      duplicates.add(recordId);
    } else {
      valid.set(recordId, row);
    }
  }
  return valid;
}

function figureMetadata(figures, assetList, report) {
  const figureIndex = new Map();
  const assets = new Map();
  const badFigures = new Set();
  const assetPaths = new Map();
  requireEvidence(Array.isArray(assetList), 'asset_manifest_invalid', '图像资产清单缺失。', 'manifest.json');
  for (const figure of figures) {
    const id = figure?.figure_id;
    if (!nonempty(id) || figureIndex.has(id) || badFigures.has(id)) {
      report('warning', 'figure_identity_invalid', '整图标识缺失或重复。', { entry: 'delivery.json' });
      figureIndex.delete(id);
      badFigures.add(id);
    } else {
      figureIndex.set(id, figure);
    }
  }
  const badAssets = new Set();
  for (const asset of assetList) {
    const id = asset?.asset_id;
    const path = asset?.package_path;
    const validPath = safeArchivePath(path) === path && /^(?:figures|review-materials|assets)\/.+\.png$/u.test(path);
    if (!nonempty(id) || !validPath || !hashString(asset.sha256) || !nonempty(asset.source_path) || assets.has(id) || badAssets.has(id) || assetPaths.has(path)) {
      report('warning', 'figure_asset_manifest_invalid', '整图资产清单中的标识、归档位置或摘要无效。', { entry: 'manifest.json' });
      assets.delete(id);
      badAssets.add(id);
      if (assetPaths.has(path)) {
        const previousId = assetPaths.get(path);
        assets.delete(previousId);
        badAssets.add(previousId);
      }
    } else {
      assets.set(id, asset);
      assetPaths.set(path, id);
    }
  }
  return { figureIndex, assets };
}

function importDocument(entries, manifestEntry, manifest, bytes, result, expected, archiveMember = null) {
  const document = documentInfo(manifest, expected, archiveMember, createHash('sha256').update(bytes).digest('hex'));
  const prefix = prefixFor(manifestEntry);
  const read = name => readJson(entries, prefix + name);
  const diagnosticStart = result.diagnostics.length;
  const report = (severity, code, message, details = {}) => result.diagnostics.push({ severity, code, message, runId: document.runId,
    documentId: document.documentId, ...(archiveMember ? { archiveMember } : {}), ...details });
  const coverage = read('coverage.json');
  const { coverageStatus, final, quarantinedBlocks } = readCoverage(coverage, document, report);
  const selection = readSelection(read('retention.json'), document);
  const reviews = read('reviews.json');
  requireEvidence(Array.isArray(reviews) && reviews.length === 0, 'retained_reviews_invalid', '保留包的 reviews.json 必须为空，原始历史审核保存在来源版本。', 'reviews.json');
  const delivery = read('delivery.json');
  readDelivery(delivery, document);
  const glyphRanges = glyphAudit(read, manifest, document);
  document.coverageStatus = coverageStatus;
  document.archivePrefix = prefix;
  const scopeHashes = new Set(delivery.scope_snapshots.map(digest));
  const recordDocument = { ...document, quarantinedBlocks, glyphRanges, physicalPages: coverage.physical_pages, scopeHashes };
  if (document.engineeringOnly) report('warning', 'engineering_evidence_only', '该归档的来源属于受控测试、样例或未识别的来源类型。', { entry: 'manifest.json' });
  requireEvidence(entries.has(prefix + 'records.csv'), 'missing_entry', '归档缺少 records.csv。', 'records.csv');
  const sample = read('sample-audit.json');
  requireEvidence(object(sample) && sample.schema_version === 'output-sample-report-1' && sample.output_count === document.selectedRecordCount &&
    sample.verified_scope?.document_id === document.documentId && sample.verified_scope?.file_sha256 === document.fileSha256 &&
    sample.verified_scope?.text_version === document.textVersion && sample.verified_scope?.full_document_recall_measured === false,
  'sample_audit_invalid', '抽样材料与当前论文、文字版本或保留条数不一致。', 'sample-audit.json');
  const mirrorBackground = delivery.background_records ?? [];
  const primary = readJsonLines(entries, prefix + 'records.jsonl', report);
  const background = entries.has(prefix + 'background-records.jsonl') ? readJsonLines(entries, prefix + 'background-records.jsonl', report) : [];
  if (delivery.background_records !== undefined || entries.has(prefix + 'background-records.jsonl') || entries.has(prefix + 'background-records.csv')) {
    requireEvidence(delivery.background_records !== undefined && entries.has(prefix + 'background-records.jsonl') && entries.has(prefix + 'background-records.csv'),
      'background_files_mismatch', '背景证据的 JSONL、CSV 与投递快照需分别一致列出。', 'background-records.jsonl');
  }
  if (primary.length + background.length !== document.selectedRecordCount || primary.length !== delivery.records.length || background.length !== mirrorBackground.length ||
    (manifest.primary_candidate_count !== undefined && manifest.primary_candidate_count !== primary.length) ||
    (manifest.background_suggestion_count !== undefined && manifest.background_suggestion_count !== background.length)) {
    report('error', 'delivery_counts_mismatch', '主目标或背景条数与保留清单或投递快照不一致。', { entry: 'records.jsonl' });
  }
  const rows = selectionIndex(shownRows(primary, background), row => row.record?.record_id, selection, 'records.jsonl', report);
  const mirror = selectionIndex(shownRows(delivery.records, mirrorBackground), row => row.record?.record_id, selection, 'delivery.json', report);
  const envelopes = selectionIndex(readJsonLines(entries, prefix + 'source-record-versions.jsonl', report), row => row?.record?.record_id,
    selection, 'source-record-versions.jsonl', report);
  const annotations = read('human-annotations.json');
  requireEvidence(Array.isArray(annotations), 'annotation_mismatch', '人工标注附表必须是数组。', 'human-annotations.json');
  const annotationIndex = selectionIndex(annotations, row => row?.record_id, selection, 'human-annotations.json', report);
  const { figureIndex, assets } = figureMetadata(delivery.figures, manifest.assets, report);
  let imported = 0;
  for (const selected of selection.values()) {
    if (selected.status !== 'kept') continue;
    const recordId = selected.record_id;
    try {
      const row = rows.get(recordId);
      requireEvidence(row && isDeepStrictEqual(row, mirror.get(recordId)), 'delivery_record_mismatch', '当前保留记录的权威 JSONL 数据缺失或与投递快照不一致。', 'records.jsonl');
      const warn = (code, message, entry) => report('warning', code, message, { recordId, ...(entry ? { entry } : {}) });
      const tendency = literatureTendency({ record: row.record, envelope: envelopes.get(recordId), annotation: annotationIndex.get(recordId), selection: selected,
        role: row.role, document: recordDocument, figureList: delivery.figures, figureIndex, assets, readAsset: name => entries.get(prefix + name), warn });
      (row.role === 'primary_candidate' ? result.tendencies : result.background).push(tendency);
      imported++;
    } catch (error) {
      if (!(error instanceof EvidenceInputError)) throw error;
      report('error', error.code, error.message, { recordId, ...(error.entry ? { entry: error.entry } : {}) });
    }
  }
  const damaged = result.diagnostics.slice(diagnosticStart).some(item => item.severity === 'error');
  result.documents.push({ ...document, coverage, final, status: damaged ? (imported ? 'partial' : 'rejected') : 'imported', importedCount: imported,
    quarantinedBlockCount: quarantinedBlocks.size, rejectedCount: document.selectedRecordCount - imported, scopeSnapshots: delivery.scope_snapshots });
}

function reportError(result, error, extra = {}) {
  if (!(error instanceof EvidenceInputError)) throw error;
  result.diagnostics.push({ severity: 'error', code: error.code, message: error.message, ...(error.entry ? { entry: error.entry } : {}), ...extra });
}

async function importBatch(entries, manifestEntry, manifest, budget, result) {
  requireEvidence(nonempty(manifest.batch_id) && manifest.selection === 'all_members_retained_results' &&
    manifest.source_isolation === 'each_member_owns_its_original_pages_figures_and_versions' && manifest.medical_quality_approved === false &&
    Array.isArray(manifest.members) && manifest.members.length > 0 && manifest.members.length <= 4096,
  'batch_manifest_invalid', '批量归档的成员清单、来源隔离或选择类型无效。', manifestEntry);
  result.batchId = manifest.batch_id;
  const prefix = prefixFor(manifestEntry);
  const runs = new Map();
  for (const member of manifest.members) {
    if (nonempty(member?.run_id)) runs.set(member.run_id, (runs.get(member.run_id) ?? 0) + 1);
  }
  for (const member of manifest.members) {
    const runId = member?.run_id;
    const documentId = member?.document_id;
    const archiveMember = safeArchivePath(member?.package);
    const details = { ...(nonempty(runId) ? { runId } : {}), ...(nonempty(documentId) ? { documentId } : {}), ...(archiveMember ? { archiveMember } : {}) };
    try {
      requireEvidence(object(member) && nonempty(runId) && runs.get(runId) === 1 && nonempty(documentId) && nonempty(member.original_filename) &&
        nonnegativeInteger(member.kept_count) && member.kept_count <= MAX_RECORDS_PER_DOCUMENT,
      'batch_member_invalid', '批量成员的论文、文件名、运行或条数缺失、无效或重复。');
      if (!member.kept_count) {
        requireEvidence(member.package === null && member.empty_reason === 'no_retained_records', 'batch_member_invalid', '空成员需注明 T1 未产生保留结果。');
        result.documents.push({ ...details, originalFilename: member.original_filename, status: 'empty', emptyReason: member.empty_reason, importedCount: 0 });
        result.diagnostics.push({ ...details, severity: 'info', code: 'no_retained_records', message: '此论文没有保留的记录。' });
        continue;
      }
      requireEvidence(archiveMember && archiveMember.split('/').at(-1) === `${runId}.tar.gz`,
        'batch_member_invalid', '批量成员的保留归档路径不安全或与运行标识不一致。');
      const path = prefix + archiveMember;
      const bytes = entries.get(path);
      requireEvidence(bytes, 'batch_member_missing', '批量总清单所列的成员归档缺失。', path);
      const inner = await openArchive(bytes, budget);
      const innerManifest = manifestPath(inner);
      importDocument(inner, innerManifest, readJson(inner, innerManifest), bytes, result, member, path);
    } catch (error) {
      reportError(result, error, details);
      result.documents.push({ ...details, originalFilename: member?.original_filename ?? null, status: 'rejected', importedCount: 0,
        rejectedCount: positiveInteger(member?.kept_count) ? member.kept_count : null });
    }
  }
}

export async function importRetainedPackage(bytes) {
  const result = { tendencies: [], background: [], diagnostics: [], documents: [], batchId: null };
  const budget = makeArchiveBudget();
  let manifest;
  try {
    const entries = await openArchive(bytes, budget);
    const entry = manifestPath(entries);
    manifest = readJson(entries, entry);
    if (manifest?.schema_version === 't1-batch-export-1') await importBatch(entries, entry, manifest, budget, result);
    else importDocument(entries, entry, manifest, bytes, result);
  } catch (error) {
    const scoped = manifest?.schema_version === 'verbatim-figure-export-1' && manifest.mode === 'retained' && nonempty(manifest.document_id) && nonempty(manifest.run_id);
    const details = scoped ? { documentId: manifest.document_id, runId: manifest.run_id } : {};
    reportError(result, error, details);
    if (scoped) result.documents.push({ ...details, status: 'rejected', importedCount: 0, rejectedCount: positiveInteger(manifest.record_count) ? manifest.record_count : null });
  }
  return result;
}
