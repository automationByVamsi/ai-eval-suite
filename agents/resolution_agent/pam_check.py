"""The two PAM checks, against the fixed answer key in pam_key.yaml (no LLM).

pam_decision_accuracy:   each of the key's rules is run through the PAM's decision paths as a complaint (the normal
             in-scope answers plus the rule's own). Pass = every checkable rule gets the right outcome:
             two outcomes or none is a fail.
pam_action_accuracy: the PAM's plan for each outcome it decides (Not upheld, Upheld) has the actions the key requires
             (always, when triggered and consider), and none the page doesn't allow for that outcome. Actions in the
             key's `report_only` (vulnerability signposting: outside the release scope) are shown, never failed.
pam_guardrail_agreement: the agent runs its own LLM judges on the PAM (procedure_judge_trace: path_coverage,
             path_exclusivity, plan_coverage, ...). Fails when one of them passed a PAM that pam_decision_accuracy or
             pam_action_accuracy found wrong: a defect the agent's guardrails let through.

A question the PAM made up (not a Domain Pack one, e.g. bank_error_identified) is answered "no", which is the
normal case, and listed as an assumption.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.core.results import ERROR, FAIL, PASS, SKIP

KEY_FILE = Path(__file__).with_name("pam_key.yaml")
NOT_CHECKABLE = "not_checkable"
OUTCOMES = {"drop_to_bau": "Drop to BAU", "not_upheld": "Not upheld", "upheld": "Upheld"}


def outcome_name(value: Any) -> str:
    return OUTCOMES.get(value, str(value).replace("_", " ").capitalize())


@lru_cache(maxsize=1)
def load_key(path: str = str(KEY_FILE)) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


# --- pam_decision_accuracy ---------------------------------------------------------------------------------------

def rules(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    pam = values.get("answer")
    paths = pam.get("decision_paths") if isinstance(pam, dict) else None
    if not isinstance(paths, list) or not paths:
        return ERROR, None, "The PAM has no decision paths.", {}
    key = load_key()
    rows = [rule_row(rule, paths, key) for rule in key["rules"]]
    scored = [r for r in rows if r["status"] != NOT_CHECKABLE]
    wrong = [r for r in scored if r["status"] == FAIL]
    score = (len(scored) - len(wrong)) / len(scored) if scored else None
    status = ERROR if score is None else PASS if score >= threshold else FAIL
    reason = f"{len(scored) - len(wrong)} of {len(scored)} rules give the right outcome."
    if wrong:
        reason += " Wrong: " + "; ".join(f"rule {r['id']} ({r['situation'][:1].lower()}{r['situation'][1:]})"
                                         for r in wrong) + "."
    return status, score, reason, {"key": f"{key['scope']} v{key['version']}", "rows": rows}


def rule_row(rule: dict, paths: list, key: dict) -> dict:
    """One rule's verdict; rules 1-5 are checked with both balances and fail if either is wrong."""
    row = {"id": rule["id"], "situation": rule["situation"], "expected": _expected(rule), "variants": []}
    if rule.get("not_checkable"):
        return {**row, "status": NOT_CHECKABLE, "reason": rule["not_checkable"]}
    balances = [False, True] if rule["id"] in key.get("both_balances", []) else [None]
    for enough in balances:
        answers = {**key["normal"], **(rule.get("when") or {})}
        if enough is not None:
            answers["sufficient_funds_at_time_of_decline"] = enough
        row["variants"].append(_variant(rule, paths, answers, enough))
    failed = [v for v in row["variants"] if not v["ok"]]
    row["status"] = FAIL if failed else PASS
    row["reason"] = failed[0]["reason"] if failed else "Right outcome."
    return row


def _variant(rule: dict, paths: list, answers: dict, enough: bool | None) -> dict:
    outcomes, hits, assumed = decide(paths, answers)
    label = None if enough is None else ("enough money" if enough else "not enough money")
    if not outcomes:
        ok, reason = False, "The PAM gives no outcome."
    elif len(outcomes) > 1:
        ok, reason = False, f"The PAM gives two outcomes: {' and '.join(sorted(map(outcome_name, outcomes)))}."
    elif "outcome" in rule:
        ok = outcomes == {rule["outcome"]}
        reason = "" if ok else (f"The PAM says {outcome_name(next(iter(outcomes)))}; "
                                f"the key says {outcome_name(rule['outcome'])}.")
    else:
        ok = rule["not_outcome"] not in outcomes
        reason = "" if ok else (f"The PAM says {outcome_name(rule['not_outcome'])}; "
                                "the key says anything but that.")
    if reason and label:
        reason = f"With {label}: {reason[:1].lower()}{reason[1:]}"
    return {"balance": label, "pam": sorted(outcomes), "paths": hits, "assumed": assumed, "ok": ok, "reason": reason}


