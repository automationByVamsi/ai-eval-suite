"""M02: compare the PAM with the Athena reference rules on every input combination."""

from __future__ import annotations

from collections import Counter
from itertools import product
from typing import Any

from src.core.results import ERROR, FAIL, PASS

from .pam_metric import OUTCOMES, predicate_definitions

OPERATORS = {"equals", "not_equals", "in", "not_in", "greater_than", "less_than"}
MAX_COMBINATIONS = 50_000
MIN_COVERAGE = 0.95      # share of input combinations the Athena rules must decide or declare undecided
EXAMPLES = 5

# What each combination of inputs can show.
AGREE = "agree"                    # same outcome
DISAGREE = "disagree"              # different outcome: agent defect
PAM_MISSING = "pam_missing"        # Athena decides, the PAM has no path: coverage defect
PAM_CONFLICT = "pam_conflict"      # two PAM paths with different outcomes: exclusivity defect
PAM_ONLY = "pam_only"              # the PAM decides, Athena does not: needs confirmation
PAM_GAP_QUESTION = "pam_gap_question"  # differs only because the PAM asks a question Athena needs and the pack lacks
REFERENCE_CONFLICT = "reference_conflict"  # the reference itself is ambiguous: not scored
UNDECIDED = "both_undecided"
DEFECTS = (DISAGREE, PAM_MISSING, PAM_CONFLICT)


