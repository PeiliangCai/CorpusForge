import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { EvidenceInputError } from './evidence-archive.mjs';
import { digest, hasEngineeringMarker, nonempty, object, SHA256, suggestLocation, tendencyTags } from './evidence-tendency.mjs';

export const positiveInteger = value => Number.isSafeInteger(value) && value > 0;
export const nonnegativeInteger = value => Number.isSafeInteger(value) && value >= 0;
export const hashString = value => typeof value === 'string' && SHA256.test(value);
export const dateString = value => nonempty(value) && Number.isFinite(Date.parse(value));

export function requireEvidence(condition, code, message, entry) {
  if (!condition) throw new EvidenceInputError(code, message, entry);
}

function geometry(box) {
  return Array.isArray(box) && box.length === 4 && box.every(Number.isFinite) && box[0] <= box[2] && box[1] <= box[3];
}

function validFragment(fragment, textVersion) {
  return object(fragment) && nonempty(fragment.block_id) && fragment.text_version === textVersion &&
    nonnegativeInteger(fragment.start) && positiveInteger(fragment.end) && fragment.end > fragment.start &&
    typeof fragment.exact_quote === 'string' && Array.from(fragment.exact_quote).length === fragment.end - fragment.start &&
    nonnegativeInteger(fragment.occurrence) && positiveInteger(fragment.physical_page) && geometry(fragment.bbox) &&
    fragment.location_precision === 'whole_textline_not_exact_glyph';
}

function requireFragments(fragments, document, label, minimum = 0) {
  requireEvidence(Array.isArray(fragments) && fragments.length >= minimum && fragments.every(fragment => validFragment(fragment, document.textVersion) &&
    (document.physicalPages === undefined || fragment.physical_page <= document.physicalPages)),
    'fragment_invalid', `${label}缺少出处、页码、文字版本或有效的原文偏移。`);
  for (const fragment of fragments) {
    const overlaps = document.glyphRanges.get(fragment.block_id)?.some(span => fragment.start < span.end && span.start < fragment.end);
    requireEvidence(!document.quarantinedBlocks.has(fragment.block_id) && !overlaps,
      'fragment_quarantined', `${label}引用了 T1 隔离或字形审计标记的原文位置。`);
  }
}

function contextFields(source, delivered, document) {
  const context = source.context;
  requireEvidence(object(context) && ['provided', 'needs_context'].includes(context.status) && typeof context.before === 'string' && typeof context.after === 'string' &&
    isDeepStrictEqual(context.fragments, delivered.context_fragments) && object(context.source_attribution) && Array.isArray(context.structure_references),
  'context_mismatch', '投递记录与来源版本的必要语境不一致或缺失。');
  requireFragments(context.fragments, document, '必要语境');
  for (const observation of [source.disease_or_lesion, source.modality, ...(source.sequence_or_phase === null ? [] : [source.sequence_or_phase])]) {
    requireEvidence(object(observation) && ['unknown', 'source_observed'].includes(observation.status) &&
      (typeof observation.value === 'string' || observation.value === null), 'context_mismatch', '癌种、模态、序列或时相的来源字段无效。');
    requireFragments(observation.evidence, document, '观察条件');
  }
  requireEvidence(object(source.assertion) && ['affirmed', 'negated', 'uncertain', 'conditional', 'comparative', 'unknown'].includes(source.assertion.value) &&
    object(source.applicability) && ['specified', 'unknown'].includes(source.applicability.status) && typeof source.assertion.original_wording === 'string' &&
    typeof source.applicability.original_wording === 'string' && Array.isArray(source.numeric_expressions), 'context_mismatch', '适用条件、命题或数值的原始语境缺失。');
  for (const field of [source.assertion, source.applicability, context.source_attribution, ...source.numeric_expressions]) {
    requireFragments(field?.evidence, document, '条件或原文依据');
  }
  const support = context.supporting_table_evidence;
  requireEvidence(isDeepStrictEqual(support, delivered.supporting_table_evidence) && (support === undefined || Array.isArray(support)),
    'context_mismatch', '表格补充依据与来源版本不一致。');
  for (const table of support ?? []) {
    requireEvidence(object(table) && (table.value_contexts === undefined || Array.isArray(table.value_contexts)), 'context_mismatch', '表格补充依据结构无效。');
    for (const list of [table.reference_evidence, table.fragments, table.description_evidence ?? [], table.context_fragments ?? []]) {
      requireFragments(list, document, '表格补充依据');
    }
    for (const value of table.value_contexts ?? []) {
      requireFragments(value?.fragments, document, '表值依据');
      requireFragments(value?.context_fragments, document, '表值语境');
    }
  }
  return {
    status: context.status, before: context.before, after: context.after, fragments: context.fragments, sourceAttribution: context.source_attribution,
    structureReferences: context.structure_references, articleScopeStatus: context.article_scope_status,
    supportingTables: support ?? [], diseaseOrLesion: source.disease_or_lesion, modality: source.modality,
    sequenceOrPhase: source.sequence_or_phase ?? { value: null, status: 'unknown', evidence: [] }, assertion: source.assertion,
    applicability: source.applicability, numericExpressions: source.numeric_expressions,
  };
}