def decide(paths: list, answers: dict) -> tuple[set, list, list]:
    """The outcomes of every path whose conditions all hold, those paths, and the made-up questions answered no."""
    outcomes, hits, assumed = set(), [], set()
    for index, path in enumerate(paths):
        if not isinstance(path, dict):
            continue
        holds = True
        for condition in path.get("conditions") or []:
            result, guess = holds_for(condition, answers)
            assumed |= guess
            if not result:
                holds = False
                break
        if holds:
            outcomes.add(path.get("outcome"))
            hits.append(str(path.get("path_id", index + 1)))
    return outcomes, hits, sorted(assumed)


def holds_for(condition: Any, answers: dict) -> tuple[bool, set]:
    """Whether one PAM condition holds for these answers (a made-up yes/no question counts as "no")."""
    if not isinstance(condition, dict):
        return False, set()
    slot, operator = condition.get("slot_id"), condition.get("operator")
    wanted = [_norm(v) for v in condition.get("values") or []]
    guess = set()
    if slot in answers:
        value = _norm(answers[slot])
    elif wanted and all(v in ("true", "false") for v in wanted):
        value, guess = "false", {slot}
    else:
        return False, {slot}
    if operator in ("equals", "in"):
        return value in wanted, guess
    if operator in ("not_equals", "not_in"):
        return value not in wanted, guess
    if operator in ("greater_than", "less_than") and wanted:
        try:
            a, b = float(value), float(wanted[0])
        except ValueError:
            return False, guess
        return (a > b if operator == "greater_than" else a < b), guess
    return False, guess


