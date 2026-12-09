"""
Plain-English justification for a PAM case, built from fixed sentence templates (no LLM).
It reads the M01 (scenarios) and M02 (input sweep) details and says, in order:
  1. the verdict in one line,
  2. where the PAM differs from our answer key (fails the case),
  3. what the PAM does that Athena does not support (needs SME confirmation, shown even on a pass),
  4. notes: assumptions and what could not be tested.
Each finding has a full text (for the case) and a short text (for the run summary).
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from src.core.results import ERROR, FAIL, PASS
from src.reporting import dashboard_parts as ui
from src.reporting.json_view import json_block

M01, M02 = "pam_decision_logic_correctness", "pam_reference_agreement"
PAM_METRICS = (M01, M02)
OUTCOME_NAMES = {"upheld": "Upheld", "not_upheld": "Not upheld", "drop_to_bau": "Drop to BAU"}
ACRONYMS = {"cpa": "CPA", "bau": "BAU", "pam": "PAM", "pwal": "PWAL", "atm": "ATM", "id": "ID"}
SECTIONS = [("contradictions", "❌ Differs from the answer key (fails the case)"),
            ("not_supported", "⚠️ Needs SME confirmation (the answer key doesn't decide)"),
            ("differences", "Where the PAM's rules differ from the answer key's"),
            ("notes", "Notes")]


def pam_justification(results: list) -> dict | None:
    """The justification for one case, or None when the case has no PAM metric."""
    by_name = {r.name: r for r in results if r.name in PAM_METRICS}
    if not by_name:
        return None
    m02 = by_name.get(M02)
    d1 = (by_name[M01].details or {}) if M01 in by_name else {}
    d2 = (m02.details or {}) if m02 else {}

    contradictions, items = _contradictions(d1, d2), _not_supported(d2)
    not_supported = [i for i in items if i["sme"]]           # Athena is silent: only an SME can say
    differences = [i for i in items if not i["sme"]]         # rule-shape differences, already scored above
    statuses = [r.status for r in by_name.values()]
    counts = d2.get("counts") or {}
    decided = sum(counts.get(k, 0) for k in ("agree", "disagree", "pam_missing", "pam_conflict"))
    wrong = decided - counts.get("agree", 0)
    if FAIL in statuses:
        status = FAIL
        if decided and wrong:
            headline = f"❌ FAIL: the PAM differs from the answer key in {wrong} of {decided} situations."
        elif d1.get("failed"):
            headline = f"❌ FAIL: {d1['failed']} of {d1.get('planned', 0)} answer-key scenarios get a different outcome."
        else:
            headline = f"❌ FAIL: {_failed_reason(by_name.values())}"
        summary = contradictions[0]["short"] if contradictions else headline.removeprefix("❌ FAIL: ")
    elif PASS in statuses:
        status = PASS
        where = (f"all {decided} situations the answer key decides" if decided and m02 and m02.status == PASS
                 else "every answer-key scenario")
        headline = f"✅ PASS: the PAM matches the answer key in {where}."
        summary = "Matches the answer key."
    else:
        status = ERROR
        summary = next((r.reason for r in by_name.values() if r.reason), "the metrics could not run.")
        headline = f"⚠️ NOT SCORED: {summary}"
    if not_supported and status != ERROR:
        n = len(not_supported)
        headline += f" {n} point{'s' * (n > 1)} need{'s' * (n == 1)} SME confirmation."
    return {"status": status, "headline": headline, "summary": summary,
            "contradictions": [c["text"] for c in contradictions],
            "not_supported": [n["text"] for n in not_supported],
            "differences": [n["text"] for n in differences],
            "sme_points": [n["short"] for n in not_supported],
            "notes": _notes(d1, d2)}


def pam_justification_html(results: list) -> str:
    """The justification as an HTML block, or "" when the case has no PAM metric."""
    j = pam_justification(results)
    if not j:
        return ""
    kind = {PASS: "good", FAIL: "bad"}.get(j["status"], "warn")
    parts = [f'<div class="pj-head pj-{kind}">{_html(j["headline"])}</div>']
    for key, title in SECTIONS:
        if j[key]:
            parts.append(f'<div class="sub-title">{ui.esc(title)}</div><ul class="pj-list">'
                         + "".join(f"<li>{_html(item)}</li>" for item in j[key]) + "</ul>")
    return '<div class="md-block pj">' + "".join(parts) + "</div>"


def pam_justification_markdown(results: list) -> str:
    """The same justification as Markdown, for the dashboard."""
    j = pam_justification(results)
    if not j:
        return ""
    lines = [f"**{j['headline']}**"]
    for key, title in SECTIONS:
        if j[key]:
            lines += ["", f"**{title}**"] + [f"- {item}" for item in j[key]]
    return "\n".join(lines)


# --- 1. Differs from the answer key: a different outcome (fails the case) ---------------------------------------------

def _contradictions(d1: dict, d2: dict) -> list[dict]:
    groups = d2.get("groups") or {}
    items = []
    for g in groups.get("disagree") or []:
        pam, athena, where = _outcomes(g["pam_outcome"]), _outcomes(g["athena_outcome"]), _situation(g)
        items.append(_item(f"In {_situations(g['count'])} the PAM says {pam} where the answer key says {athena}: {where}. "
                           f"{_why(g)}", f"PAM says {pam} where the answer key says {athena} for {where}."))
    for g in groups.get("pam_conflict") or []:
        athena, where = _outcomes(g["athena_outcome"]), _situation(g)
        items.append(_item(f"In {_situations(g['count'])} the PAM gives conflicting outcomes "
                           f"({_outcomes(g['pam_outcome'], ' and ')}) where the answer key says {athena}: {where}. "
                           f"Paths: {_paths(g['pam_paths'])}.",
                           f"PAM gives two outcomes where the answer key says {athena} for {where}."))
    for g in groups.get("pam_missing") or []:
        athena, where = _outcomes(g["athena_outcome"]), _situation(g)
        items.append(_item(f"In {_situations(g['count'])} the PAM has no decision where the answer key says {athena}: "
                           f"{where}.", f"PAM has no decision where the answer key says {athena} for {where}."))
    if not items:      # M02 did not run or found nothing: use the M01 scenario failures
        for row in d1.get("scenarios") or []:
            if row.get("status") == "fail":
                pam, athena = _outcomes(row.get("actual_outcome")), _outcomes(row.get("expected_outcome"))
                paths = [p.get("path_id") for p in row.get("matched_paths") or []]
                items.append(_item(f"Scenario {id_words(row['id'])}: {_sentence(row.get('description'))} "
                                   f"Answer key: {athena} · PAM: {pam}" + (f" ({_paths(paths)})." if paths else "."),
                                   f"PAM says {pam} where the answer key says {athena} ({id_words(row['id'])})."))
    return items


def _why(g: dict) -> str:
    paths = _paths(g["pam_paths"])
    if g.get("athena_checks_pam_doesnt"):
        return (f"Why: {paths} doesn't check {_slots(g['athena_checks_pam_doesnt'])}, "
                f"which the answer key uses to decide {_outcomes(g['athena_outcome'])} here.")
    if g.get("pam_checks_athena_doesnt"):
        return f"Why: {paths} decides using {_slots(g['pam_checks_athena_doesnt'])}, which the answer key doesn't use here."
    return f"Why: {paths} checks the same things as the answer key but gives a different outcome."


# --- 2-3. Not supported by Athena: made-up decisions, conditions and questions ------------------------------

def _not_supported(d2: dict) -> list[dict]:
    groups = d2.get("groups") or {}
    items, explained = [], set()
    for g in groups.get("pam_only") or []:
        explained.update(g["pam_paths"])
        pam, where = _outcomes(g["pam_outcome"]), _situation(g)
        items.append(_item(f"Made-up decision (not testable): the PAM says {pam} when {where} "
                           f"({_situations(g['count'])}); the answer key doesn't decide this. "
                           f"Path: {_paths(g['pam_paths'])}.", f"PAM decides {pam} for {where}; the answer key doesn't decide."))
    for bucket in ("disagree", "pam_conflict"):
        explained.update(p for g in groups.get(bucket) or [] for p in g["pam_paths"])
    outcome_of = {str(p["path_id"]): p.get("outcome") for p in d2.get("pam_paths") or [] if isinstance(p, dict)}
    unconfirmed = [p for p in d2.get("pam_paths_not_confirmed") or [] if p not in explained]
    if unconfirmed:
        names = " and ".join(sorted({_outcomes(outcome_of.get(p)) for p in unconfirmed}))
        items.append(_item("PAM outcomes the answer key never gives: " + "; ".join(
            f"{_outcomes(outcome_of.get(p))} ({_code(p)})" for p in unconfirmed) + ".",
            f"PAM has a route to {names} that the answer key never gives."))
    for row in d2.get("condition_comparison") or []:
        path, outcome = row.get("closest_pam_path"), _outcomes(row.get("outcome"))
        if not path:
            continue
        if row.get("extra_in_pam"):
            extra = _slots(row["extra_in_pam"])
            items.append(_item(f"Made-up condition: {_code(path)} ({outcome}) also checks {extra}; "
                               f"the answer key doesn't ask for this to decide {outcome}.",
                               f"PAM's {outcome} rule also checks {extra}; the answer key doesn't.", sme=False))
        if row.get("missing_in_pam"):
            missing = _slots(row["missing_in_pam"])
            items.append(_item(f"Dropped condition: {_code(path)} ({outcome}) doesn't check {missing}; "
                               f"the answer key requires it for {outcome}.",
                               f"PAM's {outcome} rule skips {missing}, which the answer key requires.", sme=False))
    added = d2.get("pam_added_questions") or []
    if added:                                                # one point per case, however many questions
        items.append(_item(" ".join(
            f"Made-up question: the PAM added {_code(q['key'])}, which is not in the Domain Pack"
            + (f": {_sentence(q.get('why'))}" if q.get("why") else ".") for q in added),
            "PAM adds questions not in the Domain Pack: " + ", ".join(slot_words(q["key"]) for q in added) + "."))
    for g in groups.get("pam_gap_question") or []:
        where = _situation(g)
        items.append(_item(f"In {_situations(g['count'])} the outcome depends on a question the PAM added: the answer "
                           f"key says {_outcomes(g['athena_outcome'])}, PAM says {_outcomes(g['pam_outcome'])} when "
                           f"{where}.", f"Outcome for {where} depends on the PAM's own question.", sme=False))
    return items


# --- Notes: assumptions and what could not be tested -------------------------------------------------------

def _notes(d1: dict, d2: dict) -> list[str]:
    lines = []
    for row in d1.get("scenarios") or []:
        if row.get("status") == "athena_undecided" and row.get("description"):
            lines.append(f"Not testable: the answer key doesn't decide scenario “{id_words(row['id'])}” "
                         f"({_sentence(row['description']).rstrip('.')}).")
    for row in d2.get("condition_comparison") or []:
        for text in row.get("unexpressed") or []:
            lines.append(f"Assumed: the answer key requires “{str(text).rstrip('.')}” for {_outcomes(row.get('outcome'))}, "
                         "but the Domain Pack has no question for it, so it was scored as if it holds.")
    coverage = d2.get("reference_coverage")
    if isinstance(coverage, (int, float)) and coverage < 0.95:
        lines.append(f"The answer key covers only {coverage:.0%} of situations (needs 95%), so agreement "
                     "was not scored.")
    return lines


# --- Wording helpers --------------------------------------------------------------------------------------

def _item(text: str, short: str, sme: bool = True) -> dict:
    """One point: full text for the case, short text for the overview; sme=False for rule-shape differences."""
    return {"text": text, "short": short, "sme": sme}


def _situation(g: dict) -> str:
    """The inputs a group shares, beyond a normal in-scope complaint (scope inputs are left out upstream)."""
    parts = [_input(slot, values) for slot, values in (g.get("situation") or {}).items()]
    return ", ".join(parts) or "every in-scope complaint"


def _input(slot: str, values: list) -> str:
    if len(values) == 1 and isinstance(values[0], bool):
        return f"{slot_words(slot)}: {'yes' if values[0] else 'no'}"
    return f"{slot_words(slot)}: " + " or ".join(str(v) for v in values)


def value_words(value: Any) -> str:
    """true/"true" -> yes, false -> no, else the value."""
    text = str(value).lower()
    return {"true": "yes", "false": "no"}.get(text, str(value))


def condition_words(condition: dict) -> str:
    """{"slot_id": "funds", "operator": "in", "values": [58, 59]} -> "funds: 58 or 59"."""
    values = " or ".join(value_words(v) for v in condition.get("values") or [])
    operator = condition.get("operator")
    sign = {"not_equals": "not ", "not_in": "not ", "greater_than": "more than ", "less_than": "less than "}
    return f"{slot_words(condition.get('slot_id'))}: {sign.get(operator, '')}{values}"


def inputs_words(inputs: dict) -> str:
    """{"funds": True, "code": 58} -> "funds: yes · code: 58"."""
    return " · ".join(f"{slot_words(k)}: {value_words(v)}" for k, v in (inputs or {}).items())


def outcome_names(value: Any, empty: str = "no outcome", joiner: str = " / ") -> str:
    """Readable outcome names: ["drop_to_bau"] -> "Drop to BAU"."""
    values = value if isinstance(value, list) else [value] if value else []
    return joiner.join(OUTCOME_NAMES.get(v, str(v).replace("_", " ").capitalize()) for v in values) or empty


def _outcomes(value: Any, joiner: str = " / ") -> str:
    return outcome_names(value, joiner=joiner)


def slot_words(slot: Any) -> str:
    """A question key as words: decline_reason_cpa_block -> decline reason CPA block."""
    return " ".join(ACRONYMS.get(w, w) for w in str(slot).split("_"))


def id_words(key: Any) -> str:
    """An id as a short title: scenario_cpa_block_handoff -> CPA block handoff."""
    words = slot_words(str(key).removeprefix("scenario_").removeprefix("rule_").removeprefix("path_"))
    return words[:1].upper() + words[1:]


def _slots(slots: list) -> str:
    return ", ".join(slot_words(s) for s in slots)


def _paths(paths: list) -> str:
    return ", ".join(_code(p) for p in paths) or "no PAM path"


def _situations(n: int) -> str:
    return f"{n} situation" if n == 1 else f"{n} situations"


def _failed_reason(results) -> str:
    return next((r.reason for r in results if r.status == FAIL and r.reason), "the PAM does not match the answer key.")


def _code(value: Any) -> str:
    return f"`{value}`"


def _sentence(text: Any) -> str:
    text = str(text or "").strip()
    return text if not text or text.endswith((".", "!", "?")) else text + "."


def _html(text: str) -> str:
    """Escape, then show `code` spans in monospace."""
    pieces = ui.esc(text).split("`")
    return "".join(f'<span class="mono">{p}</span>' if i % 2 else p for i, p in enumerate(pieces))


# --- Run summary: one block for the overview ---------------------------------------------------------------

def run_summary(cases: list) -> dict | None:
    """What a leader needs from a PAM run: verdict, one line per case that did not pass, and the
    SME points (the same point found in several cases is listed once, with how many)."""
    rows = [(c, pam_justification(c.results)) for c in cases]
    rows = [(c, j) for c, j in rows if j or c.status == ERROR]
    if not any(j for _, j in rows):
        return None
    scored = [(c, j) for c, j in rows if j and j["status"] in (PASS, FAIL)]
    failed = [(c, j) for c, j in scored if j["status"] == FAIL]
    not_run = [c for c, j in rows if c.status == ERROR or (j and j["status"] == ERROR)]
    if failed:
        verdict = (FAIL, f"❌ The PAM differs from the answer key in {len(failed)} of {len(scored)} scored cases.")
    elif scored:
        verdict = (PASS, f"✅ The PAM matches the answer key in all {len(scored)} scored cases.")
    else:
        verdict = (ERROR, "⚠️ No case could be scored.")
    points: dict[str, list[str]] = {}                        # SME point -> the cases that show it
    for case, j in scored:
        for point in dict.fromkeys(j["sme_points"]):
            points.setdefault(point, []).append(case.case_id)
    return {
        "status": verdict[0], "verdict": verdict[1],
        "failed": [(c, j["summary"]) for c, j in failed],
        "not_run": [(c, not_run_reason(c)) for c in not_run],
        "sme_points": sorted(points.items(), key=lambda kv: -len(kv[1])),
        "scored": len(scored), "passed": len(scored) - len(failed),
    }


def _key_links(cases: list) -> str:
    """A download link per distinct answer key the run used, for the overview."""
    links = {}
    for case in cases:
        details = getattr(case, "details", None) or {}
        for name, label, prefix in (("pam_answer_key", "Download the answer key (JSON)", "answer-key"),
                                    ("pam_plan_key", "Download the plan answer key (JSON)", "plan-key")):
            field = details.get(name)
            if isinstance(field, dict) and isinstance(field.get("content"), dict):
                links.setdefault((name, field.get("scope"), field.get("version")),
                                 answer_key_link(field, label, prefix))
    return "".join(f" · {link}" for link in links.values())


def not_run_reason(case: Any) -> str:
    """Why a case was not scored, in one line."""
    problems = ui.problems(case)
    if not problems:
        return "could not be evaluated."
    title, reason = problems[0]["title"], ui.short(problems[0]["reason"], 160)
    if "citation" in reason.lower():
        return f"the Athena answer key could not be built ({reason.rstrip('.')}). Not an agent defect."
    return f"{title[:1].lower() + title[1:]}: {reason}"


JUSTIFICATION_CSS = """
.pj-head { font-size:14px; font-weight:650; padding:10px 12px; border-radius:8px; margin-bottom:8px; }
.pj-head { color:var(--ink); }
.pj-good { background:rgba(22,163,74,.14); } .pj-bad { background:rgba(220,38,38,.14); }
.pj-warn { background:rgba(217,119,6,.16); }
.pj-list { margin:2px 0 8px 18px; padding:0; font-size:12.8px; line-height:1.55; }
.pj-list li { margin-bottom:3px; }
.exec { border-radius:12px; padding:16px 18px; margin:4px 0 14px; border:1px solid var(--border);
  background:var(--surface); color:var(--ink); }
