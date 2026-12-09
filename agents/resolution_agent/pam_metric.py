"""Score PAM decision paths against Athena-derived scenarios."""

from __future__ import annotations

from collections import Counter
from itertools import product
from typing import Any

from src.core.results import ERROR, FAIL, PASS

OUTCOMES = {"upheld", "not_upheld", "drop_to_bau"}
OPERATORS = {"equals", "not_equals", "in", "not_in"}
MAX_UNKNOWN_BOOLEANS = 8
MISSING_PREDICATE = "Missing or unmapped predicate value for "
NOT_TESTS = ("athena_undecided", "pam_question")     # shown in the report, never counted as tests


def predicate_definitions(pam: Any, domain: Any) -> dict:
    """Domain Pack predicates plus the questions the PAM added itself (proposed predicates)."""
    definitions = dict(domain) if isinstance(domain, dict) else {}
    for proposed in (pam or {}).get("proposed_predicates") or [] if isinstance(pam, dict) else []:
        if isinstance(proposed, dict) and isinstance(proposed.get("key"), str) and proposed["key"] not in definitions:
            definitions[proposed["key"]] = {**proposed, "proposed": True}
    return definitions


def evaluate(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    """Return the verdict, evaluable-scenario score, summary, and scenario diagnostics."""
    pam, scenarios = values["answer"], values["expected_answer"]
    if not isinstance(pam, dict) or not isinstance(pam.get("decision_paths"), list):
        return ERROR, None, "Missing or malformed PAM decision_paths.", {}
    if not isinstance(scenarios, list) or not scenarios:
        return ERROR, None, "No answer-key scenarios configured for this case.", {}

    definitions = predicate_definitions(pam, values.get("contexts"))
    rows = []
    seen = set()
    for scenario in scenarios:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"].strip():
            return ERROR, None, "Each Athena scenario needs a nonempty string id.", {}
        if scenario["id"] in seen:
            return ERROR, None, "Athena scenario IDs must be unique.", {}
        seen.add(scenario["id"])
        rows.append(_evaluate_scenario(pam["decision_paths"], scenario, definitions))

    counts = Counter(row["status"] for row in rows)
    diagnostics = Counter(row["diagnostic"] for row in rows)
    passed, failed = counts["pass"], counts["fail"]
    evaluable = passed + failed
    score = passed / evaluable if evaluable else None
    critical_failures = sum(row["critical"] is True and row["status"] == "fail" for row in rows)
    non_evaluable = counts["non_evaluable"]
    undecided = counts["athena_undecided"]
    pam_question = counts["pam_question"]
    planned = len(rows) - undecided - pam_question       # see NOT_TESTS
    assumed = sum(bool(row.get("assumptions")) for row in rows if row["status"] in ("pass", "fail"))

    if critical_failures:
        status = FAIL
    elif non_evaluable or score is None:
        status = ERROR
    else:
        status = PASS if score >= threshold else FAIL

    reason = f"{passed} of {planned} answer-key scenarios give the right outcome."
    if failed:
        reason += f" {failed} give a different outcome" + (f" ({critical_failures} critical)." if critical_failures
                                                           else ".")
    if non_evaluable:
        reason += f" {non_evaluable} could not be checked."
    if undecided:
        reason += f" {undecided} not scored: the answer key leaves them undecided."
    if pam_question:
        reason += (f" {pam_question} not scored: they depend on a question the PAM added for a condition the "
                   "Domain Pack can't ask (the all-combinations check compares them).")
    if assumed:
        reason += f" {assumed} scored assuming a condition the Domain Pack can't ask."
    return status, score, reason, {
        "planned": planned,
        "athena_undecided": undecided,
        "pam_question": pam_question,
        "scored_with_assumptions": assumed,
        "passed": passed,
        "failed": failed,
        "non_evaluable": non_evaluable,
        "coverage": evaluable / planned if planned else 0.0,
        "critical_failures": critical_failures,
        "conflicting_outcomes": diagnostics["conflicting_outcomes"],
        "missing_applicable_paths": diagnostics["missing_applicable_path"],
        "unmapped_predicates": sorted({
            issue.removeprefix(MISSING_PREDICATE)
            for row in rows for path in row["unresolved_paths"] for issue in path["issues"]
            if row["status"] == "non_evaluable" and issue.startswith(MISSING_PREDICATE)
        }),
        "scenarios": rows,
        "validation_counts": dict(Counter(row["validation_status"] for row in rows)),
    }


def _evaluate_scenario(paths: list, scenario: dict, definitions: dict | None = None) -> dict:
    expected = scenario.get("expected_outcome")
    predicates = scenario.get("predicates")
    mappings = scenario.get("predicate_mappings", {})
    row = {
        "id": scenario["id"],
        "description": scenario.get("description"),
        "athena_doc_id": scenario.get("athena_doc_id"),
        "athena_section": scenario.get("athena_section"),
        "expected_outcome": expected,
        "predicates": predicates,
        "predicate_mappings": mappings,
        "critical": scenario.get("critical"),
        "validation_status": scenario.get("validation_status"),
        "key_judgment": scenario.get("key_judgment"),
        "assumptions": scenario.get("assumptions") or [],
        "actual_outcome": None,
        "matched_paths": [],
        "unresolved_paths": [],
    }
    if scenario.get("validation_status") == "athena_undecided":
        return _verdict(row, "athena_undecided", "The answer key leaves this case undecided, so it is not a test.")
    if scenario.get("validation_status") in {"unscorable", "unmappable", "ambiguous", "rejected", "unverified"}:
        return _verdict(row, "non_evaluable", " ".join(scenario.get("gaps") or ["No scorable Athena outcome."]))
    if scenario.get("validation_status") not in ("approved", "llm_validated"):
        return _verdict(row, "non_evaluable", "Answer-key rule is pending independent approval.")
    if (
        not all(isinstance(row[key], str) and row[key].strip() for key in ("athena_doc_id", "athena_section"))
        or not isinstance(expected, str) or expected not in OUTCOMES
        or not isinstance(predicates, dict) or not isinstance(mappings, dict)
        or not all(isinstance(value, str) for value in mappings.values())
        or not isinstance(row["critical"], bool)
    ):
        return _verdict(row, "non_evaluable", "Approved scenario is incomplete or malformed.")

    for index, path in enumerate(paths):
        if not isinstance(path, dict):
            row["unresolved_paths"].append({"path_id": index + 1, "issues": ["Malformed path"]})
            continue
        decision = {"path_id": path.get("path_id", index + 1), "conditions": path.get("conditions"),
                    "procedure_ref": path.get("procedure_ref"), "outcome": path.get("outcome")}
        conditions = decision["conditions"]
        if not isinstance(conditions, list):
            row["unresolved_paths"].append({**decision, "issues": ["Malformed path conditions"]})
            continue
        evaluations = [_condition(condition, predicates, mappings) for condition in conditions]
        if False in evaluations:
            continue

        issues = [evaluation for evaluation in evaluations if isinstance(evaluation, str)]
        if not isinstance(decision["outcome"], str) or decision["outcome"] not in OUTCOMES:
            issues.append("Unknown outcome")
        if issues:
            row["unresolved_paths"].append({**decision, "issues": issues})
        else:
            row["matched_paths"].append(decision)

    outcomes = sorted({path["outcome"] for path in row["matched_paths"]})
    if len(outcomes) > 1:
        row["actual_outcome"] = outcomes
        return _verdict(row, "fail", "Conflicting applicable outcomes.", "conflicting_outcomes")
    if any(
        not outcomes or path.get("outcome") != outcomes[0] for path in row["unresolved_paths"]
    ):
        if completed := _check_boolean_completions(paths, scenario, row, definitions):
            return completed
        return _verdict(row, "non_evaluable", "At least one potentially applicable path could not be evaluated.")
    if not outcomes:
        return _verdict(row, "fail", "No applicable decision path.", "missing_applicable_path")
    row["actual_outcome"] = outcomes[0]
    if outcomes[0] != expected:
        return _verdict(row, "fail", "Applicable outcome differs from the answer key.")
    if row["assumptions"]:
        return _verdict(row, "pass", "Applicable outcome matches the answer key, assuming: "
                        + "; ".join(row["assumptions"]) + " (no Domain Pack predicate).")
    return _verdict(row, "pass", "Applicable outcome matches the answer key.")


def _check_boolean_completions(paths: list, scenario: dict, row: dict, definitions: dict | None) -> dict | None:
    """Score a partial scenario only when every Boolean completion has the same outcome."""
    if not isinstance(definitions, dict):
        return None
    missing = set()
    for path in row["unresolved_paths"]:
        for issue in path["issues"]:
            if not issue.startswith(MISSING_PREDICATE):
                return None
            slot = issue.removeprefix(MISSING_PREDICATE)
            key = row["predicate_mappings"].get(slot, slot)
            definition = definitions.get(key)
            if not isinstance(definition, dict) or definition.get("value_type") != "boolean":
                return None
            missing.add(key)
    if not 0 < len(missing) <= MAX_UNKNOWN_BOOLEANS:
        return None

    keys = sorted(missing)
    outcomes = set()
    matched = set()
    per_value = []
    for combination in product((False, True), repeat=len(keys)):
        assignments = {**row["predicates"], **dict(zip(keys, combination))}
        result = _evaluate_scenario(paths, {**scenario, "predicates": assignments})
        actual = result["actual_outcome"]
        per_value.append((dict(zip(keys, combination)), actual, [p["path_id"] for p in result["matched_paths"]]))
        outcomes.add(actual if isinstance(actual, str) and result["matched_paths"] else repr(actual))
        matched.update(str(path["path_id"]) for path in result["matched_paths"])
    added = [key for key in keys if (definitions.get(key) or {}).get("proposed")]
    if len(outcomes) != 1 or not all(isinstance(o, str) and o in OUTCOMES for o in outcomes):
        if not added:
            return None
        row["pam_question_outcomes"] = [
            {"answers": answers, "outcome": actual, "paths": path_ids} for answers, actual, path_ids in per_value]
        shown = "; ".join(
            f"{', '.join(f'{k}={str(v).lower()}' for k, v in answers.items())} → "
            f"{(' + '.join(actual) if isinstance(actual, list) else actual) or 'no path'}"
            for answers, actual, _ in per_value)
        if row["assumptions"]:
            return _verdict(row, "pam_question",
                            f"The outcome depends on {', '.join(added)}, a question the PAM added for an Athena "
                            f"condition the Domain Pack cannot express ({'; '.join(row['assumptions'])}): {shown}.")
        return _verdict(row, "fail",
                        f"The outcome depends on {', '.join(added)}, a question the PAM added that Athena does not "
                        f"require for this case: {shown}.", "pam_added_condition")
    outcome = next(iter(outcomes))
    row["actual_outcome"] = outcome
    row["boolean_completion"] = {
        "predicates": keys, "combinations": 2 ** len(keys), "path_ids": sorted(matched),
    }
    correct = outcome == row["expected_outcome"]
    comparison = "matches" if correct else "differs from"
    return _verdict(row, "pass" if correct else "fail",
                    f"All {2 ** len(keys)} Boolean completions produce {outcome}, which {comparison} the answer key.")


def _verdict(row: dict, status: str, reason: str, diagnostic: str = "") -> dict:
    return {**row, "status": status, "reason": reason, "diagnostic": diagnostic}


def _condition(condition: Any, predicates: dict, mappings: dict) -> bool | str:
    if not isinstance(condition, dict) or not isinstance(condition.get("slot_id"), str):
        return "Malformed condition"
    slot = condition["slot_id"]
    operator = condition.get("operator")
    if not isinstance(operator, str) or operator not in OPERATORS:
        return f"Unsupported operator for {slot}"
    values = condition.get("values")
    if not isinstance(values, list) or not values or not all(_scalar(value) for value in values):
        return f"Missing or malformed condition values for {slot}"
    if operator in {"equals", "not_equals"} and len(values) != 1:
        return f"{operator} requires one condition value for {slot}"

    key = mappings.get(slot, slot)
    assigned = predicates.get(key)
    if not _scalar(assigned):
        return f"{MISSING_PREDICATE}{slot}"
    matches = _encoded(assigned) in {_encoded(value) for value in values}
    return not matches if operator in {"not_in", "not_equals"} else matches


def _scalar(value: Any) -> bool:
    return isinstance(value, (bool, int, float, str))


def _encoded(value: Any) -> str:
    """ADK conditions encode boolean and numeric literals as strings."""
    return str(value).lower() if isinstance(value, bool) else str(value)