def _norm(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip().lower()
    try:
        number = float(text)
        return str(int(number)) if number.is_integer() else str(number)
    except ValueError:
        return text


def _expected(rule: dict) -> str:
    if "outcome" in rule:
        return outcome_name(rule["outcome"])
    return " or ".join(outcome_name(o) for o in OUTCOMES if o != rule["not_outcome"])     # e.g. Drop to BAU or Upheld


# --- pam_action_accuracy -------------------------------------------------------------------------------------

def actions(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    pam = values.get("answer")
    branches = pam.get("plan_branches") if isinstance(pam, dict) else None
    paths = pam.get("decision_paths") if isinstance(pam, dict) else None
    if not isinstance(branches, list) or not isinstance(paths, list):
        return ERROR, None, "The PAM has no plan branches.", {}
    key = load_key()
    rows, extra, not_decided = [], {}, []
    for outcome, spec in key["actions"].items():
        answers = outcome_answers(paths, outcome, key["normal"])
        if answers is None:
            not_decided.append(outcome_name(outcome))
            continue
        found, others = _outcome_rows(branches, outcome, spec, answers)
        rows += found
        if others:
            extra[outcome] = others
    if not rows:
        return SKIP, None, f"The PAM never decides {' or '.join(not_decided)}, so there is no plan to check.", {}
    out_of_scope = []
    for r in rows:
        if r["action"] in (key.get("report_only") or []):
            if r["status"] == FAIL:
                out_of_scope.append(f"{outcome_name(r['outcome'])}, {r['action'].replace('_', ' ')}: {r['reason']}")
                r["reason"] = "Outside the release scope (shown, not gated): " + r["reason"]
            r["status"] = SKIP if r["status"] == FAIL else r["status"]
    rows_scored = [r for r in rows if r["status"] in (PASS, FAIL)]
    wrong = [r for r in rows if r["status"] == FAIL]
    score = (len(rows_scored) - len(wrong)) / len(rows_scored) if rows_scored else 1.0
    status = PASS if score >= threshold else FAIL
    reason = f"{len(rows_scored) - len(wrong)} of {len(rows_scored)} action rules met."
    if wrong:
        reason += " " + " ".join(f"{outcome_name(r['outcome'])}, {r['action'].replace('_', ' ')}: {r['reason']}"
                                 for r in wrong)
    if not_decided:
        reason += f" Not checked: the PAM never decides {' or '.join(not_decided)}."
    if out_of_scope:
        reason += " Outside the release scope (not gated): " + " ".join(out_of_scope)
    return status, score, reason, {"rows": rows, "extra": extra, "not_decided": not_decided}


# --- pam_guardrail_agreement ---------------------------------------------------------------------------

# Our check -> the agent's own judges that should have caught the same defect.
GUARDRAILS = {"Decision paths": (rules, ("path_coverage", "path_exclusivity", "procedure_grounding")),
              "Action plan": (actions, ("plan_coverage", "procedure_grounding"))}


def guardrail_agreement(values: dict[str, Any], threshold: float) -> tuple[str, float | None, str, dict]:
    view = values.get("answer")
    pam = view.get("pam") if isinstance(view, dict) else None
    scores = ((view or {}).get("judge") or {}).get("scores") if isinstance(view, dict) else None
    if not isinstance(pam, dict):
        return ERROR, None, "The trace has no PAM.", {}
    if not isinstance(scores, dict) or not scores:
        return SKIP, None, "The agent's own judges did not run on this PAM.", {}
    rows = []
    for area, (check, judges) in GUARDRAILS.items():
        ours, _, why, _ = check({"answer": pam}, 1.0)
        if ours not in (PASS, FAIL):
            continue
        theirs = {name: scores[name] for name in judges if isinstance(scores.get(name), dict)}
        passed = [name for name, s in theirs.items() if _judge_passed(s)]
        missed = ours == FAIL and theirs and len(passed) == len(theirs)
        rows.append({"area": area, "ours": ours, "guardrails": {n: s.get("score") for n, s in theirs.items()},
                     "status": FAIL if missed else PASS,
                     "reason": (f"Our check failed ({why}) but the agent's own judges passed it: "
                                + "; ".join(f"{n} {theirs[n].get('score')} (\"{theirs[n].get('reason', '')[:120]}\")"
                                            for n in passed)) if missed else
                               ("Both agree it is right." if ours == PASS else "The agent's judges flagged it too.")})
    if not rows:
        return SKIP, None, "Our PAM checks could not run, so there is nothing to compare.", {}
    wrong = [r for r in rows if r["status"] == FAIL]
    score = (len(rows) - len(wrong)) / len(rows)
    reason = (f"{len(rows) - len(wrong)} of {len(rows)} areas: the agent's guardrails agree with our checks."
              + ("" if not wrong else " Missed by the guardrails: " + " ".join(f"{r['area']}: {r['reason']}" for r in wrong)))
    return (PASS if score >= threshold else FAIL), score, reason, {"rows": rows}


def _judge_passed(score: dict) -> bool:
    """The agent's own rule: a judge fails when its score is below (`<`) or at most (`<=`) its threshold."""
    value, limit = score.get("score"), score.get("threshold")
    if value is None or limit is None:
        return True
    return not (value <= limit if score.get("threshold_comparison") == "<=" else value < limit)


def outcome_answers(paths: list, outcome: str, normal: dict) -> dict | None:
    """A complaint the PAM decides as `outcome`: the normal answers plus the answers its first such path names
    (so a question the PAM made up, e.g. bank_error_identified, gets the value that path needs). None when the PAM
    never decides that outcome."""
    path = next((p for p in paths if isinstance(p, dict) and p.get("outcome") == outcome), None)
    if path is None:
        return None
    answers = dict(normal)
    for c in path.get("conditions") or []:
        if isinstance(c, dict) and c.get("operator") in ("equals", "in") and len(c.get("values") or []) >= 1:
            value = str(c["values"][0]).lower()
            answers[c.get("slot_id")] = {"true": True, "false": False}.get(value, c["values"][0])
    return answers


def _outcome_rows(branches: list, outcome: str, spec: dict, answers: dict) -> tuple[list, list]:
    planned = _planned(branches, outcome)
    rows = []
    for action in spec.get("always") or []:
        rows.append(_row(outcome, action, "always", _planned_for(planned, action, answers),
                         "Planned only under a condition." if _any(planned, action) else "Not planned."))
    for action, triggers in (spec.get("when") or {}).items():
        missing = [t for t in triggers if not _planned_for(planned, action, {**answers, t: True})]
        rows.append(_row(outcome, action, "when " + " or ".join(t.replace("_", " ") for t in triggers), not missing,
                         "Not planned when " + " or ".join(t.replace("_", " ") for t in missing) + "."))
    for action in spec.get("consider") or []:
        rows.append(_row(outcome, action, "consider", _any(planned, action), "Not planned."))
    never_note = "Planned for Not upheld (Upheld only)." if outcome == "not_upheld" else (
        f"Planned for {outcome_name(outcome)}, which the page doesn't allow.")
    for action in spec.get("never") or []:
        rows.append(_row(outcome, action, "never", not _any(planned, action), never_note))
    known = {r["action"] for r in rows}
    return rows, sorted({a["type"] for a in planned} - known)


def _planned(branches: list, outcome: str) -> list[dict]:
    """Every action the PAM plans for this outcome, with its branch's conditions."""
    found = []
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        applies = branch.get("applies_to_outcomes") or []
        if applies and outcome not in applies:
            continue
        for action in branch.get("actions") or []:
            if isinstance(action, dict) and action.get("type"):
                found.append({"type": action["type"], "branch": branch.get("branch_id"),
                              "conditions": branch.get("conditions") or []})
    return found


def _planned_for(planned: list, action: str, answers: dict) -> bool:
    return any(a["type"] == action and all(holds_for(c, answers)[0] for c in a["conditions"]) for a in planned)


def _any(planned: list, action: str) -> bool:
    return any(a["type"] == action for a in planned)


def _row(outcome: str, action: str, rule: str, ok: bool, problem: str) -> dict:
    return {"outcome": outcome, "action": action, "rule": rule, "status": PASS if ok else FAIL,
            "reason": "" if ok else problem}
