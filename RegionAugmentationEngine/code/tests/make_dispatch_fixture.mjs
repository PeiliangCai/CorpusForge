import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFile, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { packageHandoff, serializeHandoff } from '../../../ConstraintModelingAgent/code/src/handoff.mjs';
import { WorkbenchStore } from '../../../ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from '../../../ConstraintModelingAgent/code/src/workbench.mjs';

const [directory, python] = process.argv.slice(2);
const cases = [
  { directory: 'msd-colon-cohort/cases/colon_207-protection/input', lower: 47.49, upper: 49.0 },
  { directory: 'msd-colon-219/input', lower: 79.8, upper: 81.3 },
];
const store = new WorkbenchStore(':memory:');
try {
  const workbench = new Workbench({ store, modelingOptions: { pi: false, artifactDirectory: join(directory, 'artifacts') } });
  const { task } = workbench.createTask({ taskType: '公开 CT 派发读取回归', mode: 'real',
    requestText: '目标交付 2 组图文对。累计候选上限 6。' });
  let draft = workbench.task(task.id);
  const materials = [];
  const references = [];
  const requirements = [];
  for (const [index, entry] of cases.entries()) {
    const sourceDirectory = join('evidence', entry.directory);
    const { materials: [record] } = JSON.parse(await readFile(join(sourceDirectory, 'materials.json'), 'utf8'));
    const provenance = JSON.parse(await readFile(join(sourceDirectory, record.provenance), 'utf8'));
    const { case_id: caseId, slice } = provenance;
    draft = await workbench.addSource(task.id, { revision: draft.revision, sourceType: 'user',
      text: '同一病灶最大轴位长径以毫米为单位测量。',
      sourceRef: { locator: `公开 MSD 标注 ${caseId}`, uri: provenance.official_registry },
      modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片' });
    const tendencyId = draft.tendencies.at(-1).id;
    const lesion = record.lesions[0];
    const imageRef = `msd://Task10_Colon/${caseId}/axial/${slice.axial_index_zero_based}`;
    const annotationRef = `msd://Task10_Colon/${caseId}/label/${slice.axial_index_zero_based}`;
    const cancerType = '结肠肿瘤';
    references.push({ id: record.id, imageRef, annotationRef, lesionRef: lesion.id, modality: 'CT', cancerType,
      scope: '单张轴位切片', pixelSpacingMm: slice.spacing_mm_rc, applicableTendencyIds: [tendencyId] });
    requirements.push({ id: `diameter-${index}`, label: '同灶最大轴位长径', kind: 'measurement_range', tendencyId,
      metric: 'max_axial_diameter', lower: entry.lower, upper: entry.upper, unit: 'mm' });
    const filename = `${record.id}.npz`;
    await copyFile(join(sourceDirectory, record.slice), join(directory, filename));
    materials.push({ ...record, slice: filename, provenance,
      t2_reference: { image_ref: imageRef, annotation_ref: annotationRef, cancer_type: cancerType },
      lesions: [{ ...lesion, findings: { [tendencyId]: Object.values(lesion.findings)[0] } }, ...record.lesions.slice(1)] });
  }
  draft = workbench.save(task.id, { revision: draft.revision, config: {
    readingInput: '公开 CT 轴位切片与配套标注', readingOutput: '局部增广图文对', trainingModel: '开发回归',
    targetCount: 2, candidateLimit: 6, references, requirements,
    defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
  } });
  const confirmation = workbench.confirm(task.id, { revision: draft.revision, actor: 'T3 接口回归', acknowledge: true });
  const run = await workbench.startRun(task.id, { snapshot: confirmation.snapshot, purpose: 'modeling', requestKey: 'dispatch' });
  assert.ok(run.result?.modelValid, JSON.stringify(run.result?.diagnostics ?? run.diagnostic));
  const reviewPath = join(directory, 'review.json');
  const materialsPath = join(directory, 'materials.json');
  await writeFile(reviewPath, serializeHandoff(workbench.handoff(task.id, run.id, 'review')));
  await writeFile(materialsPath, JSON.stringify({ schema_version: 't3-materials-1', materials }));
  const report = execFileSync(python, ['-m', 'region_augmentation', 'capability', '--t2-handoff', reviewPath,
    '--materials', materialsPath, '--out', join(directory, 'capability'), '--budget', '60', '--population', '10',
    '--margin-px', '7'], { encoding: 'utf8', timeout: 60_000 });
  const received = workbench.reportCapability(task.id, run.id, await readFile(report.trim()));
  assert.equal(received.report.disposition, 'pass', JSON.stringify(received.report.coverage));
  await writeFile(join(directory, 'dispatch.json'), serializeHandoff(workbench.handoff(task.id, run.id, 'dispatch')));

  // Recreate the old native-pass envelope to exercise historical reader compatibility.
  const nativePass = { ...run, result: { ...run.result, capabilityStatus: 'pass' } };
  await writeFile(join(directory, 'native-pass.json'), serializeHandoff(packageHandoff(nativePass, confirmation.confirmation, 'dispatch')));
} finally {
  store.close();
}
