// Run from a disposable copy of FeatureExtractorAgent/code after installing its Node and Python dependencies.
// Re-exports existing public development runs. No model requests or new extraction are performed.
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, realpath, writeFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { isAbsolute, relative, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { ExtractionStore } from '@t1/agent';
import { WorkbenchWorkflow } from './apps/server/src/workflow.js';

const workspace = await realpath(process.cwd());
const isolated = relative(await realpath(tmpdir()), workspace);
assert.ok(isolated && !isolated.startsWith('..') && !isAbsolute(isolated), 'Use a disposable T1 code copy in the system temporary directory');
assert.ok(process.argv[2], 'Pass the absolute path of the T2 src/evidence.mjs module');
const { importRetainedPackage } = await import(pathToFileURL(resolve(process.argv[2])).href);

const registryPath = 'config/pi-web-workbench.json';
const registry = JSON.parse(await readFile(registryPath, 'utf8'));
const absent: string[] = [];
for (const paper of registry.papers) {
  paper.outputs = paper.outputs.filter((output: { result: { path: string }; delivery: { path: string } }) => {
    const missing = [output.result.path, output.delivery.path].filter(path => !existsSync(path));
    absent.push(...missing);
    return !missing.length;
  });
}
await writeFile(registryPath, `${JSON.stringify(registry, null, 2)}\n`);

await mkdir('runtime-data', { recursive: true });
const directory = await mkdtemp(resolve('runtime-data', 't2-evidence-'));
const store = new ExtractionStore(resolve(directory, 'workflow.sqlite'));
const workflow = new WorkbenchWorkflow(store, { directory });
const batchId = '9e9612e1-40f7-4acb-941e-0785b4b4ebf1';
try {
  const detail = await workflow.detail('L07');
  const output = detail.outputs.find(value => value.id === 'b0-revalidation-2151bbfc-5883-49c4-9e17-d3b600f92a9f:source-L07');
  assert.ok(output, 'Pinned L07 public development run required');
  const single = await workflow.export(output.id, 'retained_package');
  const singlePath = resolve(directory, single.filename);
  await writeFile(singlePath, single.bytes);

  const batchDocuments = new Set(['L01', 'L05', 'L07']);
  for (const source of store.db.prepare('SELECT id,payload_json FROM workbench_runs').all()) {
    const row = JSON.parse(source.payload_json as string);
    if (!batchDocuments.has(row.paper_id) || !row.id.startsWith('b0-revalidation-2151bbfc-5883-49c4-9e17-d3b600f92a9f:source-')) continue;
    row.submission = { kind: 'batch', batch_id: batchId };
    store.db.prepare('UPDATE workbench_runs SET payload_json=? WHERE id=?').run(JSON.stringify(row), source.id);
  }
  const batch = await workflow.exportBatch(batchId);
  const batchPath = resolve(directory, batch.filename);
  await writeFile(batchPath, batch.bytes);

  async function summarize(bytes: Buffer) {
    const result = await importRetainedPackage(bytes);
    assert.deepEqual(result.diagnostics.filter((issue: { severity: string }) => issue.severity === 'error'), []);
    for (const row of [...result.tendencies, ...result.background]) {
      assert.equal(row.approval.medicalQualityApproved, false);
      assert.equal(row.approval.text, 'unconfirmed');
      assert.equal(row.approval.image, 'unconfirmed');
      assert.equal(row.provenance.engineeringOnly, false);
    }
    return { primaryCount: result.tendencies.length, backgroundCount: result.background.length,
      documents: result.documents.map(({ coverage, ...document }: { coverage: { state: string } }) => ({ ...document, state: coverage?.state })),
      diagnosticCounts: Object.fromEntries(Object.entries(Object.groupBy(result.diagnostics as Array<{ code: string }>, item => item.code))
        .map(([code, diagnostics]) => [code, diagnostics!.length])) };
  }

  const singleSummary = await summarize(single.bytes);
  const batchSummary = await summarize(batch.bytes);
  assert.equal(singleSummary.primaryCount, 22);
  assert.equal(singleSummary.backgroundCount, 4);
  assert.equal(batchSummary.primaryCount, 24);
  assert.equal(batchSummary.backgroundCount, 4);
  assert.deepEqual(batchSummary.documents.map(document => document.status).sort(), ['empty', 'imported', 'imported']);
  console.log(JSON.stringify({ absent, singlePath, batchPath, single: singleSummary, batch: batchSummary }, null, 2));
} finally {
  await workflow.close();
  store.close();
}
