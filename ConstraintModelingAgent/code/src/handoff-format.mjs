import { configurationIssues, digest, isObject, WorkbenchError } from './workbench-config.mjs';

export const SNAPSHOT_SCHEMA = 't2-confirmed-config-1';
export const HANDOFF_SCHEMA = 't2-handoff-1';

export function isEngineeringSource(item) {
  const provenance = item?.provenance ?? item;
  const source = typeof item?.sourceRef === 'string' ? item.sourceRef : item?.sourceRef?.uri;
  return Boolean(provenance?.engineeringOnly || provenance?.engineering_only || provenance?.fixture || provenance?.controlledFixture
    || provenance?.controlled_fixture || ['fixture', 'controlled_fixture', 'example', 'synthetic'].includes(provenance?.origin)
    || [source, item?.imageRef, item?.annotationRef].some((ref) => /^(?:fixture|synthetic|example):\/\//i.test(ref)));
}

export function hasEngineeringEvidence(evidence) {
  return [...evidence.tendencies, ...(evidence.unselected_tendencies ?? []), ...evidence.background,
    ...evidence.imports.flatMap((item) => [item, ...(item.documents ?? [])]),
    ...(evidence.confirmed_values?.references ?? [])].some(isEngineeringSource);
}

export function snapshotDigest(snapshot) {
  const { config_digest: _digest, confirmation_event_refs: _events, ...content } = snapshot;
  return digest(content);
}

export function makeSnapshot(task, revision, event) {
  const { values, tendencies, background, imports, feedbackReports } = revision.content;
  const selected = new Set(values.tendencyDecisions.filter((item) => item.selected).map((item) => item.tendencyId));
  const snapshot = {
    schema_version: SNAPSHOT_SCHEMA,
    task_id: task.id,
    task_type: task.task_type,
    input_references: {
      reading_input: values.readingInput, reading_output: values.readingOutput,
      reference_images: values.references,
    },
    config_id: task.config_id,
    config_revision: revision.revision,
    confirmed_values: values,
    mode: task.mode,
    tendencies: tendencies.filter((item) => selected.has(item.id)),
    unselected_tendencies: tendencies.filter((item) => !selected.has(item.id)),
    background,
    imports,
    feedback_refs: feedbackReports.map(({ id }) => id),
    feedback_reports: feedbackReports,
    confirmation_event_refs: event ? [event.id] : [],
  };
  return { ...snapshot, config_digest: snapshotDigest(snapshot) };
}

export function versionBinding(run) {
  const snapshot = run.snapshot;
  const { config_digest, config_revision, config_id, task_id } = snapshot;
  return {
    task_id, config_id, config_revision, config_digest, run_id: run.id,
    evidence_version: digest({
      tendencies: snapshot.tendencies, unselected_tendencies: snapshot.unselected_tendencies,
      background: snapshot.background, imports: snapshot.imports,
    }),
    model_version: digest({ config_digest, model: run.result.model }),
    rules_version: digest({ config_digest, rules: run.result.rules }),
  };
}

export function isGenerationReady(run, capabilityStatus = run.result.capabilityStatus) {
  return run.purpose === 'modeling' && run.snapshot.mode === 'real' && !hasEngineeringEvidence(run.snapshot)
    && run.result.modelValid === true && capabilityStatus === 'pass' && !isEngineeringSource(run.result);
}

export function packageHandoff(run, confirmation, purpose) {
  const payload = {
    schema_version: HANDOFF_SCHEMA,
    purpose,
    mode: run.snapshot.mode,
    engineering_only: run.snapshot.mode === 'fixture',
    run: { id: run.id, purpose: run.purpose, finished_at: run.finished_at },
    binding: versionBinding(run),
    snapshot: run.snapshot,
    confirmation,
    artifacts: run.result,
    generation_ready: purpose === 'dispatch' && isGenerationReady(run),
  };
  return sealHandoff(payload);
}

export function sealHandoff(payload) {
  return { ...payload, bundle_digest: digest(payload) };
}

export function serializeHandoff(bundle, pretty = false) {
  return Buffer.from(pretty ? `${JSON.stringify(bundle, null, 2)}\n` : JSON.stringify(bundle));
}

export function invalidHandoff() {
  return new WorkbenchError(422, 'invalid_handoff', '交接包内容、确认事件与版本摘要不一致。');
}

export function matchingConfirmation(snapshot, event) {
  return isObject(event) && typeof event.id === 'string' && event.id.length > 0
    && Boolean(event.actor && event.confirmed_at)
    && event.type === (snapshot.mode === 'fixture' ? 'fixture_preflight_confirmed' : 'confirmed')
    && event.task_id === snapshot.task_id && event.config_id === snapshot.config_id
    && event.config_revision === snapshot.config_revision && event.config_digest === snapshot.config_digest
    && event.mode === snapshot.mode && Array.isArray(snapshot.confirmation_event_refs)
    && snapshot.confirmation_event_refs.length === 1 && snapshot.confirmation_event_refs[0] === event.id;
}

export function parseHandoff(source) {
  try {
    const bundle = typeof source === 'string' || source instanceof Uint8Array ? JSON.parse(String(Buffer.from(source))) : source;
    const { bundle_digest, ...body } = bundle;
    const { snapshot, confirmation, run, artifacts, binding } = body;
    const purposeValid = ['review', 'preflight', 'dispatch'].includes(body.purpose);
    const runPurpose = snapshot.mode === 'fixture' ? 'preflight' : 'modeling';
    if (body.schema_version !== HANDOFF_SCHEMA || !purposeValid || digest(body) !== bundle_digest
      || snapshot.schema_version !== SNAPSHOT_SCHEMA || !['fixture', 'real'].includes(snapshot.mode)
      || body.mode !== snapshot.mode || body.engineering_only !== (snapshot.mode === 'fixture')
      || run.purpose !== runPurpose || snapshotDigest(snapshot) !== snapshot.config_digest
      || !matchingConfirmation(snapshot, confirmation) || configurationIssues(snapshot.confirmed_values).length
      || digest(versionBinding({ id: run.id, snapshot, result: artifacts })) !== digest(binding)
      || (body.purpose === 'preflight' && !body.engineering_only)) {
      throw invalidHandoff();
    }
    return { ...body, bundle_digest };
  } catch (error) {
    if (error instanceof WorkbenchError) throw error;
    throw invalidHandoff();
  }
}

export function requireHandoffConsumer(consumer) {
  if (!['T3', 'T4'].includes(consumer)) throw new WorkbenchError(422, 'invalid_consumer', '请选择 T3 或 T4 读取方式。');
}

export function viewHandoff(payload, { consumer, purpose = 'review', expectedBinding, capabilityEvidence } = {}) {
  if (!['review', 'preflight', 'dispatch'].includes(purpose)
    || (purpose !== 'review' && payload.purpose !== purpose)
    || (purpose === 'dispatch' && !payload.generation_ready)) {
    throw new WorkbenchError(422, 'handoff_purpose_mismatch', '该交接包不可用于请求的处理环节。');
  }
  const binding = { ...payload.binding, bundle_digest: payload.bundle_digest };
  if (expectedBinding && Object.keys(expectedBinding).some((key) => expectedBinding[key] !== binding[key])) {
    throw new WorkbenchError(409, 'handoff_binding_mismatch', '交接包与预期的任务或版本不一致。');
  }
  return {
    consumer,
    binding,
    purpose: payload.purpose,
    engineeringOnly: payload.engineering_only,
    generationReady: purpose === 'dispatch' && payload.generation_ready,
    snapshot: payload.snapshot,
    model: payload.artifacts.model,
    rules: payload.artifacts.rules,
    diagnostics: payload.artifacts.diagnostics,
    modelValid: payload.artifacts.modelValid,
    capabilityStatus: capabilityEvidence ? 'pass' : payload.artifacts.capabilityStatus,
    ...(capabilityEvidence && { capabilityEvidence, dispatchScope: capabilityEvidence.scope }),
  };
}

export function readSourceHandoff(source, { consumer, purpose = 'review', expectedBinding } = {}) {
  requireHandoffConsumer(consumer);
  const payload = parseHandoff(source);
  if (Object.hasOwn(payload, 'capability_evidence') || payload.generation_ready !== false
    || !['review', 'preflight'].includes(payload.purpose) || payload.purpose !== purpose) {
    throw invalidHandoff();
  }
  return viewHandoff(payload, { consumer, purpose, expectedBinding });
}
