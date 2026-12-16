"""Compare the bound rules with the complete tendency and read independent observations."""

import re
from unicodedata import normalize

from ._screening_input import is_number, is_text, read_document, require


OBSERVATION_SCHEMA = "t4-independent-observations-1"
DIAMETER = re.compile(r"最大轴位长径|轴位(?:切片)?最大(?:病灶)?长径|max(?:imum)?[ _-]axial[ _-](?:long[ _-])?diameter", re.I)
_NUMBER = r"\d+(?:\.\d+)?"
_RANGE = re.compile(rf"({_NUMBER})\s*(?:mm|毫米)?\s*(?:至|到|[-–—~]|\bto\b)\s*({_NUMBER})\s*(?:mm|毫米)(?![\w²³^])", re.I)
_STRENGTHEN = re.compile(
    rf"(?:候选(?:图像|图)?同一病灶的最大轴位长径比原图至少增加\s*"
    rf"|candidate max_axial_diameter\s*-\s*source max_axial_diameter\s*>=\s*)({_NUMBER})\s*(?:mm|毫米)[。.]?", re.I,
)
_EXACT_DIAMETER = re.compile(rf"({_NUMBER})\s*(?:mm|毫米)(?![\w²³^])", re.I)
_MILLIMETRE_MEASUREMENT = re.compile(r"以\s*(?:毫米|mm)\s*(?:为\s*单位(?:\s*测量)?|测量)", re.I)
_FEATURES = {
    "oval_shape": re.compile(r"椭圆(?:形|状)?|卵圆(?:形|状)?|\b(?:oval|elliptic(?:al)?|ovoid)(?:[- ]shaped)?\b", re.I),
    "round_shape": re.compile(r"(?<![椭卵])(?:类)?圆形|\bround(?:[- ]shaped)?\b", re.I),
    "irregular_shape": re.compile(r"不规则(?:形|状)|\birregular[- ](?:shape|shaped)\b", re.I),
    "clear_margin": re.compile(r"边(?:界|缘)(?:清楚|清晰)|\b(?:well[- ]defined|clear|distinct|sharp) (?:boundar(?:y|ies)|margins?|edges?)\b", re.I),
    "ill_defined_margin": re.compile(r"边(?:界|缘)(?:不清|模糊|欠清)|\b(?:ill[- ]defined|indistinct|blurred) (?:boundar(?:y|ies)|margins?|edges?)\b", re.I),
    "lobulation": re.compile(r"分叶(?:状|征)?|\blobulat(?:ed|ion|ions)\b", re.I),
    "spiculation": re.compile(r"毛刺(?:状|征)?|\bspiculat(?:ed|ion|ions)\b", re.I),
    "calcification": re.compile(r"钙化|\bcalcifi\w*\b", re.I),
    "necrosis": re.compile(r"坏死|\bnecro\w*\b", re.I),
    "hemorrhage": re.compile(r"出血|\bha?emorrhag\w*\b", re.I),
}
_BASE_CONCEPTS = frozenset(_FEATURES) - {"calcification", "necrosis", "hemorrhage"}
_CONDITION = re.compile(r"(?:仅|只)(?:在|有|当)|必须在|如果|条件下|(?:时才|时方)|\b(?:if|unless|only (?:when|if|under|in))\b", re.I)
_NEGATION = re.compile(r"未见|不见|没有|未显示|不呈|并无|无(?:明显)?|\b(?:no|not|absent|without)\b", re.I)
_UNCERTAINTY = re.compile(r"可能|疑似|不能排除|不排除|尚难排除|可疑|\b(?:possible|possibly|may|might|suspected|cannot exclude)\b", re.I)
_ALTERNATIVE = re.compile(r"或(?:者)?|\b(?:either|or)\b", re.I)
_RELATION = re.compile(r"邻近|紧邻|毗邻|贴近|接触|相连|包绕|侵犯|累及|浸润|之间|头侧|尾侧|内侧|外侧|\b(?:adjacen|abut|invad|inva[sz]|infiltrat|encas|contact|medial|lateral|surround)\w*\b", re.I)
_DIRECTIVE = re.compile(r"调(?:至|整)|生成|目标区间|保留|维持|保持|测量|占比|\b(?:generate|adjust|preserve|maintain|measure|target)\b", re.I)
_FLAGS = {
    "negationPresent": _NEGATION, "uncertaintyPresent": _UNCERTAINTY,
    "conditionPresent": _CONDITION, "alternativePresent": _ALTERNATIVE,
}
_REVIEW_INPUTS = {"sourceSlice", "sourceLesionAnnotation", "candidateSlice", "candidateLesionAnnotation", "lesionCorrespondence"}
_OUTCOMES = ("pass", "fail", "needs_review")
_FEATURE_OUTCOMES = ("present", "absent", "possible", "possibly_absent", "unreadable")
_REVIEW_FLAGS = ("wholeStatement", "preserveConjunctionAndAlternatives", "preserveNegationAndUncertainty", "useOriginalApplicability")


