"""M03: does the PAM plan the actions Athena requires for a Not upheld outcome? (deterministic)

Compares the PAM's plan_branches with the plan answer key (pam_plan_key.py), action type by action type:
- every action Athena requires for Not upheld is planned, under the right conditions;
- no action Athena gives only for another outcome (e.g. Upheld redress) is planned for Not upheld;
- actions the PAM adds that Athena doesn't mention are listed for the SME, not failed.
"""

from __future__ import annotations

from typing import Any

from src.core.results import ERROR, FAIL, PASS, SKIP

OUTCOME = "not_upheld"

# Row statuses. Only MISSING, CONDITION_MISSING (required), ONLY_SOMETIMES (required) and WRONG_OUTCOME fail.
MATCH = "match"
MISSING = "missing"                    # Athena requires it, the PAM never plans it
CONDITION_MISSING = "condition_missing"  # planned, but not for one of Athena's triggers (e.g. financial difficulty)
ONLY_SOMETIMES = "only_sometimes"      # Athena: always; the PAM: only under a condition
NOT_CHECKABLE = "not_checkable"        # no Domain Pack action type for it
PARTIAL = "partial"                    # a `consider` action only partly covered: noted, not failed
FAILING = {MISSING, CONDITION_MISSING, ONLY_SOMETIMES}


