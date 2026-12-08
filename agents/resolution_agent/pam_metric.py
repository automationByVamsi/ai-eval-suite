"""Score PAM decision paths against Athena-derived scenarios."""

from __future__ import annotations

from collections import Counter
from typing import Any

from src.core.results import ERROR, FAIL, PASS

OUTCOMES = {"upheld", "not_upheld", "drop_to_bau"}
OPERATORS = {"equals", "not_equals", "in", "not_in"}


def evaluate(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    """Return the verdict, evaluable-scenario score, summary, and scenario diagnostics."""
    pam, scenarios = values["answer"], values["expected_answer"]
    if not isinstance(pam, dict) or not isinstance(pam.get("decision_paths"), list):
        return ERROR, None, "Missing or malformed PAM decision_paths.", {}
    if not isinstance(scenarios, list) or not scenarios:
        return ERROR, None, "No Athena scenarios configured for this case.", {}

    rows = []
    seen = set()
    for scenario in scenarios:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"].strip():
            return ERROR, None, "Each Athena scenario needs a nonempty string id.", {}
        if scenario["id"] in seen:
            return ERROR, None, "Athena scenario IDs must be unique.", {}
        seen.add(scenario["id"])
        rows.append(_evaluate_scenario(pam["decision_paths"], scenario))

    counts = Counter(row["status"] for row in rows)
    diagnostics = Counter(row["diagnostic"] for row in rows)
    passed, failed = counts["pass"], counts["fail"]
    evaluable = passed + failed
    score = passed / evaluable if evaluable else None
    critical_failures = sum(row["critical"] is True and row["status"] == "fail" for row in rows)
    non_evaluable = counts["non_evaluable"]

    if critical_failures:
        status = FAIL
    elif non_evaluable:
        status = ERROR
    else:
        status = PASS if score >= threshold else FAIL

    reason = (
        f"{passed} passed, {failed} failed, {non_evaluable} non-evaluable. "
        f"Coverage {evaluable}/{len(rows)}. Critical failures {critical_failures}."
    )
    return status, score, reason, {
        "planned": len(rows),
        "passed": passed,
        "failed": failed,
        "non_evaluable": non_evaluable,
        "coverage": evaluable / len(rows),
        "critical_failures": critical_failures,
        "conflicting_outcomes": diagnostics["conflicting_outcomes"],
        "missing_applicable_paths": diagnostics["missing_applicable_path"],
        "unmapped_predicates": sorted({
            issue.removeprefix("Missing or unmapped predicate value for ")
            for row in rows for path in row["unresolved_paths"] for issue in path["issues"]
            if issue.startswith("Missing or unmapped predicate value for ")
        }),
        "scenarios": rows,
        "validation_counts": dict(Counter(row["validation_status"] for row in rows)),
    }


def _evaluate_scenario(paths: list, scenario: dict) -> dict:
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
        "actual_outcome": None,
        "matched_paths": [],
        "unresolved_paths": [],
    }
    if scenario.get("validation_status") in {"unscorable", "unmappable", "ambiguous", "rejected", "unverified"}:
        return _verdict(row, "non_evaluable", " ".join(scenario.get("gaps") or ["No scorable Athena outcome."]))
    if scenario.get("validation_status") not in ("approved", "llm_validated"):
        return _verdict(row, "non_evaluable", "Athena rule is pending independent approval.")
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
        return _verdict(row, "non_evaluable", "At least one potentially applicable path could not be evaluated.")
    if not outcomes:
        return _verdict(row, "fail", "No applicable decision path.", "missing_applicable_path")
    row["actual_outcome"] = outcomes[0]
    if outcomes[0] != expected:
        return _verdict(row, "fail", "Applicable outcome differs from Athena expectation.")
    return _verdict(row, "pass", "Applicable outcome matches Athena expectation.")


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
        return f"Missing or unmapped predicate value for {slot}"
    matches = _encoded(assigned) in {_encoded(value) for value in values}
    return not matches if operator in {"not_in", "not_equals"} else matches


def _scalar(value: Any) -> bool:
    return isinstance(value, (bool, int, float, str))


def _encoded(value: Any) -> str:
    """ADK conditions encode boolean and numeric literals as strings."""
    return str(value).lower() if isinstance(value, bool) else str(value)