def _text(value):
    return normalize("NFKC", value).strip()


def _status(record):
    require(isinstance(record, dict) and record.get("status") in _OUTCOMES and is_text(record.get("basis")),
            "independent observation requires a valid status and evidence basis")


def read_observations(document):
    if document is None:
        return {}
    value = read_document(document)
    rows = value.get("observations")
    require(value.get("schema_version") == OBSERVATION_SCHEMA and isinstance(rows, list),
            f"expected {OBSERVATION_SCHEMA} with an observations array")
    result = {}
    for row in rows:
        identity = ("candidate_id", "lesion_id", "source_sha256", "candidate_sha256", "tendency_id", "rules_version")
        require(isinstance(row, dict) and all(is_text(row.get(key)) for key in identity),
                "independent observation is missing a candidate, lesion, asset, tendency or rule binding")
        reviewer = row.get("reviewer")
        require(isinstance(reviewer, dict) and reviewer.get("kind") in ("human", "validated_method")
                and is_text(reviewer.get("id")) and is_text(reviewer.get("reference")),
                "independent observation requires a human or validated-method identity and evidence reference")
        whole = row.get("whole_statement")
        if whole is not None:
            require(isinstance(whole, dict) and all(is_text(whole.get(key)) for key in ("original_text", "adopted_text", "basis"))
                    and all(whole.get(key) in _OUTCOMES for key in ("source", "candidate")),
                    "whole-statement observation must bind both texts and report each image outcome and evidence")
        concepts = row.get("concepts", {})
        require(isinstance(concepts, dict), "concept observations must be keyed by concept")
        for name, concept in concepts.items():
            require(is_text(name) and isinstance(concept, dict) and is_text(concept.get("basis"))
                    and all(concept.get(key) in _FEATURE_OUTCOMES for key in ("source", "candidate")),
                    f"{name} observation requires two image outcomes and a basis")
        for key in ("applicability", "neighboring_structures", "localization"):
            if key in row:
                _status(row[key])
        strengths = row.get("strengthening", {})
        require(isinstance(strengths, dict), "strengthening observations must be keyed by rule identifier")
        for strength in strengths.values():
            _status(strength)
            require(is_text(strength.get("criterion")), "strengthening observation must retain its confirmed criterion")
        fragments = row.get("caption_fragments", [])
        require(isinstance(fragments, list), "caption fragments must be a list")
        for fragment in fragments:
            require(isinstance(fragment, dict) and fragment.get("scope") == "single_axial_slice"
                    and fragment.get("status") in ("unchanged", "changed")
                    and all(is_text(fragment.get(key)) for key in ("original_text", "candidate_text", "basis"))
                    and ((fragment["original_text"] == fragment["candidate_text"]) == (fragment["status"] == "unchanged")),
                    "caption observation requires corresponding same-slice text, change status and evidence")
        gaps = row.get("rule_coverage_issues", [])
        require(isinstance(gaps, list), "rule coverage observations must be a list")
        for gap in gaps:
            require(isinstance(gap, dict) and all(is_text(gap.get(key)) for key in ("quote", "difference")),
                    "rule coverage observation requires an exact quote and the specific rule difference")
        key = (row["candidate_id"], row["tendency_id"])
        require(key not in result, f"independent observations repeat candidate/tendency {key}")
        result[key] = row
    return result


