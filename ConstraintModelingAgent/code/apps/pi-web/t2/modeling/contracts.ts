export type ModelingLocale = "zh-CN" | "zh-TW" | "en";
export type ModelingTab = "requirements" | "evidence" | "handoff" | "feedback" | "history";

export type TaskRecord = {
  id: string;
  config_id: string;
  task_type: string;
  mode: "real" | "fixture";
  revision: number;
  created_at: string;
};

export type Diagnostic = {
  code?: string;
  message?: string;
  severity?: "info" | "warning" | "error";
  [detail: string]: unknown;
};

export type ReadingField = "requestText" | "readingInput" | "readingOutput" | "trainingModel" | "targetCount" | "candidateLimit";
export type RequirementKind = "preserve_finding" | "measurement_range" | "strengthen_finding" | "batch_share" | "clarify";
export type Comparator = "" | "eq" | "ge" | "le";
export type Share = {
  tendencyId?: string;
  targetShare?: number | null;
  comparator?: Comparator;
  tolerance?: number | null;
};
export type Requirement = Share & {
  id: string;
  label: string;
  kind: RequirementKind;
  metric?: string;
  unit?: string;
  lower?: number | null;
  upper?: number | null;
  criterion?: string;
  requestQuote?: string;
};

export type ImageReference = {
  id: string;
  imageRef?: string;
  annotationRef?: string;
  lesionRef?: string;
  modality?: string;
  cancerType?: string;
  scope?: string;
  pixelSpacingMm?: [number | null, number | null] | null;
  npzSha256?: string;
  description?: string;
  applicableTendencyIds: string[];
};

export type TendencyDecision = { tendencyId: string; selected: boolean; applyRewrite?: boolean; text?: string };
export type DefaultStatus = "pending" | "accepted" | "overridden";
export type DefaultValue = {
  id: string;
  label: string;
  field?: string;
  value: unknown;
  status: DefaultStatus;
  confirmedValue?: unknown;
};

export type Config = {
  requestText: string;
  readingInput: string;
  readingOutput: string;
  trainingModel: string;
  targetCount: number | null;
  candidateLimit: number | null;
  augmentationMode: string | null;
  distribution: Share | null;
  references: ImageReference[];
  requirements: Requirement[];
  tendencyDecisions: TendencyDecision[];
  defaults: DefaultValue[];
  defaultValues: Record<string, unknown>;
  feedbackResolutions: { feedbackId: string; text: string }[];
};

export type SourceType = "literature" | "doctor" | "user";
export type LocationSuggestion = {
  status: "proposed" | "clarification_required";
  suggestedText: string | null;
  reason?: string;
  proposedBy?: string;
  rationale?: string | null;
};
export type Tendency = {
  id: string;
  sourceType: SourceType;
  sourceRef: string | { locator?: string; uri?: string | null; [key: string]: unknown };
  originalText: string;
  originalFragments?: unknown[];
  context?: Record<string, unknown>;
  tags?: string[];
  provenance?: unknown;
  retention?: unknown;
  approval?: { medicalQualityApproved?: boolean; text?: string; image?: string; [key: string]: unknown };
  figures?: { status: string; paired?: unknown[]; [key: string]: unknown };
  locationSuggestion?: LocationSuggestion | null;
};

export type EvidenceImport = {
  name: string;
  source_digest: string;
  batchId: string | null;
  diagnostics: Diagnostic[];
  documents: unknown[];
};

export type ProposalConflict =
  | { id: string; kind: "field"; key: ReadingField | "distribution"; current: unknown; proposed: unknown }
  | { id: string; kind: "requirement"; key: string; current: Requirement | null; proposed: Requirement | null };

export type Confirmation = { id: string; actor: string; actor_source: "local_operator" | "operator_supplied"; confirmed_at: string };
export type Snapshot = {
  config_digest: string;
  config_revision: number;
  confirmed_values: Config;
  tendencies: Tendency[];
  feedback_refs: string[];
  [key: string]: unknown;
};
export type Revision = { revision: number; parent_revision: number | null; created_at: string; confirmation_id: string | null };

