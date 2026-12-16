"""Write a caption from the verified facts about the delivered axial slice."""

from decimal import Decimal
from math import isfinite
import re
from unicodedata import normalize


SLICE_SCOPE = "single_axial_slice"
_SHORT_OUTPUTS = {"short", "findings", "短句", "征象描述", "征象短句"}
_MEASUREMENT_OUTPUTS = {"measurement", "measurements", "测量", "测量字段", "量测文本", "征象短句和测量字段"}
_GENERIC_OUTPUTS = {"图文对", "合成图文对", "image-text pair", "image-text pairs"}
_DIAMETER = re.compile(r"长径|最大直径|轴位直径|\b(?:diameter|longest axis|long axis)\b", re.I)
_AREA = re.compile(r"面积|\barea\b", re.I)
_UNSUPPORTED_METRIC = re.compile(r"短径|体积|容积|(?:冠状|矢状)(?:位)?(?:最大)?长径|\b(?:short axis|volume)\b", re.I)
_NUMBER = r"(?<![\d.])[+-]?\d+(?:\.\d+)?"
_UNIT = r"(?:平方毫米|平方厘米|毫米|厘米|mm(?:\^?2)?|cm(?:\^?2)?)(?![a-zA-Z0-9])"
_AMOUNT = re.compile(rf"(?P<value>{_NUMBER})\s*(?P<unit>{_UNIT})", re.I)
_CLAUSE = re.compile(r"[。！？；;!?，、\n]|(?<!\d)[.,]|[.,](?!\d)")
_SENTENCE = re.compile(r"[。！？；;!?\n]|(?<!\d)\.|\.(?!\d)")
_BOUNDARY_CHARS = frozenset("。！？；;!?，,.\n")
_CONDITION = re.compile(r"如果|若|仅在|仅当|限于|除非|\b(?:if|when|unless|only when)\b", re.I)
_SHARED_POLARITY = re.compile(r"未见|不见|没有|未发现|无|可能|疑似|\b(?:no|without|possible)\b", re.I)
_APPROXIMATION = re.compile(r"约|大致|近似|\b(?:approximately|around|about)\b", re.I)
_GE = {"大于或等于", "不低于", "不少于", "不小于", "至少", ">=", "≥", "at least", "no less than", "not less than",
       "greater than or equal to"}
_LE = {"小于或等于", "不超过", "不大于", "不高于", "至多", "<=", "≤", "at most", "no more than", "not more than",
       "no greater than", "not greater than", "less than or equal to"}
_GT = {"超过", "大于", "高于", "多于", ">", "greater than", "more than", "above"}
_LT = {"不足", "不到", "小于", "低于", "<", "less than", "below"}
_COMPARATORS = re.compile("|".join(re.escape(symbol) for symbol in sorted(_GE | _LE | _GT | _LT, key=len, reverse=True)), re.I)
_REJECTED_NEGATION = re.compile(r"并非|不是|不为|未见|没有|\b(?:not|no|without)\b", re.I)
_UNITS = {"mm": ("mm", 1), "毫米": ("mm", 1), "cm": ("mm", 10), "厘米": ("mm", 10),
          "mm2": ("mm²", 1), "平方毫米": ("mm²", 1), "cm2": ("mm²", 100), "平方厘米": ("mm²", 100)}


def resolve_caption_format(reading_output, engineering_only, requested):
    if requested is not None and requested not in {"short", "measurement"}:
        raise ValueError("caption_format must be short or measurement")
    if reading_output is not None and not isinstance(reading_output, str):
        raise ValueError("reading_output must be text")
    output = (reading_output or "").strip().casefold()
    confirmed = None
    if output in _MEASUREMENT_OUTPUTS:
        confirmed = "measurement"
    elif output in _SHORT_OUTPUTS or output in _GENERIC_OUTPUTS:
        confirmed = "short"
    if confirmed and requested and confirmed != requested and not engineering_only:
        raise ValueError("caption_format differs from the confirmed reading_output")
    if engineering_only:
        return requested or confirmed or "short"
    if confirmed is None:
        raise ValueError(f"unsupported formal reading_output: {reading_output!r}")
    return confirmed


