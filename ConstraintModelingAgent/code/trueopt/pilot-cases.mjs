import inputs from "./fixtures/pilot-input.json" with { type: "json" };

const integerCount = (value) => Number.isSafeInteger(value) && value >= 0;
const number = (id, value) => ({ id, kind: "number", value: String(value) });
const ref = (id, symbolId, indices = []) => ({ id, kind: "symbol", symbolId, indices });

function problem(title, mode) {
  return {
    schemaVersion: "0.6", mode, title,
    sets: [], parameters: [], variables: [], expressions: [], constraints: [], data: [], views: [],
  };
}

export function countModel({ targetCount, candidateLimit }, rounds) {
  const index = { name: "r", setId: "rounds" };
  const data = (id, targetSymbolId, value, targetIndices = []) => ({ id, targetSymbolId, targetIndices, value, forEach: [] });
  return {
    ...problem("F09 · 跨轮候选额度与交付缺口", "instance"),
    sets: [{ id: "rounds", latex: "R", lower: "one", upper: "roundCount" }],
    parameters: [
      { id: "target", latex: "T", indices: [], unit: "pair" },
      { id: "candidateLimit", latex: "C", indices: [], unit: "candidate" },
      { id: "qualifiedSelected", latex: "s", indices: [index], unit: "pair" },
    ],
    variables: [
      {
        id: "generated", latex: "g", indices: [index], domain: "integer",
        lower: "zero", upper: "limit", unit: "candidate",
        domainRationale: { kind: "indivisible_count", evidence: "F09：每轮按候选份数计量。" },
      },
      {
        id: "shortfall", latex: "h", indices: [], domain: "integer",
        lower: "zero", upper: "targetCount", unit: "pair",
        domainRationale: { kind: "indivisible_count", evidence: "F09：缺口按尚需的合格图文对数计量。" },
      },
    ],
    expressions: [
      number("zero", 0), number("one", 1), number("roundCount", rounds.length),
      number("targetCount", targetCount), number("limit", candidateLimit),
      { id: "r", kind: "index", name: index.name },
      ref("targetRef", "target"), ref("limitRef", "candidateLimit"), ref("shortfallRef", "shortfall"),
      ref("generatedInRound", "generated", ["r"]), ref("selectedInRound", "qualifiedSelected", ["r"]),
      { id: "generatedTotal", kind: "sum", binder: index, body: "generatedInRound" },
      { id: "selectedTotal", kind: "sum", binder: index, body: "selectedInRound" },
      { id: "selectedPlusShortfall", kind: "add", left: "selectedTotal", right: "shortfallRef" },
      ...rounds.flatMap(({ selected }, i) => [number(`round${i + 1}`, i + 1), number(`selected${i + 1}`, selected)]),
    ],
    objective: { sense: "min", expression: "shortfallRef" },
    constraints: [
      { id: "cumulativeCandidateLimit", left: "generatedTotal", relation: "le", right: "limitRef", forEach: [] },
      { id: "roundSelectionBound", left: "selectedInRound", relation: "le", right: "generatedInRound", forEach: [index] },
      { id: "deliveryShortfall", left: "selectedPlusShortfall", relation: "ge", right: "targetRef", forEach: [] },
    ],
    data: [
      data("targetData", "target", "targetCount"), data("limitData", "candidateLimit", "limit"),
      ...rounds.map((_, i) => data(`selectedData${i + 1}`, "qualifiedSelected", `selected${i + 1}`, [`round${i + 1}`])),
    ],
  };
}

function diagnostic(code, path, message) {
  return { severity: "error", code, path, message };
}

export function verifyCountHistory({ targetCount, candidateLimit }, rounds) {
  const diagnostics = [];
  if (!integerCount(targetCount) || !integerCount(candidateLimit)) {
    diagnostics.push(diagnostic("invalid_count_limits", "/requirementSnapshot", "目标和候选上限须是非负安全整数。"));
  }
  const totals = { generated: 0, selected: 0 };
  for (const [index, { generated, selected }] of rounds.entries()) {
    if (!integerCount(generated) || !integerCount(selected) || selected > generated) {
      diagnostics.push(diagnostic("invalid_round_counts", `/rounds/${index}`, "生成数和入选数须是非负安全整数，且当轮入选数不得超过当轮候选数。"));
      continue;
    }
    totals.generated += generated;
    totals.selected += selected;
  }
  if (diagnostics.length) return { status: "invalid", diagnostics };
  if (!integerCount(totals.generated) || !integerCount(totals.selected)) {
    return { status: "invalid", diagnostics: [diagnostic("unsafe_count_total", "/rounds", "累计数超过安全整数范围。")] };
  }
  if (totals.generated > candidateLimit) {
    diagnostics.push(diagnostic("candidate_limit_exceeded", "/rounds", "各轮候选累计超过本任务上限。"));
  }
  const shortfall = Math.max(0, targetCount - totals.selected);
  const remaining = candidateLimit - totals.generated;
  let status = "needs_more_if_material_available";
  if (diagnostics.length) status = "invalid";
  else if (shortfall === 0) status = "target_reached";
  else if (remaining === 0) status = "candidate_limit_reached";
  return {
    status, diagnostics, cumulativeCandidates: totals.generated, cumulativeSelected: totals.selected,
    shortfall, remainingCandidateAllowance: remaining,
  };
}

