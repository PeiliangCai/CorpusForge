// Create an actual T2 fixture handoff for the T3 finding paths.
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { WorkbenchStore } from '../../../ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from '../../../ConstraintModelingAgent/code/src/workbench.mjs';

const [destination, purpose = 'preflight', slicePath] = process.argv.slice(2);
if (!destination || !['preflight', 'review'].includes(purpose)) {
  throw new Error('usage: node examples/make_t2_findings.mjs OUTPUT [preflight|review] [SOURCE_NPZ]');
}
const sliceSha = slicePath && createHash('sha256').update(await readFile(slicePath)).digest('hex');

const fixtureSources = {
  preserve: {
    text: '本合成病例的同一病灶呈椭圆形，边界清楚，未见毛刺，可能分叶。',
    applicability: '单张轴位 CT 合成切片左半区上标注的同一病灶。',
  },
  compound: {
    text: '仅在合成轴位 CT 切片左半区内，同一病灶呈椭圆形或分叶状，边界清楚，未见毛刺，可能分叶。',
    applicability: '同一合成切片的左半区，原图与候选采用相同窗设。',
  },
  strengthen: { text: '本合成病例的同一病灶呈椭圆形，边界清楚。' },
  'strengthen-unavailable': { text: '本合成病例的同一病灶边界清楚。' },
};

const store = new WorkbenchStore(':memory:');
try {
  const workbench = new Workbench({ store });
  let draft = workbench.createTask({ taskType: '读片图文对数据增广', mode: 'fixture',
    requestText: '工程样例。对合成轴位 CT 参考切片做局部增广。' });
  const { id } = draft.task;
  const ids = {};
  for (const [name, source] of Object.entries(fixtureSources)) {
    draft = await workbench.addSource(id, { revision: draft.revision, sourceType: 'user',
      sourceRef: { locator: `T3 受控征象测试 ${name}` }, ...source,
      modality: 'CT', diseaseOrLesion: '合成结节', sequenceOrPhase: '单张轴位切片' });
    ids[name] = draft.tendencies.at(-1).id;
  }
  const reference = (name, tendency, { lesion = 1, withSpacing = false } = {}) => ({
    id: name, imageRef: `fixture://slice/${name}`, annotationRef: `fixture://mask/${name}`,
    lesionRef: `fixture-lesion-${lesion}`, modality: 'CT', cancerType: '合成结节', scope: '单张轴位切片',
    applicableTendencyIds: [ids[tendency]], ...(withSpacing && { pixelSpacingMm: [0.84, 0.75] }), ...(sliceSha && { npzSha256: sliceSha }),
  });
  draft = workbench.save(id, { revision: draft.revision, config: {
    defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
    readingInput: '合成轴位 CT 单切片及同一病灶标注', readingOutput: '合成影像及描述图文对', trainingModel: '工程示例模型',
    targetCount: 3, candidateLimit: 6,
    references: [reference('preserve', 'preserve'), reference('source-absent', 'preserve', { lesion: 2 }),
      reference('source-unverified', 'preserve'), reference('compound', 'compound', { withSpacing: true }),
      reference('strengthen', 'strengthen', { withSpacing: true }), reference('strengthen-unavailable', 'strengthen-unavailable')],
    requirements: [
      { id: 'compound-finding', kind: 'preserve_finding', label: '复合征象整句判读', tendencyId: ids.compound,
        criterion: '先按原标注确认左半区的同一目标，再在相同窗设核对椭圆形或分叶状、清楚边界、无毛刺及分叶可能性。' },
      { id: 'compound-diameter', kind: 'measurement_range', label: '已确认的工程长径区间', tendencyId: ids.compound,
        metric: 'max_axial_diameter', lower: 17.6, upper: 19, unit: 'mm' },
      { id: 'compound-share', kind: 'batch_share', label: '最终入选复合征象的工程占比', tendencyId: ids.compound,
        targetShare: 0.5, comparator: 'ge', unit: 'fraction' },
      { id: 'strengthen-diameter-delta', kind: 'strengthen_finding', label: '已确认的同灶长径强化量', tendencyId: ids.strengthen,
        criterion: '候选同一病灶的最大轴位长径比原图至少增加 0.5 mm' },
      { id: 'strengthen-visual-only', kind: 'strengthen_finding', label: '同灶可见性主观等级',
        tendencyId: ids['strengthen-unavailable'], criterion: '在相同窗设下由独立阅片者比较同一病灶边界可见性，候选应获得更高等级。' },
    ],
  } });
  const confirmed = workbench.confirm(id, { revision: draft.revision, actor: 'T3 工程样例确认操作者', acknowledge: true });
  const run = await workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'preflight', requestKey: 't3-finding-preflight' });
  if (run.status !== 'completed' || !run.result.modelValid) throw new Error(JSON.stringify(run.diagnostic ?? run.result?.diagnostics));
  const bundle = workbench.handoff(id, run.id, purpose);
  await writeFile(destination, `${JSON.stringify(bundle, null, 2)}\n`, { flag: 'wx' });
} finally {
  store.close();
}
