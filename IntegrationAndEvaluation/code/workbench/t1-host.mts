import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { ExtractionStore } from '../../../FeatureExtractorAgent/code/packages/agent/src/extraction-store.ts';
import { RunStore } from '../../../FeatureExtractorAgent/code/packages/agent/src/store.ts';
import { buildApp } from '../../../FeatureExtractorAgent/code/apps/server/src/app.ts';
import { readScopeCatalog } from '../../../FeatureExtractorAgent/code/apps/server/src/catalog-config.ts';
import { WorkbenchSources } from '../../../FeatureExtractorAgent/code/apps/server/src/workbench.ts';
import { WorkbenchWorkflow } from '../../../FeatureExtractorAgent/code/apps/server/src/workflow.ts';
import { configuredWorkflowRunner } from '../../../FeatureExtractorAgent/code/apps/server/src/workflow-runner.ts';

const dataDir = process.argv[2]!;
await mkdir(dataDir, { recursive: true, mode: 0o700 });
const database = join(dataDir, 't1.sqlite');
const store = new RunStore(database);
const extraction = new ExtractionStore(database);
let runner, modelUnavailableReason;
try { runner = configuredWorkflowRunner(); }
catch { modelUnavailableReason = 'server_model_configuration_invalid'; }
const sources = new WorkbenchSources(undefined, undefined, { allowMissingHistoricalOutputs: true });
const workflow = new WorkbenchWorkflow(extraction, { directory: join(dataDir, 'workbench'), sources,
  catalogProvider: () => readScopeCatalog().catalog, runner, modelUnavailableReason });
const app = buildApp(store, sources, workflow);
let closing = false;
async function shutdown() {
  if (closing) return;
  closing = true;
  try { await app.close(); }
  finally {
    extraction.close();
    store.close();
    if (process.connected) process.disconnect?.();
  }
}
process.once('disconnect', () => void shutdown());
process.once('SIGTERM', () => void shutdown());
process.once('SIGINT', () => void shutdown());

try {
  const origin = await app.listen({ host: '127.0.0.1', port: 0 });
  process.send?.({ origin });
} catch (error) {
  const reason = error && typeof error === 'object' && 'code' in error && error.code === 'workbench_source_unavailable'
    ? 't1_registered_sources_unavailable' : 't1_service_start_failed';
  process.send?.({ error: reason });
  await shutdown();
  process.exitCode = 1;
}