function originalQuote(source, record, document) {
  const { quote_span: quote, source_location: location } = source;
  requireFragments(record.original_fragments, document, '特征原文', 1);
  const single = record.original_fragments.length === 1;
  requireEvidence(object(quote) && quote.unit === 'unicode_code_point' && quote.interval === '[start,end)' &&
    quote.quote_kind === (single ? 'single_source_segment' : 'display_composite_of_source_segments') && quote.contiguous_source_quote === single &&
    typeof quote.display_joiner === 'string' && /^[\s…|]{0,8}$/u.test(quote.display_joiner) &&
    isDeepStrictEqual(quote.segments, record.original_fragments), 'original_mismatch', '原文片段与权威来源版本不一致。');
  const text = record.original_fragments.map(fragment => fragment.exact_quote).join(quote.display_joiner);
  requireEvidence(nonempty(text) && source.original_quote === text, 'original_mismatch', '原文显示文本无法由权威片段原样组成。');
  const matches = (anchor, fragment) => object(anchor) && anchor.block_id === fragment.block_id && anchor.physical_page === fragment.physical_page &&
    anchor.location_precision === fragment.location_precision && isDeepStrictEqual(anchor.bbox, fragment.bbox);
  requireEvidence(object(location) && location.kind === 'pdf_textline' && matches(location, quote.segments[0]) && Array.isArray(location.locations) &&
    location.locations.every(anchor => quote.segments.some(fragment => matches(anchor, fragment))) &&
    quote.segments.every(fragment => location.locations.some(anchor => matches(anchor, fragment))), 'location_mismatch', '原文位置与来源版本的页、文字块及坐标不一致。');
  const previousOffsets = new Map();
  for (const fragment of quote.segments) {
    requireEvidence((previousOffsets.get(fragment.block_id) ?? 0) <= fragment.start, 'location_mismatch', '同一原始文字块内的特征片段重复或次序异常。');
    previousOffsets.set(fragment.block_id, fragment.end);
  }
  return text;
}

function requireBinding(envelope, delivered, document) {
  const source = envelope?.record;
  const trace = source?.extraction_trace;
  const bind = trace?.source_binding;
  requireEvidence(object(source) && ['automatic', 'human'].includes(envelope.actor) && [undefined, 'active'].includes(envelope.status) &&
    envelope.version === delivered.record_version && source.record_id === delivered.record_id && delivered.run_id === document.runId &&
    delivered.document_id === document.documentId && source.document_id === document.documentId && source.text_version === document.textVersion &&
    object(source.source_version) && source.source_version.file_sha256 === document.fileSha256 && nonempty(source.source_version.version) && nonempty(source.source_version.source_kind) &&
    object(bind) && bind.run_id === document.runId && bind.document_id === document.documentId && bind.file_sha256 === document.fileSha256 &&
    bind.text_version === document.textVersion && bind.source_version === source.source_version.version && nonempty(trace.task_id) &&
    bind.task_id === trace.task_id && trace.run_id === document.runId && trace.fixture === document.fixture &&
    trace.evidence_kind === (document.fixture ? 'engineering_fixture' : 'real_paper') && object(trace.scope) &&
    document.scopeHashes.has(digest(trace.scope)), 'record_source_mismatch', '投递记录、来源版本与任务范围、论文或运行绑定不一致。');
  requireEvidence(hashString(delivered.source_record_sha256) && digest(source) === delivered.source_record_sha256 &&
    delivered.evidence_policy_version === trace.evidence_policy_version &&
    delivered.source_evidence_unit_version === (trace.evidence_policy_version ? trace.source_evidence_unit_version : undefined),
  'source_record_fingerprint_mismatch', '来源记录摘要或抽取策略版本不一致。');
  return source;
}