def _measurements(facts, side="candidate"):
    observations = {
        "max_axial_diameter": (facts.get(f"{side}_diameter_mm"), "mm"),
        "axial_area": (facts.get(f"{side}_area_mm2"), "mm²"),
    }
    return {
        name: {"value": value, "unit": unit, "scope": SLICE_SCOPE}
        for name, (value, unit) in observations.items()
        if type(value) in {int, float} and isfinite(value) and value > 0
    }


def _is_separator(text, index):
    char = text[index]
    if char in ".," and 0 < index < len(text) - 1 and text[index - 1].isdigit() and text[index + 1].isdigit():
        return False
    return char in _BOUNDARY_CHARS


def _bounded_fragment(original, start, stop):
    left = original[:start].rstrip(" \t\r")
    right = original[stop:].lstrip(" \t\r")
    if left and not _is_separator(original, len(left) - 1):
        return False
    if right and not (_is_separator(original, stop - 1) or _is_separator(original, len(original) - len(right))):
        return False
    prior_clause = _SENTENCE.split(left)[-1]
    trailing_clause = "" if _SENTENCE.search(original[stop - 1:stop]) else _SENTENCE.split(right)[0]
    return not (_CONDITION.search(prior_clause) or _SHARED_POLARITY.search(prior_clause) or _CONDITION.search(trailing_clause))


def _matches_measurement(claimed, observed, prefix):
    comparator = _COMPARATORS.search(prefix)
    if comparator is None:
        if _REJECTED_NEGATION.search(prefix):
            return False
        rounding = Decimal(1).scaleb(claimed.as_tuple().exponent) / 2
        return abs(observed - claimed) <= rounding
    symbol = comparator.group().casefold()
    if _REJECTED_NEGATION.search(prefix[:comparator.start()]):
        return False
    if symbol in _GE:
        return observed >= claimed
    if symbol in _LE:
        return observed <= claimed
    if symbol in _GT:
        return observed > claimed
    return observed < claimed


def _measurement_issue(text, measurements):
    for clause in _CLAUSE.split(normalize("NFKC", text)):
        labels = [(match.end(), metric) for pattern, metric in
                  ((_DIAMETER, "max_axial_diameter"), (_AREA, "axial_area")) for match in pattern.finditer(clause)]
        amounts = list(_AMOUNT.finditer(clause))
        if not amounts and not labels and not _UNSUPPORTED_METRIC.search(clause):
            continue
        numbers = list(re.finditer(_NUMBER, clause))
        if not numbers:
            continue
        if (_UNSUPPORTED_METRIC.search(clause) or len(amounts) > len(labels)
                or any(not any(amount.start() <= number.start() < amount.end() for amount in amounts)
                       for number in numbers)):
            return "caption_measurement_syntax_unsupported"
        last_end = 0
        for amount in amounts:
            preceding = [(end, metric) for end, metric in labels if last_end <= end <= amount.start()]
            if not preceding:
                return "caption_measurement_syntax_unsupported"
            start, metric = max(preceding)
            unit, factor = _UNITS[amount["unit"].lower().replace("^", "")]
            measure = measurements.get(metric)
            if measure is None:
                return "caption_measurement_unverified"
            if measure["unit"] != unit:
                return "caption_measurement_unit_inconsistent"
            claimed = Decimal(amount["value"])
            observed = Decimal(str(measure["value"])) / factor
            if not _matches_measurement(claimed, observed, clause[start:amount.start()]):
                return "caption_measurement_disagrees_with_review"
            last_end = amount.end()
    return None


def caption_measurement_issue(text, facts, side="candidate"):
    """Return the reason a text's supported physical measurements cannot be verified."""
    return _measurement_issue(text, _measurements(facts, side))