def verify_observation(row, candidate, tendency, rules_version):
    expected = {
        "candidate_id": candidate["candidate_id"], "lesion_id": candidate["lesion"]["id"],
        "source_sha256": candidate["original"]["slice"]["sha256"],
        "candidate_sha256": candidate["candidate"]["slice"]["sha256"],
        "tendency_id": tendency["id"], "rules_version": rules_version,
    }
    require(all(row.get(key) == value for key, value in expected.items()),
            f"independent observation differs from candidate, lesion, asset or rule binding for {candidate['candidate_id']}")
    whole = row.get("whole_statement")
    if whole is not None:
        require(whole["original_text"] == tendency["original_text"] and whole["adopted_text"] == tendency["adopted_text"],
                f"whole-statement evidence does not refer to the confirmed wording for {tendency['id']}")
    source_text = candidate["original"].get("description")
    for fragment in row.get("caption_fragments", []):
        require(isinstance(source_text, str) and fragment["original_text"] in source_text,
                f"caption evidence quotes text outside the bound source description for {candidate['candidate_id']}")
    for gap in row.get("rule_coverage_issues", []):
        context = tendency["source"].get("context") or {}
        covered_sources = [tendency["original_text"], tendency["adopted_text"], (context.get("applicability") or {}).get("original_wording", "")]
        require(any(isinstance(text, str) and gap["quote"] in text for text in covered_sources),
                f"reported rule difference quotes text outside tendency {tendency['id']}")
        require(gap.get("rule_id") is None or gap["rule_id"] in {rule["id"] for rule in tendency["rules"]},
                f"reported rule difference names an unbound rule for {tendency['id']}")
    return row


def _concepts(text):
    return {key for key, expression in _FEATURES.items() if expression.search(text)}


def _measurement_only(text):
    axial_diameter = DIAMETER
    if re.search(r"轴位(?:\s*CT\s*)?(?:切片|层)|\baxial (?:CT )?slice\b", text, flags=re.I):
        axial_diameter = re.compile(DIAMETER.pattern + r"|长径|\blong diameter\b", re.I)
    if not axial_diameter.search(text) or any(flag.search(text) for flag in (*_FLAGS.values(), _RELATION)):
        return False
    remainder = axial_diameter.sub("", text)
    remainder = _MILLIMETRE_MEASUREMENT.sub("", remainder)
    remainder = _RANGE.sub("", remainder)
    remainder = re.sub(
        r"已有的第[一二三四五六七八九十\d]+类|最大轴位|同一个|同一|对应|带标注|原标注|已有|合成|示例|工程|病灶|结节|肿瘤|"
        r"候选|原图|原片|单张|单层|轴位|切片|层|标注|毫米|局部|变体|增广|保留|保持|调整|调至|生成|测量|区间|范围|内|当前|"
        r"将|在|到|该|本|使|落|的|为|上|其|中|与|按|指定|确认|实际|需|应|值|允许|CT|mm|"
        r"\b(?:source|candidate|existing|same|annotated|given|target|lesion|nodule|tumou?r|single|axial|ct|slice|"
        r"diameter|local|variation|variant|in|from|on|the|a|is|between|and|within|range|of|keep|adjust|generate|to)\b|"
        rf"{_NUMBER}|[\s,，。.!–—~:：-]", "", remainder, flags=re.I,
    )
    return not remainder


def _semantic_context(tendency):
    source = tendency["source"].get("context") or {}
    return source.get("applicability") or {}, source.get("assertion") or {}


def _whole_required(tendency):
    condition, assertion = _semantic_context(tendency)
    return (not all(_measurement_only(_text(tendency[key])) for key in ("original_text", "adopted_text"))
            or condition.get("status") == "specified"
            or assertion.get("value") in ("negated", "uncertain", "conditional", "comparative"))


def _issue(code, difference, *, rule=None, **details):
    return {"code": code, "difference": difference, "rule_id": rule["id"] if rule else None, **details}


def _valid_measurement(rule):
    interval = rule.get("interval", {})
    if not isinstance(interval, dict) or rule.get("metric") != "max_axial_diameter":
        return False
    lower, upper = interval.get("lower"), interval.get("upper")
    if not (is_number(lower) and is_number(upper) and 0 <= lower <= upper and interval.get("unit") == "mm"
            and interval.get("closed") is True):
        return False
    if rule.get("engineeringOnly") is True:
        return True
    observation = rule.get("observation") or {}
    return (observation.get("type") == "external_candidate_measurement" and observation.get("scope") == "single_axial_slice"
            and observation.get("unit") == "mm" and observation.get("sourceMustMeetTargetRange") is False
            and observation.get("missingObservationOutcome") == "needs_review"
            and {"sourceLesionAnnotation", "candidateLesionAnnotation", "lesionCorrespondence", "candidateAxialSlice",
                 "candidatePixelSpacingMm"} <= set(observation.get("requiredInputs", [])))