def evaluate(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    """Return the verdict, agreement score, summary, and diagnostics."""
    pam, reference, definitions = values.get("answer"), values.get("expected_answer"), values.get("contexts")
    paths = pam.get("decision_paths") if isinstance(pam, dict) else None
    if not isinstance(paths, list) or not paths or not all(_path_ok(path) for path in paths):
        return ERROR, None, "Missing or malformed PAM decision_paths.", {}
    if not isinstance(reference, dict) or not isinstance(reference.get("rules"), list):
        return ERROR, None, "No Athena reference rules for this case. Use a key drafted with prompt version 6.", {}
    if not isinstance(definitions, dict):
        return ERROR, None, "Missing Domain Pack predicate definitions.", {}
    definitions = predicate_definitions(pam, definitions)
    added = {key for key, spec in definitions.items() if spec.get("proposed")}

    rules = [rule for rule in reference["rules"] if rule.get("usable")]
    undecided = [rule for rule in reference["rules"] if rule.get("declared_undecided")]
    skipped = [{"id": rule.get("id"), "reason": rule.get("reason")} for rule in reference["rules"] if not rule.get("usable")]
    if not rules:
        return ERROR, None, "No usable Athena reference rules.", {"skipped_rules": skipped}

    domains, problem = _domains(paths, rules + undecided, definitions)
    if problem:
        return ERROR, None, problem, {"skipped_rules": skipped}

    slots = sorted(domains)
    scope = _scope_inputs([r for r in rules + undecided if r.get("outcome") != "drop_to_bau"], domains)
    counts, examples, groups = Counter(), {}, {}
    table = []                     # every combination, for the report's full table
    assumed = Counter()
    confirmed_paths = set()
    no_rule = 0
    for combination in product(*(domains[slot] for slot in slots)):
        case = dict(zip(slots, combination))
        fired_rules = [rule for rule in rules if _all(rule["when"], case)]
        fired_paths = [path for path in paths if _all(path["conditions"], case)]
        if not fired_rules and not any(_all(rule["when"], case) for rule in undecided):
            no_rule += 1
        bucket = _bucket({rule["outcome"] for rule in fired_rules}, {path["outcome"] for path in fired_paths})
        if bucket in (DISAGREE, PAM_MISSING, PAM_CONFLICT) and _gap_question(case, fired_rules, paths, added, domains):
            bucket = PAM_GAP_QUESTION
        counts[bucket] += 1
        table.append([list(combination), sorted({rule["outcome"] for rule in fired_rules}),
                      sorted({path["outcome"] for path in fired_paths}),
                      [str(path.get("path_id")) for path in fired_paths], bucket])
        if bucket == AGREE:
            confirmed_paths.update(str(path.get("path_id")) for path in fired_paths)
        if any(rule.get("unexpressed") for rule in fired_rules) and bucket in (AGREE, *DEFECTS):
            assumed[bucket] += 1
        if bucket not in (AGREE, UNDECIDED):
            _add_to_group(groups, bucket, case, fired_rules, fired_paths)
        if bucket != AGREE and len(examples.setdefault(bucket, [])) < EXAMPLES:
            examples[bucket].append({
                "inputs": case,
                "athena_rules": [rule["id"] for rule in fired_rules],
                "athena_outcome": sorted({rule["outcome"] for rule in fired_rules}),
                "pam_paths": [path.get("path_id") for path in fired_paths],
                "pam_outcome": sorted({path["outcome"] for path in fired_paths}),
            })

    defects = sum(counts[bucket] for bucket in DEFECTS)
    compared = counts[AGREE] + defects
    score = counts[AGREE] / compared if compared else None
    conditions = _condition_comparison(rules, paths)
    unexpressed = sum(len(row["unexpressed"]) for row in conditions)
    unconfirmed = sorted(str(path.get("path_id")) for path in paths if str(path.get("path_id")) not in confirmed_paths)

    total = sum(counts.values())
    coverage = 1 - no_rule / total
    if score is None or coverage < MIN_COVERAGE:
        status = ERROR
    else:
        status = PASS if score >= threshold else FAIL
    reason = " ".join(part for part in [
        f"{counts[AGREE]} of {compared} situations the answer key decides get the same outcome from the PAM.",
        f"{counts[DISAGREE]} get a different outcome." if counts[DISAGREE] else "",
        f"{counts[PAM_MISSING]} get no PAM outcome." if counts[PAM_MISSING] else "",
        f"{counts[PAM_CONFLICT]} get two conflicting PAM outcomes." if counts[PAM_CONFLICT] else "",
        f"{counts[PAM_ONLY]} decided by the PAM where the answer key is silent." if counts[PAM_ONLY] else "",
        (f"{counts[PAM_GAP_QUESTION]} depend on a question the PAM added (not scored)."
         if counts[PAM_GAP_QUESTION] else ""),
        f"{unexpressed} answer-key condition(s) the Domain Pack can't ask." if unexpressed else "",
    ] if part)
    if coverage < MIN_COVERAGE:
        reason = (f"Not scored: the answer key covers only {total - no_rule} of {total} input combinations "
                  f"(needs {MIN_COVERAGE:.0%}). The answer key is incomplete. " + reason)
    return status, score, reason, {
        "combinations": total,
        "reference_coverage": coverage,
        "inputs": {slot: domains[slot] for slot in slots},
        "counts": {bucket: counts[bucket] for bucket in
                   (AGREE, *DEFECTS, PAM_GAP_QUESTION, PAM_ONLY, REFERENCE_CONFLICT, UNDECIDED)},
        "pam_added_questions": [
            {"key": key, "value_type": definitions[key].get("value_type"),
             "why": definitions[key].get("created_reason") or definitions[key].get("description")}
            for key in sorted(added)],
        "agreement_assuming_unexpressed_conditions": dict(assumed),
        "examples": examples,
        "groups": _summarise_groups(groups, domains, scope),
        "scope_inputs": scope,
        "pam_paths": [{"path_id": str(path.get("path_id")), "outcome": path["outcome"],
                       "conditions": path["conditions"]} for path in paths],
        "athena_rules": [{"id": rule.get("id"), "outcome": rule.get("outcome"), "when": rule["when"],
                          "unexpressed": list(rule.get("unexpressed") or []),
                          "undecided": bool(rule.get("declared_undecided"))} for rule in rules + undecided],
        "combination_table": {"slots": slots, "rows": table},
        "pam_paths_confirmed": sorted(confirmed_paths),
        "pam_paths_not_confirmed": unconfirmed,
        "condition_comparison": conditions,
        "reference_rules": [rule["id"] for rule in rules],
        "skipped_rules": skipped,
    }


def _add_to_group(groups: dict, bucket: str, case: dict, fired_rules: list, fired_paths: list) -> None:
    """Collect input combinations that show the same difference (same outcomes, same PAM paths)."""
    key = (bucket, tuple(sorted({rule["outcome"] for rule in fired_rules})),
           tuple(sorted({path["outcome"] for path in fired_paths})),
           tuple(str(path.get("path_id")) for path in fired_paths))
    group = groups.setdefault(key, {"cases": [], "rules": set(), "athena_slots": set(), "pam_slots": set()})
    group["cases"].append(case)
    group["rules"].update(str(rule["id"]) for rule in fired_rules)
    group["athena_slots"].update(c["slot_id"] for rule in fired_rules for c in rule["when"])
    group["pam_slots"].update(c["slot_id"] for path in fired_paths for c in path["conditions"])


def _scope_inputs(rules: list, domains: dict) -> dict:
    """Inputs every in-scope Athena rule (any outcome but Drop to BAU) fixes to the same values, e.g. debit card: yes.
    They describe a normal in-scope complaint, so situations leave them out."""
    scope = {}
    for slot, domain in domains.items():
        allowed = [[v for v in domain if _all([c for c in rule["when"] if c["slot_id"] == slot], {slot: v})]
                   for rule in rules if any(c["slot_id"] == slot for c in rule["when"])]
        if rules and len(allowed) == len(rules) and all(a == allowed[0] for a in allowed) \
                and len(allowed[0]) < len(domain):
            scope[slot] = allowed[0]
    return scope


def _summarise_groups(groups: dict, domains: dict, scope: dict | None = None) -> dict:
    """Per bucket: how many combinations, the inputs they share, and which inputs only one side checks."""
    out: dict = {}
    for (bucket, athena, pam, paths), group in groups.items():
        out.setdefault(bucket, []).append({
            "count": len(group["cases"]),
            "athena_outcome": list(athena),
            "pam_outcome": list(pam),
            "pam_paths": list(paths),
            "athena_rules": sorted(group["rules"]),
            "situation": {slot: values for slot, values in _shared_inputs(group["cases"], domains).items()
                          if (scope or {}).get(slot) != values},
            "athena_checks_pam_doesnt": sorted(group["athena_slots"] - group["pam_slots"]) if pam else [],
            "pam_checks_athena_doesnt": sorted(group["pam_slots"] - group["athena_slots"]) if athena else [],
        })
    for rows in out.values():
        rows.sort(key=lambda row: -row["count"])
    return out


def _shared_inputs(cases: list, domains: dict) -> dict:
    """The inputs that narrow the group: slot -> the values it takes (slots that take every value are left out)."""
    shared = {}
    for slot, domain in domains.items():
        seen = [value for value in domain if any(case[slot] == value for case in cases)]
        if len(seen) < len(domain):
            shared[slot] = seen
    return shared


def _gap_question(case: dict, fired_rules: list, paths: list, added: set, domains: dict) -> bool:
    """True when Athena's rule has a condition the Domain Pack cannot express, and some answer to a
    question the PAM added itself makes the PAM reach Athena's outcome. The PAM then models that
    condition; the reference cannot say which answer applies, so this is a finding, not a defect."""
    outcomes = {rule["outcome"] for rule in fired_rules}
    keys = sorted(key for key in added if key in case)
    if len(outcomes) != 1 or not keys or not any(rule.get("unexpressed") for rule in fired_rules):
        return False
    for values in product(*(domains[key] for key in keys)):
        trial = {**case, **dict(zip(keys, values))}
        if {path["outcome"] for path in paths if _all(path["conditions"], trial)} == outcomes:
            return True
    return False


def _bucket(athena: set, pam: set) -> str:
    if len(athena) > 1:
        return REFERENCE_CONFLICT
    if len(pam) > 1:
        return PAM_CONFLICT
    if athena and pam:
        return AGREE if athena == pam else DISAGREE
    if athena:
        return PAM_MISSING
    return PAM_ONLY if pam else UNDECIDED


def _domains(paths: list, rules: list, definitions: dict) -> tuple[dict, str | None]:
    """Choose test values per predicate: both Booleans, every enum value, numbers around each boundary."""
    literals: dict[str, set] = {}
    for condition in [c for path in paths for c in path["conditions"]] + [c for rule in rules for c in rule["when"]]:
        literals.setdefault(condition["slot_id"], set()).update(condition["values"])

    domains = {}
    for slot, seen in literals.items():
        kind = (definitions.get(slot) or {}).get("value_type")
        if kind == "boolean":
            domains[slot] = [False, True]
        elif kind == "enum":
            options = (definitions[slot].get("enum_values") or [])
            domains[slot] = list(options) or sorted(str(value) for value in seen)
        elif kind in {"number", "money"}:
            numbers = {_number(value) for value in seen}
            if None in numbers:
                return {}, f"Non-numeric condition value for {slot}."
            points = sorted({point for number in numbers for point in (number - 1, number, number + 1)})
            domains[slot] = [int(point) if float(point).is_integer() else point for point in points]
        else:
            return {}, f"Predicate {slot} has unsupported type {kind!r} for an input sweep."

    size = 1
    for options in domains.values():
        size *= len(options)
    if size > MAX_COMBINATIONS:
        return {}, f"{size} input combinations exceed the limit of {MAX_COMBINATIONS}."
    return domains, None


def _all(conditions: list, case: dict) -> bool:
    return all(_holds(condition, case[condition["slot_id"]]) for condition in conditions)


def _holds(condition: dict, value: Any) -> bool:
    operator, targets = condition["operator"], condition["values"]
    if operator in {"greater_than", "less_than"}:
        actual, target = _number(value), _number(targets[0])
        return actual is not None and target is not None and (
            actual > target if operator == "greater_than" else actual < target
        )
    matches = _encoded(value) in {_encoded(target) for target in targets}
    return not matches if operator in {"not_equals", "not_in"} else matches


def _condition_comparison(rules: list, paths: list) -> list[dict]:
    """For each Athena rule, compare its predicates with the closest PAM path that has the same outcome."""
    rows = []
    for rule in rules:
        wanted = {condition["slot_id"] for condition in rule["when"]}
        candidates = [path for path in paths if path["outcome"] == rule["outcome"]]
        best = max(candidates, key=lambda path: _overlap(wanted, path), default=None)
        have = {condition["slot_id"] for condition in best["conditions"]} if best else set()
        rows.append({
            "rule": rule["id"],
            "outcome": rule["outcome"],
            "closest_pam_path": best.get("path_id") if best else None,
            "missing_in_pam": sorted(wanted - have),
            "extra_in_pam": sorted(have - wanted),
            "unexpressed": list(rule.get("unexpressed") or []),
        })
    return rows


def _overlap(wanted: set, path: dict) -> float:
    have = {condition["slot_id"] for condition in path["conditions"]}
    return len(wanted & have) / len(wanted | have) if wanted | have else 1.0


def _path_ok(path: Any) -> bool:
    return isinstance(path, dict) and path.get("outcome") in OUTCOMES and isinstance(path.get("conditions"), list) and all(
        _condition_ok(condition) for condition in path["conditions"]
    )


def _condition_ok(condition: Any) -> bool:
    return (
        isinstance(condition, dict) and isinstance(condition.get("slot_id"), str)
        and condition.get("operator") in OPERATORS
        and isinstance(condition.get("values"), list) and bool(condition["values"])
        and all(isinstance(value, (bool, int, float, str)) for value in condition["values"])
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _encoded(value: Any) -> str:
    """ADK conditions encode Boolean and numeric literals as strings."""
    if isinstance(value, bool):
        return str(value).lower()
    number = _number(value)
    if number is not None and number.is_integer():
        return str(int(number))
    return str(value).strip().lower()
