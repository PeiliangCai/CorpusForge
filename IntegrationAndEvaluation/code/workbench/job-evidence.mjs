import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { open, readFile, realpath, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual, promisify } from 'node:util';
import { WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';

const exec = promisify(execFile);
const evidenceReader = fileURLToPath(new URL('./job_evidence.py', import.meta.url));
const SHA256 = /^[0-9a-f]{64}$/u;
const ZIP_NAME = /^batch\/t4\/round-[1-9][0-9]*\/delivery\.zip$/u;

export const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');

export async function ownArtifact(directory, name) {
  const path = join(directory, name);
  try {
    if (await realpath(path) !== path) return null;
    const info = await stat(path, { bigint: true });
    return info.isFile() ? { path, info } : null;
  } catch (error) {
    if (['ENOENT', 'ENOTDIR'].includes(error.code)) return null;
    throw error;
  }
}

async function jsonRecord(directory, name) {
  const file = await ownArtifact(directory, name);
  if (!file) return null;
  try {
    const bytes = await readFile(file.path);
    return { bytes, value: JSON.parse(bytes) };
  } catch (error) {
    if (error instanceof SyntaxError || error.code === 'ENOENT') return null;
    throw error;
  }
}

function sameOperation(value, job) {
  return value?.t2_url === job.origin && value.task_id === job.taskId
    && value.run_id === job.runId && value.batch_id === job.batchId && SHA256.test(value.operation_id);
}

export async function readRunReport(directory, job) {
  const [operation, report] = await Promise.all([
    jsonRecord(directory, 'run-operation.json'),
    jsonRecord(directory, 'run-report.json'),
  ]);
  if (!report || !sameOperation(operation?.value, job) || !sameOperation(report.value, job)
    || report.value.operation_id !== operation.value.operation_id
    || report.value.schema_version !== 't5-task-run-1'
    || (!isDeepStrictEqual(report.value.binding, job.binding)
      && !(report.value.status === 'failed' && report.value.binding === undefined && !report.value.evidence_zip))
    || typeof report.value.status !== 'string' || !Number.isFinite(Date.parse(report.value.finished_at))) return null;
  return { ...report, sha256: sha256(report.bytes) };
}

function bound(record, job, pin) {
  return record?.batch_id === job.batchId && isDeepStrictEqual(record.binding, pin.binding);
}

export async function readBatchProgress(directory, job) {
  const [input, status, ledger, result] = await Promise.all([
    jsonRecord(directory, 'batch-input.json'),
    jsonRecord(directory, 'batch/t3/status.json'),
    ownArtifact(directory, 'batch/t3/ledger.sqlite'),
    jsonRecord(directory, 'batch/batch-result.json'),
  ]);
  const pin = input?.value;
  if (!pin?.dispatch || !SHA256.test(pin.dispatch.bundle_digest) || !SHA256.test(pin.dispatch.sha256)
    || !isDeepStrictEqual(pin.binding, { ...job.binding, bundle_digest: pin.dispatch.bundle_digest })) {
    return { pin: null, status: null, result: null, rounds: [] };
  }
  const batchStatus = ledger && bound(status?.value, job, pin) && status.value.engineering_only === false
    && Array.isArray(status.value.rounds) ? status.value : null;
  const batchResult = bound(result?.value, job, pin) ? result.value : null;
  const rounds = await Promise.all((batchStatus?.rounds ?? []).map(async (row, index) => {
    const number = index + 1;
    const screening = await jsonRecord(directory, `batch/t4/round-${number}/screening.json`);
    const record = screening?.value;
    const evidence = batchResult?.round_evidence?.[index];
    const screened = bound(record, job, pin) && record.round_id === row.round_id && record.round_number === number
      && record.manifest_sha256 === row.details?.manifest_sha256
      && (!evidence || sha256(screening.bytes) === evidence.t4_report_sha256);
    return {
      id: row.round_id,
      number,
      requested: row.requested_count,
      generated: row.generated_candidate_count,
      selected: evidence?.new_pair_count ?? row.selected_count,
      status: row.feedback_received ? 'recorded' : screened ? 'screened' : 'generated',
      screeningStatuses: screened ? record.review_counts : null,
    };
  }));
  return { pin, status: batchStatus, result: batchResult, rounds };
}

export async function verifiedPublication(directory, job, report, pin) {
  const archive = report?.evidence_zip;
  if (!ZIP_NAME.test(archive ?? '') || report.delivery_check !== 'batch/delivery-check.json'
    || !SHA256.test(report.evidence_sha256) || !pin) return null;
  const [check, file] = await Promise.all([
    jsonRecord(directory, 'batch/delivery-check.json'),
    ownArtifact(directory, archive),
  ]);
  const proof = check?.value;
  if (!file || !bound(proof, job, pin) || proof.task_id !== job.taskId || proof.engineering_only !== false
    || proof.archive !== archive.slice('batch/'.length) || proof.archive_sha256 !== report.evidence_sha256
    || proof.t2_dispatch?.sha256 !== pin.dispatch.sha256 || proof.selected_count !== report.qualified_pairs) return null;
  const qualified = proof.selected_count > 0 && report.delivery_sha256 === proof.archive_sha256
    && archive === (report.delivery_zip ?? report.partial_delivery_zip);
  if (!qualified && (proof.selected_count > 0 || report.status === 'delivered')) return null;
  return { ...file, sha256: proof.archive_sha256, qualified };
}

async function archiveDigest(handle) {
  const hash = createHash('sha256');
  for await (const bytes of handle.createReadStream({ start: 0, autoClose: false })) hash.update(bytes);
  return hash.digest('hex');
}

async function intactArchive(publication) {
  let handle;
  try {
    handle = await open(publication.path, 'r');
    return await archiveDigest(handle) === publication.sha256;
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw error;
  } finally {
    await handle?.close();
  }
}

export function createPublicationReader(python) {
  const indexes = new Map();
  const read = (publication, args = []) => exec(python,
    ['-B', evidenceReader, publication.path, publication.sha256, ...args],
    { encoding: 'buffer', maxBuffer: 64 * 1024 * 1024, timeout: 60_000 });
  return {
    async samples(publication) {
      const { path, info } = publication;
      const version = [publication.sha256, info.ino, info.size, info.mtimeNs, info.ctimeNs].join(':');
      if (indexes.get(path)?.version !== version) {
        const samples = read(publication).then(({ stdout }) => {
          const rows = JSON.parse(stdout);
          if (!Array.isArray(rows)) throw new Error('The preview reader requires an array');
          return { valid: true, rows };
        }).catch(async () => ({ valid: await intactArchive(publication), rows: null }));
        if (indexes.size >= 12) indexes.delete(indexes.keys().next().value);
        indexes.set(path, { version, samples });
      }
      return indexes.get(path).samples;
    },
    async image(publication, sampleId, role) {
      try {
        return (await read(publication, ['--sample-id', sampleId, '--role', role])).stdout;
      } catch {
        throw new WorkbenchError(409, 'workflow_evidence_changed', '样本图像与已核验批次不一致，请检查本机证据。');
      }
    },
  };
}

export async function sendVerifiedZip(request, response, publication, runId) {
  const handle = await open(publication.path, 'r');
  try {
    if (await archiveDigest(handle) !== publication.sha256) {
      throw new WorkbenchError(409, 'workflow_evidence_changed', 'ZIP 与 T5 核验摘要不一致。');
    }
    response.writeHead(200, {
      'content-type': 'application/zip',
      'content-length': (await handle.stat()).size,
      'content-disposition': `attachment; filename="corpusforge-${runId}.zip"`,
    });
    if (request.method === 'HEAD') response.end();
    else await pipeline(handle.createReadStream({ start: 0, autoClose: false }), response);
  } finally {
    await handle.close();
  }
}
