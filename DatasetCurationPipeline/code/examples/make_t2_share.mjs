// Use the T2 workbench to bind a known synthetic finding and a batch share.
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { WorkbenchStore } from '../../../ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from '../../../ConstraintModelingAgent/code/src/workbench.mjs';

const [destination, slice] = process.argv.slice(2);
if (!destination || !slice) throw new Error('usage: node examples/make_t2_share.mjs OUTPUT SOURCE_NPZ');
const digest = createHash('sha256').update(await readFile(slice)).digest('hex');
const store = new WorkbenchStore(':memory:');
try {
  const workbench = new Workbench({ store });
  let draft = workbench.createTask({ mode: 'fixture', taskType: '读片图文对数据增广',
    requestText: '工程样例。对合成轴位 CT 参考切片做局部增广。' });
  const { id } = draft.task;
  draft = await workbench.addSource(id, {
    revision: draft.revision, sourceType: 'user', sourceRef: { locator: 'T4 合成轮廓和边缘工程验收' },
    text: '同一合成病灶呈椭圆形，边界清楚。', modality: 'CT', diseaseOrLesion: '合成结节',
    sequenceOrPhase: '单张轴位切片', applicability: '同一合成切片中有标注的目标病灶，原图与候选使用相同窗设。',
  });
  const tendencyId = draft.tendencies[0].id;
  draft = workbench.save(id, { revision: draft.revision, config: {
    defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
    readingInput: '合成 CT 单张轴位切片', readingOutput: '征象短句', trainingModel: '工程示例模型',
    targetCount: 2, candidateLimit: 3,
    references: [{ id: 'share-ellipse', imageRef: 'fixture://slice/t4-share', annotationRef: 'fixture://mask/t4-share',
      lesionRef: 'share-lesion', modality: 'CT', cancerType: '合成结节', scope: '单张轴位切片',
      applicableTendencyIds: [tendencyId], pixelSpacingMm: [0.84, 0.75], npzSha256: digest }],
    requirements: [{ id: 'ellipse-and-edge', kind: 'preserve_finding', label: '已知合成轮廓与边界', tendencyId,
      criterion: '在相同窗设下复核合成的椭圆形和清楚边界，拟合椭圆交并比至少为 0.8，标注边缘相邻强度差中位数至少为 25。' },
    { id: 'ellipse-share', kind: 'batch_share', label: '合成征象的工程占比', tendencyId,
      targetShare: 0.5, comparator: 'ge', unit: 'fraction' }],
  } });
  const confirmed = workbench.confirm(id, { revision: draft.revision, actor: 'T4 工程验收确认操作者', acknowledge: true });
  const run = await workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'preflight', requestKey: 't4-positive-share' });
  if (run.status !== 'completed' || !run.result.modelValid) throw new Error(JSON.stringify(run.diagnostic ?? run.result?.diagnostics));
  const bundle = workbench.handoff(id, run.id, 'preflight');
  await writeFile(destination, `${JSON.stringify(bundle, null, 2)}\n`, { flag: 'wx' });
} finally {
  store.close();
}
