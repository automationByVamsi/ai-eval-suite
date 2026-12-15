"""
The report for the PAM checks (pam_decision_accuracy, pam_action_accuracy): one verdict line, the answer key's rules with what the
PAM decides, and the Not upheld actions. Used by the HTML report and the dashboard. No LLM.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from src.core.results import ERROR, FAIL, PASS, SKIP
from src.reporting import dashboard_parts as ui

RULES, ACTIONS = "pam_decision_accuracy", "pam_action_accuracy"
PAM_METRICS = (RULES, ACTIONS)
OUTCOMES = {"drop_to_bau": "Drop to BAU", "not_upheld": "Not upheld", "upheld": "Upheld"}

PAM_CSS = """
.pr-head { font-size:14.5px; font-weight:650; padding:10px 12px; border-radius:8px; margin-bottom:10px; color:var(--ink); }
.pr-good { background:rgba(22,163,74,.14); } .pr-bad { background:rgba(220,38,38,.14); }
.pr-warn { background:rgba(217,119,6,.16); }
.pr-note { font-size:12px; color:var(--ink-2); margin:4px 0 12px; }
table.grid td.pr-ok { color:#15803d; font-weight:600; } table.grid td.pr-no { color:#b91c1c; font-weight:600; }
table.grid td.pr-na { color:var(--muted); }
"""


def outcome_names(value: Any) -> str:
    values = value if isinstance(value, list) else [value] if value else []
    return " and ".join(OUTCOMES.get(v, str(v).replace("_", " ").capitalize()) for v in values) or "No outcome"


ACRONYMS = {"cpa": "CPA", "pwal": "PWAL", "bau": "BAU", "dni": "D&I", "fos": "FOS"}


def words(name: Any) -> str:
    """decline_reason_cpa_block -> decline reason CPA block."""
    return " ".join(ACRONYMS.get(w, w) for w in str(name).split("_"))


def _results(results: list) -> dict:
    return {r.name: r for r in results if r.name in PAM_METRICS}


def pam_verdict(results: list) -> dict | None:
    """{status, headline, summary} for one PAM, or None when the case has no PAM check."""
    found = _results(results)
    if not found:
        return None
    rules, actions = found.get(RULES), found.get(ACTIONS)
    problems = []
    if rules and rules.status == FAIL:
        problems += [f"Rule {r['id']} ({r['situation'].lower()}): {r['reason']}"
                     for r in rules.details.get("rows") or [] if r["status"] == FAIL]
    if actions and actions.status == FAIL:
        problems += [f"{outcome_names(r['outcome'])}, {words(r['action'])}: {r['reason']}"
                     for r in actions.details.get("rows") or [] if r["status"] == FAIL]
    if problems:
        status, headline = FAIL, f"❌ FAIL: {len(problems)} problem{'s' * (len(problems) != 1)} against the answer key."
    elif any(r.status == PASS for r in found.values()):
        status, headline = PASS, "✅ PASS: the PAM decides every checkable rule right and plans the required actions."
    else:
        status = ERROR
        why = next((r.reason for r in found.values() if r.reason), "the checks could not run.")
        headline = f"⚠️ NOT CHECKED: {why}"
        problems = [why]
    return {"status": status, "headline": headline, "problems": problems,
            "summary": problems[0] if problems else "Matches the answer key."}


def pam_case_html(results: list, pam: Any = None) -> str:
    """The verdict, the rules and actions tables and the PAM itself, or "" when the case has no PAM check."""
    verdict = pam_verdict(results)
    if not verdict:
        return ""
    kind = {PASS: "good", FAIL: "bad"}.get(verdict["status"], "warn")
    parts = [f'<div class="pr-head pr-{kind}">{ui.esc(verdict["headline"])}</div>']
    found = _results(results)
    if RULES in found and found[RULES].details.get("rows"):
        parts.append(_rules_table(found[RULES].details))
    if ACTIONS in found:
        parts.append(_actions_table(found[ACTIONS]))
    if model := pam_model_html(pam):
        parts.append('<div class="card-label" style="margin-top:14px">The PAM in this run</div>' + model)
    return "".join(parts)


# --- the PAM itself ---------------------------------------------------------------------------------

def condition_words(c: Any) -> str:
    """{"slot_id": "debit_card_decline_code", "operator": "in", "values": ["58", "59"]} -> "debit card decline code: 58 or 59"."""
    if not isinstance(c, dict):
        return "?"
    values = " or ".join({"true": "yes", "false": "no"}.get(str(v).lower(), str(v)) for v in c.get("values") or [])
    sign = {"not_equals": "not ", "not_in": "not ", "greater_than": "more than ", "less_than": "less than "}
    return f"{words(c.get('slot_id'))}: {sign.get(c.get('operator'), '')}{values}"


def _conditions(conditions: Any) -> str:
    return " · ".join(condition_words(c) for c in conditions or []) or "always"


def pam_model_html(pam: Any) -> str:
    """The PAM's decision paths and plan branches as two readable tables, or "" when there is no PAM."""
    if not isinstance(pam, dict) or not isinstance(pam.get("decision_paths"), list):
        return ""
    order = {"drop_to_bau": 0, "not_upheld": 1, "upheld": 2}
    paths = sorted((p for p in pam["decision_paths"] if isinstance(p, dict)),
                   key=lambda p: order.get(p.get("outcome"), 9))
    rows = "".join(
        f'<tr><td><b>{ui.esc(outcome_names(p.get("outcome")))}</b></td><td>{ui.esc(_conditions(p.get("conditions")))}</td>'
        f'<td class="row-reason">{ui.esc(_ref(p.get("procedure_ref")))}<div class="mono">{ui.esc(p.get("path_id", ""))}</div>'
        "</td></tr>" for p in paths)
    out = [f'<div class="pr-note">Decision paths ({len(paths)}): the outcome when every condition holds.</div>'
           '<div class="grid-wrap"><table class="grid"><thead><tr><th>Outcome</th><th>When</th><th>Athena</th></tr>'
           f'</thead><tbody>{rows}</tbody></table></div>']
    branches = [b for b in pam.get("plan_branches") or [] if isinstance(b, dict)]
    if branches:
        rows = "".join(
            f'<tr><td>{ui.esc(b.get("title") or words(b.get("branch_id")))}<div class="mono row-reason">'
            f'{ui.esc(b.get("branch_id", ""))}</div></td>'
            f'<td>{ui.esc(outcome_names(b.get("applies_to_outcomes")) if b.get("applies_to_outcomes") else "Any outcome")}</td>'
            f'<td>{ui.esc(_conditions(b.get("conditions")))}</td>'
            f'<td>{ui.esc(", ".join(words(a.get("type")) for a in b.get("actions") or [] if isinstance(a, dict)) or "—")}</td>'
            "</tr>" for b in branches)
        out.append(f'<div class="pr-note" style="margin-top:10px">Plan branches ({len(branches)}): the actions planned.</div>'
                   '<div class="grid-wrap"><table class="grid"><thead><tr><th>Branch</th><th>For</th><th>When</th>'
                   f'<th>Actions</th></tr></thead><tbody>{rows}</tbody></table></div>')
    if invented := [p.get("key") for p in pam.get("proposed_predicates") or [] if isinstance(p, dict)]:
        out.append(f'<div class="pr-note">Questions the PAM made up (not in the Domain Pack): '
                   f'{ui.esc(", ".join(words(k) for k in invented))}.</div>')
    return "".join(out)


def _ref(ref: Any) -> str:
    if not isinstance(ref, dict):
        return ""
    return " · ".join(str(x) for x in (ref.get("doc_id"), ref.get("section")) if x)


def _rules_table(d: dict) -> str:
    body = []
    for r in d["rows"]:
        if r["status"] == "not_checkable":
            pam, cls, result = "—", "pr-na", "Not checkable"
        else:
            pam = " / ".join(f"{outcome_names(v['pam'])}" + (f" ({v['balance']})" if v["balance"] else "")
                             for v in r["variants"])
            if len({tuple(v["pam"]) for v in r["variants"]}) == 1:
                pam = outcome_names(r["variants"][0]["pam"])
            cls, result = ("pr-ok", "✓") if r["status"] == PASS else ("pr-no", "✗")
        assumed = sorted({a for v in r.get("variants") or [] for a in v["assumed"]})
        note = r["reason"] if r["status"] != PASS else (
            "Assumed: " + ", ".join(words(a) for a in assumed) + " = no" if assumed else "")
        body.append(f'<tr><td>{r["id"]}</td><td>{ui.esc(r["situation"])}</td><td>{ui.esc(r["expected"])}</td>'
                    f'<td>{ui.esc(pam)}</td><td class="{cls}">{result}</td>'
                    f'<td class="row-reason">{ui.esc(note)}</td></tr>')
    return ('<div class="card-label">Decision rules · answer key ' + ui.esc(d.get("key", "")) + '</div>'
            '<div class="grid-wrap"><table class="grid"><thead><tr><th>#</th><th>Situation</th><th>Should be</th>'
            f'<th>PAM decides</th><th></th><th>Note</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>'
            '<div class="pr-note">Each rule is a normal in-scope complaint plus that rule\'s answer. Rules 1–5 are '
            'checked with and without enough money.</div>')


def _actions_table(result: Any) -> str:
    title = '<div class="card-label" style="margin-top:14px">Actions for each outcome</div>'
    if result.status in (SKIP, ERROR) or not result.details.get("rows"):
        return f'{title}<div class="pr-note">{ui.esc(result.reason)}</div>'
    body = "".join(
        f'<tr><td>{ui.esc(outcome_names(r.get("outcome", "not_upheld")))}</td><td>{ui.esc(words(r["action"]).capitalize())}</td>'
        f'<td>{ui.esc(r["rule"])}</td>'
        f'<td class="{"pr-ok" if r["status"] == PASS else "pr-no"}">{"✓" if r["status"] == PASS else "✗"}</td>'
        f'<td class="row-reason">{ui.esc(r["reason"])}</td></tr>' for r in result.details["rows"])
    notes = []
    extra = result.details.get("extra") or {}
    for outcome, actions in (extra.items() if isinstance(extra, dict) else [("not_upheld", extra)]):
        notes.append(f"Also planned for {outcome_names(outcome)} (not in the key): {', '.join(words(e) for e in actions)}.")
    if missing := result.details.get("not_decided"):
        notes.append(f"Not checked: the PAM never decides {' or '.join(missing)}.")
    note = "".join(f'<div class="pr-note">{ui.esc(n)}</div>' for n in notes)
    return (f'{title}<div class="grid-wrap"><table class="grid"><thead><tr><th>For</th><th>Action</th><th>Required</th>'
            f'<th></th><th>Note</th></tr></thead><tbody>{body}</tbody></table></div>{note}')


# --- the run's overview -------------------------------------------------------------------------------

def run_summary(cases: list) -> dict | None:
    verdicts = [(c, pam_verdict(c.results)) for c in cases]
    verdicts = [(c, v) for c, v in verdicts if v]
    if not verdicts:
        return None
    checked = [v for _, v in verdicts if v["status"] in (PASS, FAIL)]
    wrong_rules, wrong_actions = Counter(), Counter()
    labels = {}
    for c, _ in verdicts:
        found = _results(c.results)
        for r in (found.get(RULES).details.get("rows") or []) if RULES in found else []:
            labels[r["id"]] = r["situation"]
            wrong_rules[r["id"]] += r["status"] == FAIL
        for r in (found.get(ACTIONS).details.get("rows") or []) if ACTIONS in found else []:
            wrong_actions[f"{outcome_names(r.get('outcome', 'not_upheld'))}: {words(r['action'])}"] += r["status"] == FAIL
    return {"pams": len(verdicts), "checked": len(checked), "passed": sum(v["status"] == PASS for v in checked),
            "rules": [(i, labels[i], n) for i, n in sorted(wrong_rules.items()) if n],
            "actions": [(a, n) for a, n in sorted(wrong_actions.items()) if n]}


def run_summary_html(cases: list) -> str:
    """The overview's top block for a PAM run, or "" for other suites."""
    s = run_summary(cases)
    if not s:
        return ""
    ok = s["checked"] and s["passed"] == s["checked"]
    head = f"{s['passed']} of {s['checked']} PAMs match the answer key"
    if s["checked"] < s["pams"]:
        head += f" · {s['pams'] - s['checked']} not checked"
    rows = [f'<tr><td>Rule {i}: {ui.esc(label)}</td><td>wrong in {n} of {s["checked"]}</td></tr>'
            for i, label, n in s["rules"]]
    rows += [f'<tr><td>Action for {ui.esc(a)}</td><td>wrong in {n} of {s["checked"]}</td></tr>'
             for a, n in s["actions"]]
    table = (f'<div class="grid-wrap"><table class="grid"><thead><tr><th>What goes wrong</th><th>How often</th></tr>'
             f'</thead><tbody>{"".join(rows)}</tbody></table></div>') if rows else ""
    return (f'<div class="pr-head pr-{"good" if ok else "bad"}">{"✅" if ok else "❌"} {ui.esc(head)}</div>{table}')