def evaluate(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    """Return status, score (share of Athena's Not upheld actions the PAM plans correctly), reason, details."""
    pam, field = values.get("answer"), values.get("expected_answer")
    if not isinstance(field, dict):
        return ERROR, None, "No plan answer key for this case.", {}
    if field.get("error"):
        return ERROR, None, str(field["error"]), {}
    key = field.get("content") or {}
    branches = pam.get("plan_branches") if isinstance(pam, dict) else None
    paths = pam.get("decision_paths") if isinstance(pam, dict) else None
    if not isinstance(branches, list) or not isinstance(paths, list):
        return ERROR, None, "Missing or malformed PAM plan_branches or decision_paths.", {}
    if not any(isinstance(p, dict) and p.get("outcome") == OUTCOME for p in paths):
        return SKIP, None, "The PAM has no Not upheld decision path, so there is no Not upheld plan to check.", {}

    obligations = [o for o in key.get("obligations") or [] if OUTCOME in (o.get("outcomes") or [])]
    if not obligations:
        return ERROR, None, "The plan answer key lists no actions for Not upheld.", {}
    actions = _pam_actions(branches)
    rows = [_check(o, actions) for o in obligations]

    mine = {o.get("action_type") for o in obligations if o.get("action_type")}
    others_only = {o.get("action_type") for o in key.get("obligations") or []
                   if o.get("action_type") and OUTCOME not in (o.get("outcomes") or [])} - mine
    wrong = [a for a in actions if a["type"] in others_only]
    extra = [a for a in actions if a["type"] not in mine and a["type"] not in others_only]

    failed = [r for r in rows if r["status"] in FAILING]
    scorable = [r for r in rows if r["status"] != NOT_CHECKABLE]
    matched = len(scorable) - len(failed)
    score = matched / len(scorable) if scorable else None
    status = FAIL if failed or wrong else PASS
    if score is None:
        status = ERROR

    reason = f"{matched} of {len(scorable)} actions the answer key requires for Not upheld are planned correctly."
    if failed:
        reason += " Missing or wrong: " + "; ".join(f"{_label(r)} ({r['detail']})" for r in failed) + "."
    if wrong:
        reason += " Planned for Not upheld but the answer key gives it only for another outcome: " + \
                  ", ".join(sorted({a["type"] for a in wrong})) + "."
    if extra:
        reason += f" {len({a['type'] for a in extra})} extra action type(s) the answer key doesn't mention " \
                  "(for SME review)."
    notes = []
    if branches and all(not (b.get("required_steps") or []) for b in branches if isinstance(b, dict)):
        notes.append("Every plan branch has empty required_steps; only actions are checked.")
    return status, score, reason, {
        "outcome": OUTCOME, "obligations": rows,
        "wrong_outcome": [_brief(a) for a in wrong], "extra": [_brief(a) for a in extra],
        "branches": [_brief_branch(b) for b in branches if isinstance(b, dict)],
        "counts": {"required": len(scorable), "matched": matched, "failed": len(failed), "wrong_outcome": len(wrong),
                   "extra": len(extra), "not_checkable": len(rows) - len(scorable)},
        "notes": notes,
    }


def _pam_actions(branches: list) -> list[dict]:
    """Every action the PAM plans for Not upheld, with the branch's conditions (empty = always)."""
    out = []
    for b in branches:
        if not isinstance(b, dict):
            continue
        applies = b.get("applies_to_outcomes") or []
        if applies and OUTCOME not in applies:
            continue
        conditions = [c for c in b.get("conditions") or [] if isinstance(c, dict)]
        for a in b.get("actions") or []:
            if isinstance(a, dict) and a.get("type"):
                out.append({"type": a["type"], "action_id": a.get("action_id"), "branch_id": b.get("branch_id"),
                            "conditions": conditions})
    return out


def _check(ob: dict, actions: list[dict]) -> dict:
    """Compare one Athena obligation with the PAM's actions of the same type."""
    row = {k: ob.get(k) for k in ("id", "description", "action_type", "strength", "when", "sources", "note")}
    if not ob.get("action_type"):
        return {**row, "status": NOT_CHECKABLE, "pam_branches": [],
                "detail": "no Domain Pack action type for it, so it can't be checked"}
    same = [a for a in actions if a["type"] == ob["action_type"]]
    row["pam_branches"] = sorted({str(a["branch_id"]) for a in same})
    required = ob.get("strength") == "required"
    if not same:
        return {**row, "status": MISSING, "detail": "never planned"}
    always = [a for a in same if not a["conditions"]]
    when = ob.get("when") or []
    if not when:
        if always or not required:
            return {**row, "status": MATCH, "detail": "planned" + ("" if always else " (under a condition)")}
        return {**row, "status": ONLY_SOMETIMES,
                "detail": "the answer key says always; the PAM only when " + _conditions(same[0]["conditions"])}
    uncovered = [c for c in when if not always and not any(_covers(a["conditions"], c) for a in same)]
    if not uncovered:
        return {**row, "status": MATCH, "detail": "planned" + (" (always, not only when required)" if always else "")}
    detail = "not planned when " + " or ".join(_condition(c) for c in uncovered)
    return {**row, "status": CONDITION_MISSING if required else PARTIAL, "detail": detail}


def _covers(conditions: list[dict], trigger: dict) -> bool:
    """True when a PAM branch condition fires for Athena's trigger (same question, overlapping answers)."""
    wanted = {_norm(v) for v in trigger.get("values") or []}
    for c in conditions:
        if c.get("slot_id") != trigger.get("slot_id"):
            continue
        values = {_norm(v) for v in c.get("values") or []}
        op = c.get("operator", "equals")
        if op in ("equals", "in") and values & wanted:
            return True
        if op in ("not_equals", "not_in") and wanted - values:
            return True
    return False


def _norm(value: Any) -> str:
    return str(value).strip().lower()


OPERATOR_WORDS = {"equals": ": ", "in": ": ", "not_equals": " is not ", "not_in": " is not ",
                  "greater_than": " > ", "less_than": " < "}


def _condition(c: dict) -> str:
    op = OPERATOR_WORDS.get(c.get("operator") or "equals", ": ")
    return f"{str(c.get('slot_id', '')).replace('_', ' ')}{op}{'/'.join(str(v) for v in c.get('values') or [])}"


def _conditions(conditions: list[dict]) -> str:
    return " and ".join(_condition(c) for c in conditions) or "always"


def _label(row: dict) -> str:
    return str(row.get("action_type") or row.get("id")).replace("_", " ")


def _brief(action: dict) -> dict:
    return {"type": action["type"], "branch_id": action["branch_id"], "when": _conditions(action["conditions"])}


def _brief_branch(b: dict) -> dict:
    return {"branch_id": b.get("branch_id"), "title": b.get("title"),
            "applies_to_outcomes": b.get("applies_to_outcomes") or [],
            "when": _conditions([c for c in b.get("conditions") or [] if isinstance(c, dict)]),
            "actions": [a.get("type") for a in b.get("actions") or [] if isinstance(a, dict)]}