def _verified_fragments(original, facts, measurements):
    if not isinstance(original, str) or not original.strip():
        return [], False, []
    fragments = []
    issues = []
    for fragment in facts.get("verified_caption_fragments", []):
        if fragment.get("scope") != SLICE_SCOPE or not fragment.get("basis"):
            continue
        status = fragment.get("status")
        source = fragment.get("original_text")
        rendered = fragment.get("candidate_text")
        if not isinstance(source, str) or not source.strip():
            continue
        if status == "unchanged" and rendered in {None, source}:
            rendered = source
        elif status != "changed" or not isinstance(rendered, str) or not rendered.strip() or source == rendered:
            continue
        start = original.find(source)
        if start < 0 or original.find(source, start + 1) >= 0:
            continue
        stop = start + len(source)
        if not _bounded_fragment(original, start, stop):
            issues.append("caption_fragment_does_not_bound_complete_claim")
            continue
        issue = _measurement_issue(rendered, measurements)
        if issue:
            issues.append(issue)
            continue
        if status == "changed" and _APPROXIMATION.search(source) and not _APPROXIMATION.search(rendered):
            issues.append("caption_fragment_omits_source_qualification")
            continue
        fragments.append((start, stop, {**fragment, "candidate_text": rendered}))
    fragments.sort(key=lambda item: (item[0], item[1]))
    if any(left[1] > right[0] for left, right in zip(fragments, fragments[1:])):
        return [], False, [*issues, "caption_fragments_overlap"]
    # Punctuation and whitespace between verified statements remain safe to preserve.
    covered = list(original)
    for start, stop, _ in fragments:
        covered[start:stop] = " " * (stop - start)
    unverified_text = "".join(covered).strip(" \n\t。，、；：,.!?！？;:")
    return fragments, not unverified_text, issues


def _format_number(value):
    rendered = f"{value:.2f}".rstrip("0").rstrip(".")
    return rendered if rendered != "0" else f"{value:.6g}"


def make_caption(review, caption_format):
    facts = review["facts"]
    if facts.get("same_lesion") is not True or facts.get("measurement_scope") != SLICE_SCOPE:
        return None
    measurements = _measurements(facts)
    if caption_format == "measurement" and not measurements:
        return None
    original = review.get("original", {}).get("description")
    fragments, complete, issues = _verified_fragments(original, facts, measurements)
    issues = [*facts.get("caption_measurement_issues", []), *issues]
    tendency_text = facts.get("verified_tendency_text")
    if isinstance(tendency_text, str) and tendency_text.strip():
        tendency_issue = _measurement_issue(tendency_text, measurements)
        if tendency_issue:
            issues.append(tendency_issue)
            tendency_text = None
    else:
        tendency_text = None
    if fragments:
        changed = any(fragment[2]["status"] == "changed" for fragment in fragments)
        if complete:
            rendered = original
            for start, stop, fragment in reversed(fragments):
                rendered = rendered[:start] + fragment["candidate_text"] + rendered[stop:]
            method = "updated_original" if changed else "reused_original"
        else:
            rendered = "。".join(fragment["candidate_text"].strip().rstrip("。，；,;.")
                                 for _, _, fragment in fragments)
            rendered = rendered.rstrip("。") + "。"
            method = "cropped_and_updated_original" if changed else "cropped_original"
        evidence = [fragment for _, _, fragment in fragments]
    elif tendency_text:
        rendered = tendency_text
        method = "verified_tendency"
        evidence = [{"text": rendered, "scope": SLICE_SCOPE}]
    elif measurements:
        if "max_axial_diameter" in measurements:
            measure = measurements["max_axial_diameter"]
            rendered = f"目标病灶最大轴位长径约为 {_format_number(measure['value'])} {measure['unit']}。"
        else:
            measure = measurements["axial_area"]
            rendered = f"目标病灶在该轴位切片的标注面积约为 {_format_number(measure['value'])} {measure['unit']}。"
        method = "verified_measurement"
        evidence = list(measurements.values())
    else:
        return None
    caption = {"format": caption_format, "text": rendered, "method": method, "scope": SLICE_SCOPE, "evidence": evidence}
    if caption_format == "measurement":
        caption["measurements"] = measurements
    if issues:
        caption["omitted_claim_reasons"] = list(dict.fromkeys(issues))
    return caption