def _valid_share(rule, rules):
    share, tolerance = rule.get("targetShare"), rule.get("tolerance")
    ids = rule.get("membershipRuleIds")
    return (is_number(share) and 0 <= share <= 1 and is_number(tolerance) and 0 <= tolerance <= 1
            and rule.get("comparator") in ("eq", "le", "ge") and rule.get("unit") == "fraction"
            and rule.get("numerator") == "unique_selected_pairs_verified_to_match_this_complete_tendency"
            and rule.get("denominator") == "all_unique_selected_pairs" and rule.get("emptySet") == "undefined"
            and rule.get("unresolvedMembership") == "needs_review" and rule.get("aggregateAcrossRounds") is True
            and isinstance(ids, list) and set(ids) == {item["id"] for item in rules if item["kind"] != "batch_share"})


def _strengthening_delta(rule):
    criterion = (rule.get("review") or {}).get("criterion")
    if rule.get("valueAuthority") != "confirmed_requirement" or not is_text(criterion):
        return None
    match = _STRENGTHEN.fullmatch(_text(criterion))
    if match and is_number(float(match[1])) and float(match[1]) > 0:
        return float(match[1])
    return None


def _finding_issues(tendency, rule):
    review = rule.get("review") or {}
    baseline = "recognizable_variant_of_source_finding" if rule["kind"] == "preserve_finding" else "compare_source_and_candidate_under_same_review_conditions"
    required_inputs = review.get("requiredInputs", [])
    flags = [flag for flag in _REVIEW_FLAGS if review.get(flag) is not True]
    if (flags or rule.get("baseline") != baseline
            or review.get("method") != "compare_annotated_same_lesion_on_source_and_candidate_under_matched_conditions"
            or list(rule.get("outcomes", [])) != list(_OUTCOMES)
            or not isinstance(required_inputs, list) or not _REVIEW_INPUTS <= set(required_inputs)):
        yield _issue("whole_statement_review_semantics_missing", "规则缺少整句、同灶、对照条件或三态核验依据。", rule=rule, missing_flags=flags)
    original = _text(tendency["original_text"])
    adopted = _text(tendency["adopted_text"])
    if original != adopted and {frozenset(group) for group in _feature_groups(original)} != {
            frozenset(group) for group in _feature_groups(adopted)}:
        yield _issue("adopted_text_changes_finding_logic", "采用表述改变原句中的征象组合、否定或不确定性。", rule=rule)
    registered_flags = review.get("sourceLanguage") or {}
    for flag, expression in _FLAGS.items():
        if expression.search(original) and registered_flags.get(flag) is not True:
            yield _issue("source_language_qualifier_omitted", f"规则未保留原句限定语义 {flag}。", rule=rule, qualifier=flag)
        if expression.search(original) and not expression.search(adopted):
            yield _issue("adopted_text_omits_source_qualifier", f"采用表述省略了原句限定语义 {flag}。", rule=rule, qualifier=flag)
    conditions, assertion = _semantic_context(tendency)
    applicable = rule.get("applicability") or {}
    if conditions.get("status") == "specified" and applicable.get("sourceConditions") != conditions:
        yield _issue("original_applicability_omitted", "规则所引用的适用条件与随原句保存的条件有差异。", rule=rule)
    if assertion.get("value") in ("negated", "uncertain", "conditional", "comparative") and review.get("originalAssertion") != assertion:
        yield _issue("original_assertion_omitted", "规则遗漏了原句语境中的否定、可能、条件或比较。", rule=rule)
    if rule["kind"] == "strengthen_finding":
        if not is_text(review.get("criterion")):
            yield _issue("strengthening_criterion_omitted", "强化规则缺少已确认的同灶变化判据。", rule=rule)
        return
    criterion = review.get("criterion") or ""
    observable = review.get("observableChecks", [])
    checks = {item.get("concept") for item in observable if isinstance(item, dict) and is_text(item.get("criterion"))}
    expected = _concepts(original) | _concepts(adopted)
    missing = sorted(expected - checks - _concepts(criterion))
    if missing:
        quotes = []
        for name in missing:
            match = _FEATURES[name].search(tendency["original_text"]) or _FEATURES[name].search(tendency["adopted_text"])
            quotes.append(match[0] if match else name)
        yield _issue("finding_concepts_omitted", "规则遗漏核验项“" + "、".join(quotes) + "”。",
                     rule=rule, missing_concepts=missing, missing_quotes=quotes)
    if _RELATION.search(original) and not (_RELATION.search(criterion) or "surrounding_relationship" in checks):
        yield _issue("anatomic_relationship_omitted", "原句的周围结构关系缺少可执行的同灶判据。", rule=rule)
    if not expected and not criterion and _whole_required(tendency):
        yield _issue("observable_finding_criterion_missing", "完整倾向缺少可供复核的影像判据。", rule=rule)


