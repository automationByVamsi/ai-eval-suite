"""
The report for the evidence binding checks (binding_reliability, binding_confirmed): one verdict line and one row
per fact (the agent's value and status, what it cites, how it was checked and the result), plus, for REPS > 1,
each fact's value and status in every run. Reuses the PAM report's styles. Used by the HTML report and the dashboard.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from src.core.results import ERROR, FAIL, PASS, SKIP, CaseResult
from src.reporting import dashboard_parts as ui

RELIABILITY, CONFIRMED = "binding_reliability", "binding_confirmed"
MISSED, RATIONALE, QUESTIONS = "binding_missed_evidence", "binding_rationale", "binding_questions"
BINDING_METRICS = (RELIABILITY, CONFIRMED, MISSED, RATIONALE, QUESTIONS)
ACRONYMS = {"cpa": "CPA", "pwal": "PWAL", "bau": "BAU", "dni": "D&I"}
STATUS_WORDS = {"confirmed": "Confirmed (not asked)", "inferred": "Inferred (asked if it decides)", "gap": "Gap (asked if it decides)",
                "human_provided": "Colleague's answer"}


def words(name: Any) -> str:
    return " ".join(ACRONYMS.get(w, w) for w in str(name).split("_"))


def _results(results: list) -> dict:
    return {r.name: r for r in results if r.name in BINDING_METRICS}


def is_binding_case(results: list) -> bool:
    return bool(_results(results))


def binding_verdict(results: list) -> dict | None:
    """{status, headline, problems, summary} for one run's bindings, or None when the case has no binding check."""
    found = _results(results)
    if not found:
        return None
    problems = []
    for name in BINDING_METRICS:
        r = found.get(name)
        if r and r.status == FAIL:
            problems += [f"{words(row['slot'])}: {row['reason']}" for row in r.details.get("rows") or []
                         if row.get("status") == FAIL]
    errors = [r.reason for r in found.values() if r.status == ERROR]
    if problems:
        status = FAIL
        headline = f"❌ FAIL: {len(problems)} binding problem{'s' * (len(problems) != 1)} (see the facts table)."
    elif errors:
        status, headline, problems = ERROR, f"⚠️ NOT FULLY CHECKED: {errors[0]}", errors[:1]
    elif any(r.status == PASS for r in found.values()):
        status = PASS
        headline = ("✅ PASS: every binding cites real items, every confirmed value is proven, nothing the case file "
                    "settles is asked, every rationale is faithful and nothing confirmed is asked again.")
    else:
        status = ERROR
        why = next((r.reason for r in found.values() if r.reason), "the checks could not run.")
        headline, problems = f"⚠️ NOT CHECKED: {why}", [why]
    return {"status": status, "headline": headline, "problems": problems,
            "summary": problems[0] if problems else "Every binding is backed by the case file."}


def binding_case_html(results: list, view: Any = None) -> str:
    """The verdict and the facts table, or "" when the case has no binding check."""
    verdict = binding_verdict(results)
    if not verdict:
        return ""
    kind = {PASS: "good", FAIL: "bad"}.get(verdict["status"], "warn")
    found = _results(results)
    out = [f'<div class="pr-head pr-{kind}">{ui.esc(verdict["headline"])}</div>']
    rel = {r["slot"]: r for r in (found.get(RELIABILITY).details.get("rows") or [])} if RELIABILITY in found else {}
    conf_result = found.get(CONFIRMED)
    conf = {r["slot"]: r for r in (conf_result.details.get("rows") or [])} if conf_result else {}
    extra: dict = {}                                       # missed evidence / rationale / questions rows, by fact
    for name in (MISSED, RATIONALE, QUESTIONS):
        for row in (found[name].details.get("rows") or []) if name in found else []:
            extra.setdefault(row["slot"], []).append(row)
    bindings = (view or {}).get("bindings") if isinstance(view, dict) else None
    if not bindings:
        bindings = [{"slot_id": s, "value": r.get("value"), "status": r.get("agent_status"), "support": r.get("support")}
                    for s, r in rel.items()]
    if bindings:
        out.append('<div class="pr-note">One row per fact the PAM needs. Only <b>confirmed</b> values skip the '
                   "colleague's question, so they must be proven and not asked again. Gaps and inferred values are "
                   "asked when they can still change the outcome; a gap the case file already settles is a fail. Every "
                   "rationale must say only what its cited items say.</div>")
        out.append(_facts_table(bindings, rel, conf, extra))
    details = conf_result.details if conf_result else {}
    if details.get("intake_notes"):
        out.append('<div class="pr-note"><b>Case intake:</b> ' + " ".join(ui.esc(n) for n in details["intake_notes"])
                   + "</div>")
    if details.get("sme"):
        out.append('<div class="pr-note"><b>Raise with SME:</b> ' + " ".join(ui.esc(n) for n in details["sme"])
                   + "</div>")
    return "".join(out)