function measurementModel() {
  return {
    ...problem("MED03 · 候选病灶外部长径观测区间", "template"),
    parameters: [
      { id: "observedDiameter", latex: "d", indices: [], unit: "mm" },
      { id: "confirmedLower", latex: "a", indices: [], unit: "mm" },
      { id: "confirmedUpper", latex: "b", indices: [], unit: "mm" },
    ],
    expressions: [ref("dRef", "observedDiameter"), ref("aRef", "confirmedLower"), ref("bRef", "confirmedUpper")],
    constraints: [
      { id: "confirmedLowerBound", left: "aRef", relation: "le", right: "dRef", forEach: [] },
      { id: "confirmedUpperBound", left: "dRef", relation: "le", right: "bRef", forEach: [] },
    ],
  };
}

export function diagnoseDiameterRule(snapshot, { measurement, bounds: { lowerMm, upperMm } }) {
  const diagnostics = [];
  if (!snapshot.confirmationEventRef) {
    diagnostics.push(diagnostic("measurement_unconfirmed", "/requirementSnapshot/confirmationEventRef", "等待实际任务逐项确认。"));
  }
  if (measurement.unit !== "mm") {
    diagnostics.push(diagnostic("invalid_measurement_unit", "/verificationRules/measurement/unit", "本示例的区间与测量值以毫米为单位。"));
  }
  if (!Number.isFinite(lowerMm) || !Number.isFinite(upperMm)) {
    diagnostics.push(diagnostic("missing_confirmed_interval", "/verificationRules/bounds", "任务需确认实际区间的两个端点。"));
  } else if (lowerMm > upperMm) {
    diagnostics.push(diagnostic("inverted_measurement_interval", "/verificationRules/bounds", "区间下界大于上界。"));
  } else if (lowerMm < 0) {
    diagnostics.push(diagnostic("negative_measurement_interval", "/verificationRules/bounds", "长径区间不得为负。"));
  }

  for (const [field, code, message] of [
    ["scope", "missing_measurement_scope", "待确认轴位切片及量测覆盖范围。"],
    ["sourceImageRef", "missing_source_image", "待提供参考影像。"],
    ["sourceAnnotationRef", "missing_source_lesion_annotation", "待提供源影像病灶标注。"],
    ["candidateImageRef", "missing_candidate_image", "待生成候选影像。"],
    ["candidateAnnotationRef", "missing_candidate_lesion_annotation", "待生成候选同病灶标注。"],
  ]) {
    if (!measurement[field]) diagnostics.push(diagnostic(code, `/verificationRules/measurement/${field}`, message));
  }
  const spacing = measurement.pixelSpacingMm;
  if (spacing == null) {
    diagnostics.push(diagnostic("missing_physical_spacing", "/verificationRules/measurement/pixelSpacingMm", "待提供候选轴位像素的物理间距。"));
  } else if (!Array.isArray(spacing) || spacing.length !== 2 || spacing.some((value) => !Number.isFinite(value) || value <= 0)) {
    diagnostics.push(diagnostic("invalid_physical_spacing", "/verificationRules/measurement/pixelSpacingMm", "物理间距须提供两轴且各为有限正值。"));
  }
  return diagnostics;
}

export function pilotCases() {
  const counts = inputs.counts.requirementSnapshot;
  const rounds = inputs.counts.rounds;
  const countCase = {
    model: countModel(counts, rounds),
    context: {
      caseId: "f09-a05-acceptance-counts",
      requirementSnapshot: counts,
      evidence: inputs.counts.evidence,
      verificationRules: {
        revision: "f09-count-v1",
        evidenceIds: ["F09", "A05"],
        candidateCountBasis: "全部轮次候选，包括与原图内容相同的候选。",
        selectionCountBasis: "各轮新增的合格入选图文对；验收输入提供汇总数。",
      },
      rounds,
      assessment: verifyCountHistory(counts, rounds),
    },
  };
  const med03 = inputs.med03;
  const medCase = {
    model: measurementModel(),
    context: {
      caseId: "med03-lesion-size-template",
      requirementSnapshot: med03.requirementSnapshot,
      evidence: [med03.evidence],
      verificationRules: med03.verificationRules,
      assessment: {
        status: "pending_confirmation_and_inputs",
        diagnostics: diagnoseDiameterRule(med03.requirementSnapshot, med03.verificationRules),
      },
    },
  };
  const revisedRule = structuredClone(medCase);
  revisedRule.context.verificationRules.revision = "pilot-rule-2";
  revisedRule.context.verificationRules.measurement.requireSourceLesionCorrespondence = true;
  const revisedEvidence = structuredClone(revisedRule);
  revisedEvidence.context.evidence.push(med03.supplementalEvidence);
  return { countCase, medCase, revisedRule, revisedEvidence };
}
