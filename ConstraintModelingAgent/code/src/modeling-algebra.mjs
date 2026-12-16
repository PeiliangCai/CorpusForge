function problem() {
  const document = {
    schemaVersion: '0.6', mode: 'template', title: '读片图文对的局部增广与跨轮入选',
    description: '已确认数值、外部候选观测量和跨轮计数的代数模型。T3 提供各局部变形参数的许可范围，T4 独立复测。',
    sets: [], parameters: [], variables: [], expressions: [], predicates: [], constraints: [], data: [], views: [],
  };
  const addExpression = (id, values) => {
    document.expressions.push({ id, ...values });
    return id;
  };
  const number = (id, value) => addExpression(id, { kind: 'number', value: String(value) });
  const expression = (id, kind, left, right) => addExpression(id, { kind, left, right });
  const reference = (id, symbolId, indices = []) => addExpression(id, { kind: 'symbol', symbolId, indices });
  const data = (id, targetSymbolId, value, targetIndices = []) => {
    document.data.push({ id: `${id}Data`, targetSymbolId, targetIndices, forEach: [], value: number(`${id}Value`, value) });
  };
  const parameter = (id, latex, unit, value, indices = [], coordinates = []) => {
    document.parameters.push({ id, latex, indices, ...(unit && { unit }) });
    if (value !== undefined) data(id, id, value, coordinates);
    return indices.length && !coordinates.length ? id : reference(`${id}Ref`, id, coordinates);
  };
  const constraint = (id, left, relation, right, where) => {
    document.constraints.push({ id, left, relation, right, forEach: [], ...(where && { where }) });
    return id;
  };
  return { document, addExpression, number, expression, parameter, constraint, reference, data };
}