.exec-verdict { font-size:18px; font-weight:700; margin-bottom:4px; }
.exec-good { border-left:6px solid #16a34a; } .exec-bad { border-left:6px solid #dc2626; }
.exec-warn { border-left:6px solid #d97706; }
.exec-sub { color:var(--ink-2); font-size:13px; margin-bottom:10px; }
.exec-cols { display:grid; grid-template-columns:1fr 1fr; gap:18px; }
.exec h4 { font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--ink-2); margin:6px 0 4px; }
.exec ul { margin:0 0 0 18px; padding:0; font-size:13px; line-height:1.6; }
.key-link { font-weight:600; }
.exec .cases { color:var(--ink-2); font-size:12px; white-space:nowrap; }
@media (max-width:900px) { .exec-cols { grid-template-columns:1fr; } }
"""


def run_summary_html(cases: list) -> str:
    """The overview's top block for a PAM run, or "" for other suites."""
    s = run_summary(cases)
    if not s:
        return ""
    kind = {PASS: "good", FAIL: "bad"}.get(s["status"], "warn")
    sub = f"{s['passed']} of {s['scored']} scored cases match the answer key"
    sub += f" · {len(s['not_run'])} not scored" if s["not_run"] else ""
    left = []
    if s["failed"]:
        left.append("<h4>Fails: differs from the answer key</h4><ul>" + "".join(
            f"<li><b>{ui.esc(c.case_id)}</b> ({ui.esc(c.question)}): {_html(why)}</li>" for c, why in s["failed"])
            + "</ul>")
    if s["not_run"]:
        left.append("<h4>Not scored</h4><ul>" + "".join(
            f"<li><b>{ui.esc(c.case_id)}</b>: {_html(why)}</li>" for c, why in s["not_run"]) + "</ul>")
    if not left:
        left.append("<h4>Fails: differs from the answer key</h4><ul><li>None: every scored case matches the answer key.</li></ul>")
    right = ("<h4>Raise with SME (the answer key doesn't decide)</h4><ul>" + "".join(
        f'<li>{_html(point)} <span class="cases">{ui.esc(", ".join(ids))}</span></li>'
        for point, ids in s["sme_points"]) + "</ul>"
        if s["sme_points"] else "<h4>Raise with SME</h4><ul><li>Nothing: the PAMs only use the answer key's rules."
                                "</li></ul>")
    return (f'<div class="exec exec-{kind}"><div class="exec-verdict">{ui.esc(s["verdict"])}</div>'
            f'<div class="exec-sub">{ui.esc(sub)}{_key_links(cases)}</div>'
            f'<div class="exec-cols"><div>{"".join(left)}</div><div>{right}</div></div></div>')


# --- The answer key itself, published so reviewers can check what the PAM was compared with ---------------

def answer_key_link(field: Any, label: str = "Download the answer key (JSON)", prefix: str = "answer-key") -> str:
    """A download link for the answer key a case used (field = the case's `pam_answer_key`), or ""."""
    key = field.get("content") if isinstance(field, dict) else None
    if not isinstance(key, dict):
        return ""
    data = base64.b64encode(json.dumps(key, indent=2, ensure_ascii=False).encode("utf-8")).decode("ascii")
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{prefix}-{field.get('scope') or 'pam'}-v{field.get('version')}")
    return (f'<a class="key-link" download="{ui.esc(name)}.json" href="data:application/json;base64,{data}">'
            f'{ui.esc(label)}</a>')


def plan_key_html(field: Any) -> str:
    """The plan answer key (what Athena requires per outcome) a case's plan check used."""
    key = field.get("content") if isinstance(field, dict) else None
    if not isinstance(key, dict):
        return ""
    about = " · ".join(p for p in (f"scope {field.get('scope')}", f"version {field.get('version')}",
                                   f"drafted by {key['model']}" if key.get("model") else "") if p)
    return ('<div class="card-label">The plan answer key (JSON)</div>'
            '<div class="caption">What Athena requires a handler to do for each outcome. An LLM drafted it from the '
            'Athena pages and Python checked its quotes; it is not SME-approved. '
            f'{ui.esc(about)}.</div><div class="caption">'
            f'{answer_key_link(field, "Download the plan answer key (JSON)", "plan-key")}</div>'
            '<details><summary>Show the plan answer key</summary>' + json_block(key, open_levels=1) + '</details>')


def answer_key_html(field: Any) -> str:
    """The answer key a case was scored against: who drafted it, a download link and the full JSON."""
    key = field.get("content") if isinstance(field, dict) else None
    if not isinstance(key, dict):
        return ""
    judge = key.get("judge") if isinstance(key.get("judge"), dict) else {}
    about = " · ".join(part for part in (
        f"scope {field.get('scope')}", f"version {field.get('version')}",
        f"drafted by {key['model']}" if key.get("model") else "",
        f"reviewed by {judge['model']}" if judge.get("model") else "") if part)
    return ('<div class="card-label" style="margin-top:16px">The answer key (JSON)</div>'
            '<div class="caption">What this case was scored against. An LLM drafted it from the Athena pages and '
            'Python checked its quotes; it is not SME-approved, so a fail means "differs from this key". '
            f'{ui.esc(about)}.</div><div class="caption">{answer_key_link(field)}</div>'
            '<details><summary>Show the answer key</summary>' + json_block(key, open_levels=1) + '</details>')