def _coverage(tendency, requirements, observation, material_id, *, candidate_membership):
    rules = tendency["rules"]
    for rule in rules:
        kind = rule.get("kind")
        if rule.get("engineeringOnly") is not True:
            applicability = rule.get("applicability") or {}
            if (applicability.get("sameLesion") is not True
                    or (not candidate_membership and material_id not in applicability.get("referenceIds", []))):
                yield _issue("rule_scope_does_not_cover_candidate", "规则适用范围未覆盖当前参考切片上的同一病灶。", rule=rule)
        if kind == "measurement_range" and not _valid_measurement(rule):
            yield _issue("measurement_rule_semantics_missing", "长径规则缺少候选同灶、轴位切片、闭区间或物理单位约定。", rule=rule)
        elif kind == "batch_share" and not _valid_share(rule, rules):
            yield _issue("distribution_rule_semantics_missing", "占比规则缺少完整倾向的归属核验或全体入选分母。", rule=rule)
        elif kind in ("preserve_finding", "strengthen_finding"):
            yield from _finding_issues(tendency, rule)
        elif kind not in ("measurement_range", "batch_share"):
            yield _issue("unsupported_verification_rule", f"缺少可执行的核验语义 {kind}。", rule=rule)
    if _whole_required(tendency) and not any(rule.get("kind") == "preserve_finding" for rule in rules):
        yield _issue("whole_tendency_not_covered", "核验规则未覆盖同一病灶的完整倾向及其适用条件。",
                     missing_concepts=sorted(_concepts(_text(tendency["original_text"]))))
    if not any(rule.get("kind") != "batch_share" for rule in rules):
        yield _issue("candidate_checks_missing", "该倾向没有逐幅候选的核验规则。")
    for text in dict.fromkeys(_text(tendency[field]) for field in ("original_text", "adopted_text")):
        if _measurement_only(text):
            limits = _RANGE.search(text)
            exact = _EXACT_DIAMETER.search(text) if limits is None else None
            bounds = ((float(limits[1]), float(limits[2])) if limits else (float(exact[1]), float(exact[1])) if exact else None)
            if bounds is not None and not any(_valid_measurement(rule) and
                    (rule["interval"]["lower"], rule["interval"]["upper"]) == bounds
                    for rule in rules if rule.get("kind") == "measurement_range"):
                quote = (limits or exact)[0]
                yield _issue("original_diameter_interval_omitted", f"规则没有保留完整倾向中 {quote} 的轴位长径要求。")
    for requirement in requirements:
        if requirement.get("tendencyId") != tendency["id"]:
            continue
        matches = [rule for rule in rules if rule.get("requirementId") == requirement.get("id")]
        if len(matches) != 1 or not _same_requirement(matches[0], requirement):
            yield _issue("confirmed_requirement_omitted_or_changed", "存在未转入规则或已改变的任务确认要求。",
                         rule=matches[0] if matches else None, requirement_id=requirement.get("id"))
    for difference in observation.get("rule_coverage_issues", []):
        yield {"code": "independently_observed_rule_difference", "rule_id": difference.get("rule_id"),
               "quote": difference["quote"], "difference": difference["difference"]}


