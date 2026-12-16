"""Count complete-tendency membership and allocate available pair slots."""

from collections import Counter
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from math import ceil, floor, isfinite


def distribution_rules(tendencies):
    rules = {}
    for tendency in tendencies:
        for rule in tendency.get("rules", []):
            if rule.get("kind") != "batch_share":
                continue
            identifier = rule.get("id")
            tendency_id = rule.get("tendencyId", tendency["tendency_id"])
            version = rule.get("tendencyVersion", tendency.get("tendency_version"))
            target = rule.get("targetShare")
            tolerance = rule.get("tolerance", 0)
            comparator = rule.get("comparator")
            if (not isinstance(identifier, str) or not identifier or tendency_id != tendency["tendency_id"]
                    or not isinstance(version, str) or not version or comparator not in {"ge", "le", "eq"}
                    or any(type(value) not in {int, float} or not isfinite(value) or not 0 <= value <= 1
                           for value in (target, tolerance))):
                raise ValueError(f"invalid confirmed distribution rule {identifier!r}")
            if rule.get("denominator", "all_unique_selected_pairs") != "all_unique_selected_pairs":
                raise ValueError(f"unsupported denominator for distribution rule {identifier}")
            normalized = {"rule_id": identifier, "tendency_id": tendency_id, "tendency_version": version,
                          "target_share": target, "comparator": comparator, "tolerance": tolerance}
            if identifier in rules and rules[identifier] != normalized:
                raise ValueError(f"conflicting distribution rule {identifier}")
            rules[identifier] = normalized
    return [rules[key] for key in sorted(rules)]


def _thresholds(rule, denominator):
    target, tolerance = (Fraction(Decimal(str(rule[key]))) for key in ("target_share", "tolerance"))
    minimum = 0 if rule["comparator"] == "le" else ceil(max(0, target - tolerance) * denominator)
    maximum = denominator if rule["comparator"] == "ge" else floor(min(1, target + tolerance) * denominator)
    return minimum, maximum


def _membership(pair, rule):
    facts = pair["facts"]
    observed = {
        item.get("status") for item in facts.get("verified_tendency_matches", [])
        if item.get("tendency_id") == rule["tendency_id"] and item.get("tendency_version") == rule["tendency_version"]
    }
    if observed == {"pass"}:
        return "pass"
    if observed == {"fail"}:
        return "fail"
    return "needs_review"


def _counts(pairs, rule):
    status = Counter(_membership(pair, rule) for pair in pairs)
    return status["pass"], status["fail"], status["needs_review"]


def _find_feasible(candidates, memberships, slots, thresholds, prior_counts):
    lower = tuple(max(0, minimum - confirmed) for (minimum, _), (confirmed, _) in zip(thresholds, prior_counts))
    upper = tuple(maximum - possible for (_, maximum), (_, possible) in zip(thresholds, prior_counts))
    if any(value < 0 for value in upper):
        return None
    grouped = {}
    for row in candidates:
        grouped.setdefault(tuple(memberships[row["candidate_id"]]), []).append(row)
    groups = list(grouped.items())
    available = [0] * (len(groups) + 1)
    possible_matches = [tuple(0 for _ in lower) for _ in available]
    for index in range(len(groups) - 1, -1, -1):
        matches, rows = groups[index]
        available[index] = available[index + 1] + len(rows)
        possible_matches[index] = tuple(later + (len(rows) if status == "pass" else 0)
                                        for later, status in zip(possible_matches[index + 1], matches))

    @lru_cache(maxsize=None)
    def search(index, left, needs, allowances):
        if left == 0:
            return () if not any(needs) else None
        if left > available[index] or any(need > min(left, limit) for need, limit in zip(needs, possible_matches[index])):
            return None
        matches, rows = groups[index]
        max_take = min(left, len(rows), *(allowance for status, allowance in zip(matches, allowances) if status != "fail"))
        for count in range(max_take, max(0, left - available[index + 1]) - 1, -1):
            remaining = tuple(max(0, need - (count if status == "pass" else 0)) for status, need in zip(matches, needs))
            capacity = tuple(min(left - count, allowance - (count if status != "fail" else 0))
                             for status, allowance in zip(matches, allowances))
            tail = search(index + 1, left - count, remaining, capacity)
            if tail is not None:
                return (count, *tail)
        return None

    takes = search(0, slots, lower, tuple(min(slots, value) for value in upper))
    if takes is None:
        return None
    return [row for (_, rows), count in zip(groups, takes) for row in rows[:count]]