function associationAndFingerprint(record, figures) {
  const content = {
    record_id: record.record_id, record_version: record.record_version, run_id: record.run_id, document_id: record.document_id,
    original_fragments: record.original_fragments, context_fragments: record.context_fragments, source_record_sha256: record.source_record_sha256,
    ...(record.supporting_table_evidence !== undefined ? { supporting_table_evidence: record.supporting_table_evidence } : {}),
    ...(record.evidence_policy_version !== undefined ? { evidence_policy_version: record.evidence_policy_version,
      source_evidence_unit_version: record.source_evidence_unit_version } : {}),
  };
  requireEvidence(hashString(record.text_fingerprint) && digest(content) === record.text_fingerprint,
    'text_fingerprint_mismatch', '原文与必要语境的指纹不一致。');
  const association = record.figure_association;
  const uniqueIds = ids => Array.isArray(ids) && ids.every(nonempty) && new Set(ids).size === ids.length;
  requireEvidence(object(association) && ['paired', 'pending', 'not_checked', 'no_explicit_reference'].includes(association.status) &&
    uniqueIds(association.figure_ids) && uniqueIds(association.proposed_figure_ids) && Array.isArray(association.reasons) && association.reasons.every(reason => typeof reason === 'string') &&
    Array.isArray(association.exact_markers) && association.human_approved === false && association.no_figure_claimed === false &&
    (association.status === 'paired' ? association.figure_ids.length > 0 && isDeepStrictEqual(association.figure_ids, association.proposed_figure_ids) : !association.figure_ids.length),
  'figure_association_invalid', '投递记录的原图配对状态无效。');
  const proposed = new Set(association.proposed_figure_ids);
  const figureContent = figures.filter(figure => proposed.has(figure?.figure_id));
  const value = { ...content, text_fingerprint: record.text_fingerprint, figure_association: association, review_status: record.review_status,
    ...(record.primary_assessment !== undefined ? { primary_assessment: record.primary_assessment } : {}),
    ...(record.human_role_selection !== undefined ? { human_role_selection: record.human_role_selection } : {}), figure_content: figureContent };
  requireEvidence(hashString(record.delivery_fingerprint) && digest(value) === record.delivery_fingerprint,
    'delivery_fingerprint_mismatch', '投递指纹与文字、图像或原始取舍角色不一致。');
  return association;
}

function requireRole(record, annotation, envelope, role) {
  const human = record.human_role_selection;
  const assessment = record.primary_assessment;
  requireEvidence(object(annotation) && annotation.record_version === record.record_version && annotation.deleted === false && object(annotation.labels),
    'annotation_mismatch', '缺少与来源当前版本绑定的人工标注。');
  if (human !== undefined) {
    requireEvidence(object(human) && human.source === 'versioned_human_annotation' && human.record_version === record.record_version &&
      nonempty(human.actor) && human.actor === annotation.reviewer && human.role === annotation.labels.evidence_role && envelope.actor === 'human',
    'role_mismatch', '人工主目标或背景角色与来源版本不一致。');
  } else {
    requireEvidence(annotation.labels.evidence_role === undefined, 'role_mismatch', '投递记录遗漏了人工确认的证据角色。');
  }
  if (assessment !== undefined) {
    requireEvidence(object(assessment) && assessment.record_version === record.record_version && assessment.source_record_sha256 === record.source_record_sha256 &&
      assessment.human_approved === false && assessment.record_actor === envelope.actor, 'role_mismatch', '模型角色判断与原始记录版本不一致。');
  }
  requireEvidence((human?.role ?? assessment?.effective_role ?? 'primary_candidate') === role &&
    (annotation.labels.tags === undefined || Array.isArray(annotation.labels.tags) && annotation.labels.tags.every(tag => typeof tag === 'string')),
  'role_mismatch', '证据角色与主目标或背景文件不一致。');
}