def _same_requirement(rule, requirement):
    kind = requirement.get("kind")
    if rule.get("kind") != kind or rule.get("confirmedRequirement") != requirement:
        return False
    if kind == "measurement_range":
        interval = rule.get("interval") or {}
        return all(interval.get(key) == requirement.get(key) for key in ("lower", "upper"))
    if kind == "batch_share":
        comparator = {"at_least": "ge", "at_most": "le", "exact": "eq"}.get(requirement.get("comparator"), requirement.get("comparator"))
        return (rule.get("targetShare") == requirement.get("targetShare") and rule.get("comparator") == comparator
                and rule.get("tolerance") == (requirement.get("tolerance") or 0))
    if kind in ("preserve_finding", "strengthen_finding"):
        return (rule.get("review") or {}).get("criterion") == (requirement.get("criterion") or None)
    return True


def _feature_groups(text):
    groups = []
    for clause in re.split(r"[，,。；;！？]|\b(?:and|but)\b|以及|且", text, flags=re.I):
        located = sorted((match.start(), match.end(), name) for name in _BASE_CONCEPTS for match in _FEATURES[name].finditer(clause))
        if not located:
            continue
        previous_end = 0
        group, group_negated = [], False
        for index, (start, end, name) in enumerate(located):
            prefix = clause[previous_end:start]
            alternatives = bool(group and _ALTERNATIVE.search(prefix))
            next_start = located[index + 1][0] if index + 1 < len(located) else len(clause)
            suffix = clause[end:next_start].strip()
            uncertainty = bool(_UNCERTAINTY.search(prefix) or re.fullmatch(r"(?:的)?(?:可能性|尚不能排除|可疑)[.。]?", suffix))
            negation = bool(_NEGATION.search(prefix))
            inherited_absence = alternatives and group_negated and not (uncertainty or negation)
            if inherited_absence:
                alternatives = False
            if not alternatives and group:
                groups.append(group)
                group = []
            if uncertainty:
                wanted = "possibly_absent" if negation else "possible"
            else:
                wanted = "absent" if negation or inherited_absence else "present"
            if alternatives and group[0][1] in ("possible", "possibly_absent") and wanted == "present":
                wanted = group[0][1]
            if not group:
                group_negated = wanted == "absent"
            group.append((name, wanted))
            previous_end = end
        groups.append(group)
    return groups


def _predicate(observed, wanted):
    if observed == "unreadable" or (observed in ("possible", "possibly_absent") and wanted in ("present", "absent")):
        return "needs_review"
    return "pass" if observed == wanted else "fail"


def _same_finding(tendency, observation, *, candidate_membership):
    whole = observation.get("whole_statement", {})
    concepts = observation.get("concepts", {})
    statuses, verified, details = [], set(), []
    original, adopted = (_text(tendency[key]) for key in ("original_text", "adopted_text"))
    groups = _feature_groups(adopted)
    if original != adopted:
        groups.extend(group for group in _feature_groups(original) if group not in groups)
    for side in (("candidate",) if candidate_membership else ("source", "candidate")):
        statuses.append((whole.get(side, "needs_review"), f"{side}_whole_statement"))
        for group in groups:
            alternatives = [(name, wanted, _predicate(concepts.get(name, {}).get(side, "unreadable"), wanted))
                            for name, wanted in group]
            possible_names = "_or_".join(name for name, _, _ in alternatives)
            outcomes = {status for _, _, status in alternatives}
            verdict = "pass" if "pass" in outcomes else "needs_review" if "needs_review" in outcomes else "fail"
            statuses.append((verdict, f"{side}_{possible_names}"))
            details.append({"side": side, "alternatives": [{"concept": name, "required": wanted, "status": status}
                            for name, wanted, status in alternatives], "status": verdict})
            if side == "candidate":
                verified.update(name for name, _, status in alternatives if status == "pass")
    caption = whole.get("candidate_text")
    if caption != tendency["adopted_text"] or not is_text(caption) or _DIRECTIVE.search(caption):
        caption = None
    return statuses, sorted(verified), details, caption


def _observed_text(context, key):
    entry = context.get(key)
    value = entry.get("value") if isinstance(entry, dict) else entry
    return re.sub(r"\s+", "", _text(value).casefold()) if is_text(value) else None


def _modality(value):
    if value in ("ct", "computedtomography", "computedtomography(ct)", "计算机断层成像", "计算机断层扫描"):
        return "ct"
    return value