def select_pairs(eligible, previous_pairs, target, rules):
    memberships = {pair["candidate_id"]: [_membership(pair, rule) for rule in rules] for pair in eligible}
    ordered = sorted(eligible, key=lambda pair: (memberships[pair["candidate_id"]].count("needs_review"), pair["candidate_id"]))
    by_pair = {}
    for pair in ordered:
        by_pair.setdefault(pair["pair_id"], pair)
    candidates = list(by_pair.values())
    slots = min(len(candidates), target - len(previous_pairs))
    if slots <= 0:
        return []
    if not rules or slots == len(candidates):
        return candidates[:slots]
    projected = len(previous_pairs) + slots
    thresholds = [_thresholds(rule, projected) for rule in rules]
    prior_counts = [(confirmed, confirmed + unresolved) for confirmed, _, unresolved in
                    (_counts(previous_pairs, rule) for rule in rules)]
    counts = [list(values) for values in prior_counts]

    def priority(pair):
        matches = memberships[pair["candidate_id"]]
        certain_excess = lower_benefit = uncertain_excess = unresolved = 0
        for (confirmed, possible), (minimum, maximum), status in zip(counts, thresholds, matches):
            certain_excess += status == "pass" and confirmed >= maximum
            lower_benefit += status == "pass" and confirmed < minimum
            uncertain_excess += status != "fail" and possible >= maximum
            unresolved += status == "needs_review"
        return certain_excess, -lower_benefit, uncertain_excess, unresolved, pair["candidate_id"]

    selected = []
    remaining = candidates.copy()
    for _ in range(slots):
        pair = min(remaining, key=priority)
        remaining.remove(pair)
        selected.append(pair)
        for totals, status in zip(counts, memberships[pair["candidate_id"]]):
            totals[0] += status == "pass"
            totals[1] += status != "fail"
    if any(confirmed < minimum or possible > maximum for (confirmed, possible), (minimum, maximum) in zip(counts, thresholds)):
        feasible = _find_feasible(candidates, memberships, slots, thresholds, prior_counts)
        if feasible is not None:
            return feasible
    return selected


def distribution_report(pairs, target, rules):
    total = len(pairs)
    report = []
    for rule in rules:
        confirmed, absent, unresolved = _counts(pairs, rule)
        possible = confirmed + unresolved
        minimum, maximum = _thresholds(rule, total)
        final_minimum, final_maximum = _thresholds(rule, target)
        reasons = []
        if not total:
            status = "undefined"
            reasons.append("no_selected_pairs")
        elif minimum > maximum:
            status = "unmet"
            reasons.append("share_unattainable_at_this_denominator")
        elif possible < minimum:
            status = "unmet"
            reasons.append("below_minimum_share")
        elif confirmed > maximum:
            status = "unmet"
            reasons.append("above_maximum_share")
        elif confirmed < minimum or possible > maximum:
            status = "pending_review"
            reasons.append("unresolved_membership")
        else:
            status = "met"
        report.append({
            **rule, "status": status, "reasons": reasons,
            "numerator": confirmed, "denominator": total, "verified_nonmatching_count": absent,
            "unresolved_membership_count": unresolved, "verified_share": confirmed / total if total else None,
            "maximum_possible_share": possible / total if total else None,
            "verified_pair_deficit": max(0, minimum - confirmed), "verified_pair_excess": max(0, confirmed - maximum),
            "minimum_matching_at_target": final_minimum, "maximum_matching_at_target": final_maximum,
            "verified_pair_deficit_at_target": max(0, final_minimum - confirmed),
        })
    return report


def replenishment_groups(distribution, tendencies, missing, remaining):
    by_tendency = {item["tendency_id"]: item for item in tendencies}
    groups = {}
    for rule in distribution:
        count = min(missing, remaining, rule["verified_pair_deficit_at_target"])
        tendency_id = rule["tendency_id"]
        if not count or rule["minimum_matching_at_target"] > rule["maximum_matching_at_target"]:
            continue
        if "material_unavailable" in by_tendency[tendency_id].get("zero_result_reasons", []):
            continue
        if tendency_id not in groups or groups[tendency_id]["missing_count"] < count:
            groups[tendency_id] = {"tendency_id": tendency_id, "tendency_version": rule["tendency_version"],
                                   "missing_count": count, "requested_candidate_count": count}
    return sorted(groups.values(), key=lambda item: (-item["missing_count"], item["tendency_id"]))
