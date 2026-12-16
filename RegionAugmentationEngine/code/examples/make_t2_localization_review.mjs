// Build a T2 review bundle from a source and prediction binding for a read-only T3 probe.
import { readFile, writeFile } from 'node:fs/promises';
import { WorkbenchStore } from '../../../ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from '../../../ConstraintModelingAgent/code/src/workbench.mjs';

const [destination, bindingPath] = process.argv.slice(2);
if (!destination || !bindingPath) {
  throw new Error('usage: node examples/make_t2_localization_review.mjs OUTPUT SOURCE_BINDING');
}
const binding = JSON.parse(await readFile(bindingPath, 'utf-8'));
const [lower, upper] = binding.interval_mm;
const store = new WorkbenchStore(':memory:');
try {
  const workbench = new Workbench({ store });
  let draft = workbench.createTask({
    taskType: '读片图文对数据增广', mode: 'real', requestText: '目标交付 1 组图文对，累计候选上限 3。',
  });
  const { id } = draft.task;
  draft = await workbench.addSource(id, {
    revision: draft.revision, sourceType: 'user',
    sourceRef: { locator: 'T3 只读数值能力探测输入' },
    text: `同一病灶的最大轴位长径为 ${lower} 至 ${upper} 毫米。`,
    applicability: '已绑定的轴位 CT 切片内同一病灶。',
    modality: 'CT', diseaseOrLesion: binding.cancer_type, sequenceOrPhase: '单张轴位切片',
  });
  const tendencyId = draft.tendencies.at(-1).id;
  draft = workbench.save(id, { revision: draft.revision, config: {
    defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
    readingInput: '轴位 CT 切片和同网格定位标签引用', readingOutput: '轴位 CT 候选图和对应描述',
    trainingModel: 'T3 局部轴位增广', targetCount: 1, candidateLimit: 3,
    references: [{
      id: binding.material_id, imageRef: binding.image_ref, annotationRef: binding.annotation_ref,
      lesionRef: binding.lesion_id, modality: 'CT', cancerType: binding.cancer_type, scope: 'single_axial_slice',
      pixelSpacingMm: binding.spacing_mm, npzSha256: binding.source_sha256, applicableTendencyIds: [tendencyId],
    }],
    requirements: [
      { id: 'review-diameter', kind: 'measurement_range', label: '能力探测中的候选长径', tendencyId,
        metric: 'max_axial_diameter', lower, upper, unit: 'mm' },
      { id: 'review-share', kind: 'batch_share', label: '最终入选图文对占比', tendencyId,
        targetShare: 0.5, comparator: 'ge', unit: 'fraction' },
    ],
  } });
  const confirmed = workbench.confirm(id, { revision: draft.revision, actor: 'T3 只读能力验证', acknowledge: true });
  const run = await workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'modeling', requestKey: 't3-localization-review' });
  if (run.status !== 'completed' || !run.result.modelValid) {
    throw new Error(JSON.stringify(run.diagnostic ?? run.result?.diagnostics));
  }
  const handoff = workbench.handoff(id, run.id, 'review');
  await writeFile(destination, `${JSON.stringify(handoff, null, 2)}\n`, { flag: 'wx' });
} finally {
  store.close();
}