export function compileAlgebra(rules) {
  const { document, addExpression, number, expression, parameter, constraint, reference, data } = problem();
  const zero = number('zero', 0);
  const one = number('one', 1);
  const coordinate = { name: 'j', setId: 'deformationCoordinates' };
  const j = addExpression('deformationCoordinate', { kind: 'index', name: coordinate.name });
  const coordinateCount = parameter('deformationCoordinateCount', 'm', '1');
  const thetaLower = parameter('deformationLower', '\\ell', undefined, undefined, [coordinate], [j]);
  const thetaUpper = parameter('deformationUpper', 'u', undefined, undefined, [coordinate], [j]);
  document.sets.push({ id: coordinate.setId, latex: 'J', lower: one, upper: coordinateCount });
  document.variables.push({
    id: 'localDeformation', latex: '\\theta', displayName: 'T3 局部空间变形参数', indices: [coordinate],
    domain: 'real', lower: thetaLower, upper: thetaUpper, semanticTags: ['local_deformation', 'T3_method_defined_bounds'],
    domainRationale: { kind: 'divisible_quantity', evidence: '连续的局部空间变形量；各分量的范围和单位由 T3 所选方法及素材许可域给出。' },
  });

  const count = rules.find(({ kind }) => kind === 'task_counts');
  let selectedTotal;
  if (count) {
    const target = parameter('targetPairs', 'T', '1', count.targetCount);
    const limit = parameter('candidateCap', 'C', '1', count.candidateLimit);
    const generatedBefore = parameter('generatedBeforeRound', 'G', '1');
    const generatedThisRound = parameter('generatedThisRound', 'g', '1');
    const selectedBefore = parameter('selectedBeforeRound', 'S', '1');
    const selectedThisRound = parameter('selectedThisRound', 's', '1');
    const generatedTotal = expression('generatedTotal', 'add', generatedBefore, generatedThisRound);
    selectedTotal = expression('selectedTotal', 'add', selectedBefore, selectedThisRound);
    for (const [id, ref] of Object.entries({ generatedBefore, generatedThisRound, selectedBefore, selectedThisRound })) {
      constraint(`${id}Nonnegative`, ref, 'ge', zero);
    }
    constraint('cumulativeCandidateCap', generatedTotal, 'le', limit);
    constraint('previousSelectionLimitedByCandidates', selectedBefore, 'le', generatedBefore);
    constraint('roundSelectionLimitedByCandidates', selectedThisRound, 'le', generatedThisRound);
    const gap = expression('deliveryGapRaw', 'subtract', target, selectedTotal);
    const magnitude = addExpression('deliveryGapMagnitude', { kind: 'function', function: 'abs', operand: gap });
    const positivePartTwice = expression('positiveDeliveryGapTwice', 'add', gap, magnitude);
    const shortfall = expression('deliveryShortfall', 'divide', positivePartTwice, number('two', 2));
    document.objective = { sense: 'min', expression: shortfall };
    count.algebraicConstraints = ['cumulativeCandidateCap', 'previousSelectionLimitedByCandidates', 'roundSelectionLimitedByCandidates'];
    count.algebraicObjective = 'deliveryShortfall';
  }

  const measures = rules.filter(({ kind }) => kind === 'measurement_range');
  if (measures.length) {
    const axis = { name: 'i', setId: 'diameterRules' };
    document.sets.push({ id: axis.setId, latex: 'I', lower: one, upper: number('diameterRuleCount', measures.length) });
    const measuredDiameter = parameter('observedAxialDiameter', 'd', 'mm', undefined, [axis]);
    const lowerDiameter = parameter('diameterLower', 'a', 'mm', undefined, [axis]);
    const upperDiameter = parameter('diameterUpper', 'b', 'mm', undefined, [axis]);
    for (const [index, rule] of measures.entries()) {
      const n = index + 1;
      const coordinate = [number(`diameterRule${n}`, n)];
      const d = reference(`observedDiameter${n}`, measuredDiameter, coordinate);
      const lower = reference(`lowerDiameter${n}`, lowerDiameter, coordinate);
      const upper = reference(`upperDiameter${n}`, upperDiameter, coordinate);
      data(`diameterLower${n}`, lowerDiameter, rule.interval.lower, coordinate);
      data(`diameterUpper${n}`, upperDiameter, rule.interval.upper, coordinate);
      rule.algebraicConstraints = [constraint(`diameterLowerBound${n}`, lower, 'le', d), constraint(`diameterUpperBound${n}`, d, 'le', upper)];
      Object.assign(rule.observation, { symbolId: measuredDiameter, indices: [n] });
    }
  }

  const shares = rules.filter(({ kind }) => kind === 'batch_share');
  if (shares.length && selectedTotal) {
    document.predicates.push({ id: 'hasSelectedPairs', kind: 'comparison', left: selectedTotal, relation: 'gt', right: zero });
    const axis = { name: 'k', setId: 'batchShareRules' };
    document.sets.push({ id: axis.setId, latex: 'K', lower: one, upper: number('shareRuleCount', shares.length) });
    const matchingId = parameter('selectedMatchingTendency', 'M', '1', undefined, [axis]);
    const shareId = parameter('targetShare', 'p', '1', undefined, [axis]);
    const toleranceId = shares.some(({ tolerance }) => tolerance > 0)
      ? parameter('shareTolerance', '\\varepsilon', '1', undefined, [axis]) : null;
    for (const [index, rule] of shares.entries()) {
      const n = index + 1;
      const coordinate = [number(`shareRule${n}`, n)];
      const matching = reference(`selectedMatching${n}`, matchingId, coordinate);
      const share = reference(`confirmedShare${n}`, shareId, coordinate);
      data(`targetShare${n}`, shareId, rule.targetShare, coordinate);
      if (toleranceId) data(`shareTolerance${n}`, toleranceId, rule.tolerance, coordinate);
      const where = 'hasSelectedPairs';
      rule.algebraicConstraints = [
        constraint(`matchingNonnegative${n}`, matching, 'ge', zero),
        constraint(`matchingWithinSelected${n}`, matching, 'le', selectedTotal),
      ];
      if (rule.tolerance === 0) {
        const targetMatches = expression(`targetMatches${n}`, 'multiply', share, selectedTotal);
        rule.algebraicConstraints.push(constraint(`selectedShareBoundary${n}`, matching, rule.comparator, targetMatches, where));
      } else {
        const tolerance = reference(`confirmedTolerance${n}`, toleranceId, coordinate);
        if (rule.comparator !== 'le') {
          const lower = expression(`lowerShare${n}`, 'subtract', share, tolerance);
          const matches = expression(`lowerShareTimesSelected${n}`, 'multiply', lower, selectedTotal);
          rule.algebraicConstraints.push(constraint(`selectedShareLowerBound${n}`, matching, 'ge', matches, where));
        }
        if (rule.comparator !== 'ge') {
          const upper = expression(`upperShare${n}`, 'add', share, tolerance);
          const matches = expression(`upperShareTimesSelected${n}`, 'multiply', upper, selectedTotal);
          rule.algebraicConstraints.push(constraint(`selectedShareUpperBound${n}`, matching, 'le', matches, where));
        }
      }
      rule.algebraicGuard = where;
      rule.numeratorSymbol = { symbolId: matchingId, indices: [n] };
    }
  }
  return document;
}