def _applicability(tendency, observation, facts, *, candidate_membership):
    condition, assertion = _semantic_context(tendency)
    source = tendency["source"].get("context") or {}
    modality = _modality(_observed_text(source, "modality"))
    current_modality = _modality(_observed_text(facts, "modality"))
    disease = _observed_text(source, "diseaseOrLesion")
    current_disease = _observed_text(facts, "cancer_type")
    result = []
    if modality and current_modality and modality != current_modality:
        result.append(("fail", "source_modality_differs"))
    if disease and current_disease and disease not in current_disease and current_disease not in disease:
        result.append(("fail", "source_disease_or_lesion_differs"))
    phase = _observed_text(source, "sequenceOrPhase")
    phase_needs_review = phase and phase not in ("single_axial_slice", "singleaxialslice", "axialslice", "单张轴位切片", "轴位单切片")
    text = _text(tendency["adopted_text"])
    context = condition.get("original_wording") or ""
    combined = f"{text} {context}"
    require_review = (_CONDITION.search(combined) or _RELATION.search(text) or condition.get("status") == "specified"
                      or assertion.get("value") == "conditional" or phase_needs_review
                      or (modality and not current_modality) or (disease and not current_disease))
    if not require_review:
        return result
    extent_key = "candidate_target_bounds_rc" if candidate_membership else "target_union_bounds_rc"
    limits = facts.get(extent_key)
    if limits and "切片" in combined:
        width = facts["grid_shape_rc"][1]
        if "左半区" in combined and limits[1][1] >= width / 2:
            result.append(("fail", "left_half_condition"))
        if "右半区" in combined and limits[0][1] < width / 2:
            result.append(("fail", "right_half_condition"))
    result.append((observation.get("applicability", {}).get("status", "needs_review"), "original_applicability"))
    return result


def evaluate_tendency(tendency, requirements, facts, observation, material_id, *, candidate_membership=False):
    differences = list(_coverage(tendency, requirements, observation, material_id, candidate_membership=candidate_membership))
    statuses, checks = [], []
    for rule in tendency["rules"]:
        kind = rule.get("kind")
        if kind == "measurement_range" and _valid_measurement(rule):
            interval = rule["interval"]
            observed = facts["candidate_diameter_mm"]
            status = "needs_review" if observed is None else "pass" if interval["lower"] <= observed <= interval["upper"] else "fail"
            statuses.append((status, "candidate_diameter_range"))
            checks.append({"rule_id": rule["id"], "kind": kind, "status": status, "observed_mm": observed, "interval": interval})
        elif kind in ("preserve_finding", "strengthen_finding") and rule.get("status") != "ready_for_independent_review":
            statuses.append(("needs_review", "t2_rule_requires_clarification"))
            checks.append({"rule_id": rule["id"], "kind": kind, "status": "needs_review"})
        elif kind == "strengthen_finding":
            delta = _strengthening_delta(rule)
            observed = facts["diameter_delta_mm"]
            if delta is not None:
                status = "needs_review" if observed is None else "pass" if observed >= delta else "fail"
                details = {"observed_delta_mm": observed, "minimum_delta_mm": delta}
            else:
                review = observation.get("strengthening", {}).get(rule["id"], {})
                criterion = (rule.get("review") or {}).get("criterion")
                status = review.get("status", "needs_review") if criterion == review.get("criterion") else "needs_review"
                details = {"criterion": criterion}
            statuses.append((status, "same_lesion_strengthening"))
            checks.append({"rule_id": rule["id"], "kind": kind, "status": status, **details})
    concepts, caption = [], None
    if _whole_required(tendency) or any(rule.get("kind") == "preserve_finding" for rule in tendency["rules"]):
        whole_status, concepts, concept_checks, caption = _same_finding(tendency, observation, candidate_membership=candidate_membership)
        statuses.extend(whole_status)
        checks.extend(concept_checks)
    statuses.extend(_applicability(tendency, observation, facts, candidate_membership=candidate_membership))
    return {
        "failures": [name + "_failed" for status, name in statuses if status == "fail"],
        "pending": [name + "_unverified" for status, name in statuses if status == "needs_review"],
        "checks": checks, "differences": differences, "verified_concepts": concepts, "candidate_text": caption,
    }
