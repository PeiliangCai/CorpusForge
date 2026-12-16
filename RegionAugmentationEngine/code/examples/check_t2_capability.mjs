// Independently read the probe receipt and its T2 source from Node.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { basename } from 'node:path';
import { readHandoff } from '../../../ConstraintModelingAgent/code/src/handoff.mjs';

const [filename, bundlePath, materialsPath] = process.argv.slice(2);
if (!filename || !bundlePath || !materialsPath) {
  throw new Error('usage: node examples/check_t2_capability.mjs REPORT T2_HANDOFF MATERIALS');
}
const hash = (data) => createHash('sha256').update(data).digest('hex');
const raw = await readFile(filename);
const report = JSON.parse(String(raw));
const sidecar = await readFile(filename.replace(/\.json$/, '.sha256'), 'ascii');
const digest = hash(raw);
assert.equal(sidecar.trimEnd(), `${digest}  ${basename(filename)}`);
assert.equal(report.schema_version, 't3-t2-capability-report-1');
assert.equal(report.purpose, 't2_capability_probe');
assert.equal(report.producer, 'T3');
assert.equal(report.dispatch_authorized, false);
assert.equal(report.counts_toward_candidate_limit, false);
const bundle = await readFile(bundlePath);
const view = readHandoff(bundle, { consumer: 'T3', purpose: report.t2_handoff.purpose, expectedBinding: report.binding });
assert.deepEqual(report.binding, view.binding);
assert.equal(report.t2_handoff.sha256, hash(bundle));
assert.equal(report.t2_handoff.capability_status, view.capabilityStatus);
assert.equal(report.engineering_only, view.engineeringOnly);
assert.equal(report.materials.manifest_sha256, hash(await readFile(materialsPath)));
const sources = new Map(view.snapshot.tendencies.map((row) => [row.id, row]));
for (const { tendency, reference_id: referenceId, material, status } of report.cases) {
  assert.deepEqual(tendency.source, sources.get(tendency.id));
  assert.deepEqual(tendency.rules, view.rules.filter(({ tendencyId }) => tendencyId === tendency.id));
  const reference = view.snapshot.confirmed_values.references.find(({ id }) => id === referenceId);
  if (status !== 'unavailable' && reference?.npzSha256) assert.equal(material.slice_sha256, reference.npzSha256);
}
console.log(JSON.stringify({ report_sha256: digest, binding: view.binding, t2_purpose: view.purpose,
  engineering_only: view.engineeringOnly, outcomes: report.outcomes, official_t2_reader_verified: true }, null, 2));