def _facts_table(bindings: list, rel: dict, conf: dict, extra: dict | None = None) -> str:
    body = []
    for b in bindings:
        if not isinstance(b, dict):
            continue
        slot, status = b.get("slot_id"), b.get("status")
        r, c = rel.get(slot) or {}, conf.get(slot)
        problems = [x for x in (r if r.get("status") == FAIL else {}, c if c and c.get("status") == FAIL else {}) if x]
        problems += [x for x in (extra or {}).get(slot) or [] if x.get("status") == FAIL]
        if problems:
            cls, result = "pr-no", " ".join(p["reason"] for p in problems)
            fault = next((p.get("fault") for p in problems if p.get("fault")), "")
            if fault:
                result += f" Fault: {fault}."
        elif any(x.get("status") == ERROR for x in (extra or {}).get(slot) or []):
            cls = "pr-na"
            result = "Not judged: " + next(x["reason"] for x in extra[slot] if x.get("status") == ERROR)
        elif c and c.get("status") == ERROR:
            cls, result = "pr-na", f"Not judged: {c['reason']}"
        elif c and c.get("status") == SKIP:
            cls, result = "pr-na", c["reason"]
        elif c:
            cls, result = "pr-ok", c["reason"]
        elif r.get("status") == PASS:
            cls, result = "pr-ok", "Status matches what it cites."
        else:
            cls, result = "pr-na", r.get("reason") or "Not checked."
        cites = ", ".join(str(s) for s in b.get("support") or []) or "—"
        how = (c or {}).get("by") or ("Rule" if r else "")
        body.append(f'<tr><td>{ui.esc(words(slot))}</td><td>{ui.esc(b.get("value"))}</td>'
                    f'<td>{ui.esc(STATUS_WORDS.get(status, status))}</td><td class="row-reason">{ui.esc(cites)}</td>'
                    f'<td>{ui.esc(how)}</td><td class="{cls}">{ui.esc(result)}</td></tr>')
    return ('<div class="grid-wrap"><table class="grid"><thead><tr><th>Fact</th><th>Agent\'s value</th><th>Status</th>'
            '<th>Cites</th><th>Checked by</th><th>Result</th></tr></thead><tbody>' + "".join(body) + "</tbody></table></div>")


# --- overview ---------------------------------------------------------------------------------------------

def binding_run_summary(cases: list) -> dict | None:
    verdicts = [v for c in cases if (v := binding_verdict(c.results))]
    if not verdicts:
        return None
    checked = [v for v in verdicts if v["status"] in (PASS, FAIL)]
    wrong = Counter()
    for c in cases:
        for name in BINDING_METRICS:
            r = next((x for x in c.results if x.name == name), None)
            for row in (r.details.get("rows") or []) if r and r.status == FAIL else []:
                if row.get("status") == FAIL:
                    wrong[words(row["slot"])] += 1
    return {"runs": len(verdicts), "checked": len(checked), "passed": sum(v["status"] == PASS for v in checked),
            "wrong": wrong.most_common()}


def binding_summary_html(cases: list) -> str:
    """The overview's top block for an evidence binding run, or "" for other suites."""
    s = binding_run_summary(cases)
    if not s:
        return ""
    ok = s["checked"] and s["passed"] == s["checked"]
    head = f"{s['passed']} of {s['checked']} runs bind every fact correctly"
    if s["checked"] < s["runs"]:
        head += f" · {s['runs'] - s['checked']} not fully checked"
    rows = "".join(f'<tr><td>{ui.esc(fact)}</td><td>wrong in {n} of {s["checked"]}</td></tr>' for fact, n in s["wrong"])
    table = (f'<div class="grid-wrap"><table class="grid"><thead><tr><th>Fact bound wrongly</th><th>How often</th>'
             f'</tr></thead><tbody>{rows}</tbody></table></div>') if rows else ""
    return f'<div class="pr-head pr-{"good" if ok else "bad"}">{"✅" if ok else "❌"} {ui.esc(head)}</div>{table}'


# --- consistency (REPS > 1): watched, not gated ---------------------------------------------------------------

def binding_consistency_html(reps: list[CaseResult]) -> str:
    """Each run's verdict, then each fact's value and status per run (changing rows tinted), or "" when the case
    has no binding check."""
    if not any(is_binding_case(c.results) for c in reps):
        return ""
    per_run = [{b.get("slot_id"): b for b in (((c.details or {}).get("evidence_binding") or {}).get("bindings") or [])
                if isinstance(b, dict)} for c in reps]
    slots = list(dict.fromkeys(s for run in per_run for s in run))
    kind = {PASS: "good", FAIL: "bad", ERROR: "warn"}
    cards = []
    for c in reps:
        v = binding_verdict(c.results) or {"status": ERROR, "headline": "Not checked", "summary": ""}
        word = {PASS: "Pass", FAIL: "Fail"}.get(v["status"], "Not checked")
        cards.append(f'<div class="pc-run {kind.get(v["status"], "warn")}"><div class="pc-run-name">Run {c.rep + 1}</div>'
                     f'<div class="pc-run-verdict">{word}</div><div class="pc-run-why">{ui.esc(v["summary"])}</div></div>')
    rows, changed = [], []
    for slot in slots:
        cells = [run.get(slot) for run in per_run]
        shown = [None if b is None else f"{b.get('value')} ({b.get('status')})" for b in cells]
        varies = len({s for s in shown}) > 1
        if varies:
            changed.append(words(slot))
        rows.append(f'<tr class="{"differs" if varies else ""}"><td>{ui.esc(words(slot))}</td>'
                    + "".join('<td class="pc-cell pc-na">–</td>' if s is None else
                              f'<td class="pc-cell">{ui.esc(s)}</td>' for s in shown) + "</tr>")
    same = len(slots) - len(changed)
    summary = [f"<b>{same} of {len(slots)}</b> facts have the same value and status in every run."]
    if changed:
        summary.append("Changes between runs (LLM variability; watched, not failed): <b>"
                       + ui.esc(", ".join(changed)) + "</b>.")
    head = "".join(f'<th class="pc-cell">Run {c.rep + 1}</th>' for c in reps)
    return ('<ul class="pc-summary">' + "".join(f"<li>{line}</li>" for line in summary) + "</ul>"
            f'<div class="pc-runs">{"".join(cards)}</div>'
            '<div class="card-label" style="margin-top:12px">Each fact in each run: value (status)</div>'
            f'<div class="grid-wrap"><table class="grid"><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<div class="caption">Tinted rows change between runs · – = the fact wasn\'t bound in that run.</div>')
