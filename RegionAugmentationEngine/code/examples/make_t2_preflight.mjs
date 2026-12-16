// Ask the actual T2 workbench to create and validate a fixture-purpose handoff.
import { writeFile } from 'node:fs/promises';
import { WorkbenchStore } from '../../../ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from '../../../ConstraintModelingAgent/code/src/workbench.mjs';

const [destination] = process.argv.slice(2);
if (!destination) throw new Error('usage: node examples/make_t2_preflight.mjs OUTPUT');
const store = new WorkbenchStore(':memory:');
try {
  const workbench = new Workbench({ store });
  const initial = await workbench.createExample();
  const { id } = initial.task;
  const tendencyId = initial.tendencies[0].id;
  const draft = workbench.save(id, {
    revision: initial.revision,
    config: {
      defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
      requirements: [{ id: 'engineering-mm', label: '工程样例最大轴位长径范围', kind: 'measurement_range',
        tendencyId, metric: 'max_axial_diameter', lower: 17.6, upper: 19, unit: 'mm' }],
    },
  });
  const confirmed = workbench.confirm(id, { revision: draft.revision, actor: 'T3 工程预检操作者', acknowledge: true });
  const run = await workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'preflight', requestKey: 't3-preflight' });
  if (run.status !== 'completed' || !run.result.modelValid) throw new Error(JSON.stringify(run.diagnostic ?? run.result?.diagnostics));
  const bundle = workbench.handoff(id, run.id, 'preflight');
  await writeFile(destination, `${JSON.stringify(bundle, null, 2)}\n`, { flag: 'wx' });
} finally {
  store.close();
}
