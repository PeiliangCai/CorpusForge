import { createHash } from 'node:crypto';
import { nonempty, object, SHA256, tendencyTags } from './evidence-tendency.mjs';
import { WorkbenchError } from './workbench-config.mjs';

const schema = 't1-source-excerpt-1';
const limit = 128 * 1024;
const positive = (value) => Number.isSafeInteger(value) && value > 0;
const nonnegative = (value) => Number.isSafeInteger(value) && value >= 0;
const hash = (value) => typeof value === 'string' && SHA256.test(value);
const https = (value) => typeof value === 'string' && /^https:\/\//u.test(value);

export function sourceExcerptOrigin(value) {
  if (value === undefined) return null;
  const uri = new URL(value);
  if (uri.protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(uri.hostname)
    || uri.username || uri.password || uri.href !== `${uri.origin}/`) {
    throw new TypeError('T2_SOURCE_EXCERPT_ORIGIN 须为 T1 的 HTTP 回环源地址。');
  }
  return uri.origin;
}

function checkRequest(documentId, selection, excerptSha256) {
  const { text_version: version, physical_page: page, fragments } = selection ?? {};
  if (typeof documentId !== 'string' || !/^[A-Za-z0-9_-]{1,160}$/u.test(documentId)
    || !object(selection) || !Object.keys(selection).every(key => ['text_version', 'physical_page', 'fragments'].includes(key))
    || !nonempty(version) || version.length > 160 || !positive(page) || !hash(excerptSha256)
    || !Array.isArray(fragments) || fragments.length < 1 || fragments.length > 16
    || fragments.some(fragment => !object(fragment) || !nonempty(fragment.exact_quote) || !nonempty(fragment.block_id)
      || !Object.keys(fragment).every(key => ['block_id', 'exact_quote', 'occurrence'].includes(key))
      || fragment.occurrence !== undefined && !nonnegative(fragment.occurrence))
    || Buffer.byteLength(JSON.stringify(selection)) > 32_768) {
    throw new WorkbenchError(422, 'invalid_source_excerpt_selection', '请提供文献编号、页码、原文片段和 T1 摘录的 SHA-256。');
  }
}

async function readExcerpt(origin, documentId, selection) {
  const response = await fetch(`${origin}/api/workbench/papers/${documentId}/source-excerpts`, {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(40_000),
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(selection),
  });
  if (!response.ok) {
    await response.body?.cancel();
    throw new WorkbenchError(422, 'source_excerpt_selection_rejected', 'T1 无法按指定位置导出该文献摘录。', { upstreamStatus: response.status });
  }
  const chunks = [];
  let length = 0;
  for await (const chunk of response.body) {
    length += chunk.byteLength;
    if (length > limit) throw new Error('response too large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

function validExcerpt(value, documentId, selection) {
  if (!object(value)) return false;
  const { citation, fragments, coverage } = value;
  const validCitation = citation === null ? value.citation_status === 'not_registered'
    : object(citation) && https(citation.uri) && nonempty(citation.doi) && nonempty(citation.credit)
      && nonempty(citation.license) && https(citation.license_url);
  return value.schema_version === schema && value.kind === 'located_source_excerpt'
    && value.document_id === documentId && value.text_version === selection.text_version && value.physical_page === selection.physical_page
    && positive(value.physical_page_count) && value.physical_page <= value.physical_page_count
    && hash(value.file_sha256) && hash(value.source_ir_sha256) && nonempty(value.title)
    && validCitation
    && ['checked_no_detected_gaps', 'checked_with_gaps'].includes(value.source_glyph_check)
    && coverage?.scope === 'specified_fragments' && coverage.full_recall_claimed === false
    && value.model_extraction_performed === false && value.medical_quality_approved === false
    && value.joiner === '\n' && Array.isArray(fragments) && fragments.length === selection.fragments.length
    && fragments.every((fragment, index) => {
      const requested = selection.fragments[index];
      return object(fragment) && fragment.block_id === requested.block_id && fragment.exact_quote === requested.exact_quote
        && fragment.occurrence === (requested.occurrence ?? 0) && fragment.physical_page === value.physical_page
        && fragment.text_version === value.text_version && nonnegative(fragment.start) && positive(fragment.end)
        && fragment.end - fragment.start === Array.from(fragment.exact_quote).length
        && Array.isArray(fragment.bbox) && fragment.bbox.length === 4 && fragment.bbox.every(Number.isFinite);
    }) && value.original_text === fragments.map(({ exact_quote }) => exact_quote).join(value.joiner);
}

export async function importLocatedExcerpt(origin, input) {
  if (!origin) throw new WorkbenchError(503, 'source_excerpt_origin_unconfigured', 'T2 尚未配置用于读取文献定位摘录的本机 T1 服务。');
  if (!Object.keys(input).every(key => ['documentId', 'selection', 'excerptSha256'].includes(key))) {
    throw new WorkbenchError(422, 'invalid_source_excerpt_selection', '文献摘录内容由已配置的 T1 返回。');
  }
  const { documentId, selection, excerptSha256 } = input;
  checkRequest(documentId, selection, excerptSha256);
  let bytes;
  try { bytes = await readExcerpt(origin, documentId, selection); }
  catch (error) {
    if (error instanceof WorkbenchError) throw error;
    throw new WorkbenchError(502, 'source_excerpt_service_unavailable', '无法从已配置的 T1 服务读取文献摘录。');
  }
  if (createHash('sha256').update(bytes).digest('hex') !== excerptSha256) {
    throw new WorkbenchError(422, 'source_excerpt_digest_mismatch', 'T1 当前导出的摘录字节与提交的 SHA-256 不一致。');
  }
  let excerpt;
  try { excerpt = JSON.parse(bytes); } catch { /* checked below */ }
  if (!validExcerpt(excerpt, documentId, selection)) {
    throw new WorkbenchError(422, 'invalid_source_excerpt', 'T1 摘录的来源身份、所选位置或证据状态不一致。');
  }
  const document = {
    documentId, fileSha256: excerpt.file_sha256, sourceIrSha256: excerpt.source_ir_sha256, textVersion: excerpt.text_version,
    physicalPage: excerpt.physical_page, physicalPageCount: excerpt.physical_page_count,
    excerptSha256, sourceGlyphStatus: excerpt.source_glyph_check,
  };
  const id = `t1-excerpt-${excerptSha256}`;
  const item = {
    id, sourceType: 'literature', role: 'background_suggestion', originalText: excerpt.original_text,
    originalFragments: excerpt.fragments,
    sourceRef: { ...document, uri: excerpt.citation?.uri ?? null, title: excerpt.title, citation: excerpt.citation,
      ...(excerpt.citation === null ? { citationStatus: excerpt.citation_status } : {}),
      locator: `${documentId} PDF p. ${excerpt.physical_page}` },
    tags: tendencyTags(excerpt.original_text),
    approval: { medicalQualityApproved: false, text: 'unconfirmed', image: 'unconfirmed', historicalReviews: [] },
    figures: { status: 'not_checked', declaredStatus: 'not_checked', paired: [], proposedFigureIds: [] },
    provenance: { origin: 't1_source_excerpt', coverageStatus: excerpt.coverage.scope, fullRecallClaimed: false,
      displayJoiner: excerpt.joiner, localT1SourceChecked: true, modelExtractionPerformed: false },
  };
  return { item, summary: { source_digest: excerptSha256, name: `${documentId}-p${excerpt.physical_page}.json`,
    sourceSchema: schema, excerptId: id, documents: [document], diagnostics: [] } };
}