export type RunStatus = "running" | "completed" | "stopped" | "failed";
export type RunSummary = {
  id: string;
  task_id: string;
  config_revision: number;
  purpose: "modeling" | "preflight";
  status: RunStatus;
  diagnostic: Diagnostic | null;
  restart_run_id: string | null;
  started_at: string;
  finished_at: string | null;
};
export type VersionBinding = {
  task_id: string;
  config_id: string;
  config_revision: number;
  config_digest: string;
  run_id: string;
  evidence_version: string;
  model_version: string;
  rules_version: string;
};
export type CapabilityStatus = "pass" | "pending" | "unsupported";
export type CapabilityOutcome = "numeric_candidate_found" | "candidate_pending_independent_review" | "no_feasible_candidate_within_budget" | "unavailable";
export type CapabilityPair = { tendencyId: string; referenceId: string | null };
export type CapabilityProof = CapabilityPair & {
  status: CapabilityOutcome;
  independentFindingReviewPending: boolean;
  sliceSha256: string;
  lesionId: string;
  lesionLabel: number;
};
export type CapabilityReport = {
  sha256: string;
  source_sha256: string;
  source_purpose: "review" | "preflight";
  disposition: "pass" | "partial" | "unsupported" | "engineering_only";
  outcomes: Partial<Record<CapabilityOutcome, number>>;
  coverage: {
    required: CapabilityPair[];
    proven: CapabilityProof[];
    missing: CapabilityPair[];
  };
  scope: { method: string };
  received_at: string;
};
export type ModelRule = { id: string; tendencyId?: string; tendency_id?: string; [key: string]: unknown };
export type RunResult = {
  modelValid: boolean;
  capabilityStatus: CapabilityStatus;
  model: unknown;
  rules: ModelRule[];
  diagnostics: Diagnostic[];
};
export type RunDetail = RunSummary & {
  snapshot: Snapshot;
  result: RunResult | null;
  binding: VersionBinding | null;
  capability_status: CapabilityStatus | null;
  capability_reports: CapabilityReport[];
  current_capability_report_sha256: string | null;
  generation_ready: boolean;
};

export type ReviewOutcome = "rules_aligned" | "difference_remains" | "needs_review";
export type ReviewReport = {
  id: string;
  report_ref: string;
  outcome: ReviewOutcome;
  notes: string;
  binding: VersionBinding;
  reported_at: string;
};
export type Recheck = {
  id: string;
  run_id: string;
  recheck_binding: VersionBinding;
  previous_review_binding: VersionBinding;
  previous_rules: ModelRule[];
  new_rules: ModelRule[];
  resolution: string;
  reports: ReviewReport[];
};
export type Feedback = {
  id: string;
  report_ref: string;
  candidate_ref: string;
  tendency_id: string;
  original_text: string;
  rule_id: string | null;
  difference: string;
  generation_binding: VersionBinding;
  reviewed_binding: VersionBinding;
  draft_revision: number;
  reported_at: string;
  rechecks: Recheck[];
};

export type TaskDetail = {
  task: TaskRecord;
  revision: number;
  readOnly: boolean;
  config: Config;
  tendencies: Tendency[];
  background: Tendency[];
  imports: EvidenceImport[];
  proposalConflicts?: ProposalConflict[];
  proposalDiagnostics?: Diagnostic[];
  confirmation: Confirmation | null;
  snapshot: Snapshot | null;
  issues: Diagnostic[];
  history: Revision[];
  runs: RunSummary[];
  feedback: Feedback[];
};

export type DefaultEdit = { status: DefaultStatus; value: string };
export type Draft = {
  revision: number;
  config: Config;
  defaults: Record<string, DefaultEdit>;
};