function historicalApproval(source, envelope, record, engineeringOnly, warn) {
  const history = source.review_events;
  requireEvidence(['pending', 'approved', 'rejected', 'needs_context'].includes(source.review_status) && source.review_status === record.review_status &&
    ['candidate_only', 'approved_for_T2'].includes(source.handoff_status) && Array.isArray(history) && history.every(event => object(event) &&
      positiveInteger(event.version) && nonempty(event.action) && nonempty(event.actor) && typeof event.timestamp === 'string' && typeof event.reason === 'string'),
  'review_mismatch', '来源历史审核的状态、记录版本或事件不完整。');
  const event = history.filter(event => event.version === envelope.version && /^(?:approve|approved|reject|rejected|pending|needs_context)$/u.test(event.action)).at(-1);
  const approved = envelope.actor === 'human' && source.review_status === 'approved' && source.handoff_status === 'approved_for_T2' &&
    event && /^(?:approve|approved)$/u.test(event.action) && dateString(event.timestamp);
  const historicalReviews = !engineeringOnly && approved ? [{
    scope: 'text_only', actor: event.actor, reviewedAt: event.timestamp, reason: event.reason, recordVersion: event.version,
    sourceRecordSha256: record.source_record_sha256, textFingerprint: record.text_fingerprint, source: 'source_record_version_review_event',
  }] : [];
  if (source.review_status === 'approved' && !historicalReviews.length) {
    warn('historical_review_unconfirmed', '已保留原审查事件。其来源或版本不足以确认文本。');
  }
  return { medicalQualityApproved: false, text: historicalReviews.length ? 'historical_approved' : 'unconfirmed', image: 'unconfirmed',
    historicalReviews, sourceReviewStatus: source.review_status, sourceReviewEvents: history };
}

const png = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

function pairFigures(association, figures, document, assets, readAsset, warn) {
  const result = { status: association.status, declaredStatus: association.status, paired: [], proposedFigureIds: association.proposed_figure_ids,
    exactMarkers: association.exact_markers, reasons: association.reasons };
  if (association.status !== 'paired') return result;
  try {
    result.paired = association.figure_ids.map(figureId => {
      const figure = figures.get(figureId);
      requireEvidence(object(figure) && object(figure.verification) && ['whole_figure_checked', 'mechanically_checked'].includes(figure.verification.status) &&
        figure.verification.human_approved === false && figure.verification.all_panels_included === true && figure.verification.caption_figure_identity_checked === true &&
        Array.isArray(figure.regions) && figure.regions.length > 0, 'figure_asset_invalid', '整图验证、完整图注或整图资产缺失。');
      requireFragments(figure.caption_segments, document, '整图原图注', 1);
      const regions = figure.regions.map(region => {
        const asset = assets.get(region?.asset_id);
        requireEvidence(object(region) && object(asset) && asset.sha256 === region.sha256 && asset.source_path === region.path &&
          region.source_pdf_sha256 === document.fileSha256 && region.mime_type === 'image/png' && region.visual_modification === 'none' &&
          positiveInteger(region.physical_page) && (document.physicalPages === undefined || region.physical_page <= document.physicalPages) &&
          geometry(region.bbox) && positiveInteger(region.width_px) && positiveInteger(region.height_px),
        'figure_asset_invalid', '整图资产的来源、页码或指纹不一致。');
        const bytes = readAsset(asset.package_path);
        requireEvidence(bytes && bytes.length >= 24 && bytes.subarray(0, 8).equals(png) && bytes.toString('ascii', 12, 16) === 'IHDR' &&
          bytes.readUInt32BE(16) === region.width_px && bytes.readUInt32BE(20) === region.height_px && createHash('sha256').update(bytes).digest('hex') === asset.sha256,
        'figure_asset_invalid', '整图资产丢失、尺寸不符或内容摘要失配。', asset.package_path);
        return { id: region.asset_id, physicalPage: region.physical_page, bbox: region.bbox, width: region.width_px, height: region.height_px,
          mimeType: region.mime_type, packagePath: asset.package_path, archiveMember: document.archiveMember,
          archivePath: document.archivePrefix + asset.package_path, packageSha256: document.packageSha256, sha256: region.sha256 };
      });
      return { id: figureId, number: figure.figure_number, captionFragments: figure.caption_segments, verification: figure.verification, assets: regions };
    });
  } catch (error) {
    if (!(error instanceof EvidenceInputError)) throw error;
    warn('figure_pairing_pending', error.message, error.entry);
    result.status = 'pending';
  }
  return result;
}

function literatureReference(source, record, document) {
  const bibliographicIdentity = source.bibliographic_identity;
  requireEvidence(object(bibliographicIdentity), 'bibliography_missing', '来源版本缺少论文出处字段。');
  const pages = [...new Set(record.original_fragments.map(fragment => fragment.physical_page))];
  const title = nonempty(bibliographicIdentity.title) ? bibliographicIdentity.title : (document.originalFilename ?? document.documentId);
  const workbenchUri = `/api/t1/workbench/papers/${encodeURIComponent(document.documentId)}/pdf`;
  let uri = workbenchUri;
  if (typeof bibliographicIdentity.doi === 'string' && /^10\.\d{4,9}\/[\S]+$/iu.test(bibliographicIdentity.doi)) {
    const doi = bibliographicIdentity.doi.split('/').map(encodeURIComponent).join('/');
    uri = `https://doi.org/${doi}`;
  } else if (typeof bibliographicIdentity.pmid === 'string' && /^\d+$/u.test(bibliographicIdentity.pmid)) {
    uri = `https://pubmed.ncbi.nlm.nih.gov/${bibliographicIdentity.pmid}/`;
  }
  return { title, uri, workbenchUri, locator: `${title} · 第 ${pages.join('、')} 页 · ${record.record_id} v${record.record_version}`,
    documentId: document.documentId, runId: document.runId, recordId: record.record_id, recordVersion: record.record_version,
    sourceVersion: source.source_version.version, sourceVersionDetails: source.source_version, textVersion: document.textVersion,
    fileSha256: document.fileSha256, sourceIrSha256: document.sourceIrSha256, figureCatalogSha256: document.figureCatalogSha256,
    sourceRecordSha256: record.source_record_sha256, textFingerprint: record.text_fingerprint, deliveryFingerprint: record.delivery_fingerprint,
    bibliographicIdentity, articleFamilyId: source.article_family_id, documentAccess: source.document_access, pages, archiveMember: document.archiveMember,
    archivePrefix: document.archivePrefix, sourceLocation: source.source_location };
}

export function literatureTendency({ record, envelope, annotation, selection, role, document, figureList, figureIndex, assets, readAsset, warn }) {
  requireEvidence(record.export_review_status === 'retained_unconfirmed' && record.human_confirmation === null && record.medical_quality_approved === false &&
    Array.isArray(record.legacy_text_review_events) && record.legacy_text_review_events.length === 0 && isDeepStrictEqual(selection, record.retention_selection) &&
    selection.record_version === record.record_version, 'record_retention_mismatch', '记录须与当前保留选择一致，并保持医学未确认。');
  const source = requireBinding(envelope, record, document);
  const originalText = originalQuote(source, record, document);
  const context = contextFields(source, record, document);
  const association = associationAndFingerprint(record, figureList);
  requireRole(record, annotation, envelope, role);
  const engineeringOnly = document.engineeringOnly || hasEngineeringMarker(source.source_version.source_kind) || hasEngineeringMarker(source.bibliographic_identity?.identity_status);
  if (engineeringOnly && !document.engineeringOnly) warn('engineering_evidence_only', '该条来源版本被标记为工程数据。');
  const approval = historicalApproval(source, envelope, record, engineeringOnly, warn);
  const figures = pairFigures(association, figureIndex, document, assets, readAsset, warn);
  if (context.status === 'needs_context') warn('record_needs_context', 'T1 标记该条原文仍需补充语境。');
  const sourceRef = literatureReference(source, record, document);
  const id = `tendency-${digest(['literature', sourceRef.documentId, sourceRef.fileSha256, sourceRef.textVersion, sourceRef.sourceIrSha256,
    sourceRef.runId, sourceRef.sourceVersion, sourceRef.recordId, sourceRef.recordVersion, sourceRef.textFingerprint, sourceRef.deliveryFingerprint])}`;
  const labels = [source.feature_category, ...(annotation.labels.tags ?? [])].filter(nonempty);
  return { id, sourceType: 'literature', sourceRef, originalText, originalFragments: record.original_fragments, context,
    tags: tendencyTags(originalText, labels), role, approval, figures, locationSuggestion: suggestLocation(originalText, context),
    retention: { status: selection.status, reviewStatus: record.export_review_status, revision: selection.revision, origin: selection.origin,
      decisionRecordVersion: selection.decision_record_version, selectedAt: document.selectedAt, runEventSeq: document.selectionRunEventSeq },
    provenance: { origin: document.origin, fixture: document.fixture, controlledFixture: document.controlledFixture, engineeringOnly,
      coverageStatus: document.coverageStatus, sourceGlyphStatus: document.sourceGlyphCheck.status, evidenceKind: source.extraction_trace.evidence_kind,
      scope: source.extraction_trace.scope, taskId: source.extraction_trace.task_id, quoteKind: source.quote_span.quote_kind,
      contiguousSourceQuote: source.quote_span.contiguous_source_quote, displayJoiner: source.quote_span.display_joiner, fullRecallClaimed: false,
      verification: { packageBindingsChecked: true, originalPdfAndIrIncluded: false } } };
}
