"""
Plain-English justification for a PAM case, built from fixed sentence templates (no LLM).
It reads the M01 (scenarios) and M02 (input sweep) details and says, in order:
  1. the verdict and the main reason,
  2. where the PAM contradicts Athena (fails the case),
  3. what the PAM does that Athena does not support (needs SME confirmation, shown even on a pass),
  4. notes: assumptions and what could not be tested.
"""

from __future__ import annotations

from typing import Any

from src.core.results import ERROR, FAIL, PASS
from src.reporting import dashboard_parts as ui

M01, M02 = "pam_decision_logic_correctness", "pam_reference_agreement"
OUTCOME_NAMES = {"upheld": "Upheld", "not_upheld": "Not upheld", "drop_to_bau": "Drop to BAU"}


def pam_justification(results: list) -> dict | None:
    """The justification for one case, or None when the case has no PAM metric."""
    by_name = {r.name: r for r in results if r.name in (M01, M02)}
    if not by_name:
        return None
    m01 = by_name.get(M01)
    m02 = by_name.get(M02)
    d1 = (m01.details or {}) if m01 else {}
    d2 = (m02.details or {}) if m02 else {}

    contradictions = _contradictions(d1, d2)
    statuses = [r.status for r in by_name.values()]
    if FAIL in statuses:
        status = FAIL
        first = contradictions[0] if contradictions else _failed_reason(by_name.values())
        headline = f"❌ FAIL: {_lower_first(first)}"
        if len(contradictions) > 1:
            headline += f" (+{len(contradictions) - 1} more below)"
    elif PASS in statuses:
        status = PASS
        where = "every situation Athena decides" if m02 and m02.status == PASS else "every test scenario"
        headline = f"✅ PASS: the PAM matches Athena in {where}."
    else:
        status = ERROR
        reason = next((r.reason for r in by_name.values() if r.reason), "the metrics could not run.")
        headline = f"⚠️ NOT SCORED: {reason}"
    return {"status": status, "headline": headline, "contradictions": contradictions,
            "not_supported": _not_supported(d2), "notes": _notes(d1, d2)}


def pam_justification_html(results: list) -> str:
    """The justification as an HTML block, or "" when the case has no PAM metric."""
    j = pam_justification(results)
    if not j:
        return ""
    kind = {PASS: "good", FAIL: "bad"}.get(j["status"], "warn")
    parts = [f'<div class="pj-head pj-{kind}">{_html(j["headline"])}</div>']
    for title, items in [("❌ Contradicts Athena", j["contradictions"]),
                         ("⚠️ Not supported by Athena: needs SME confirmation", j["not_supported"]),
                         ("Notes", j["notes"])]:
        if items:
            parts.append(f'<div class="sub-title">{ui.esc(title)}</div><ul class="pj-list">'
                         + "".join(f"<li>{_html(item)}</li>" for item in items) + "</ul>")
    return '<div class="md-block pj">' + "".join(parts) + "</div>"


def pam_justification_markdown(results: list) -> str:
    """The same justification as Markdown, for the dashboard."""
    j = pam_justification(results)
    if not j:
        return ""
    lines = [f"**{j['headline']}**"]
    for title, items in [("❌ Contradicts Athena", j["contradictions"]),
                         ("⚠️ Not supported by Athena: needs SME confirmation", j["not_supported"]),
                         ("Notes", j["notes"])]:
        if items:
            lines += ["", f"**{title}**"] + [f"- {item}" for item in items]
    return "\n".join(lines)


# --- 1. Contradicts Athena: a different outcome (fails the case) ---------------------------------------------

def _contradictions(d1: dict, d2: dict) -> list[str]:
    groups = d2.get("groups") or {}
    lines = []
    for g in groups.get("disagree") or []:
        lines.append(f"In {_situations(g['count'])} the PAM says {_outcomes(g['pam_outcome'])} where Athena says "
                     f"{_outcomes(g['athena_outcome'])}: {_situation(g)}. {_why(g)}")
    for g in groups.get("pam_conflict") or []:
        lines.append(f"In {_situations(g['count'])} the PAM gives conflicting outcomes "
                     f"({_outcomes(g['pam_outcome'], ' and ')}) where Athena says {_outcomes(g['athena_outcome'])}: "
                     f"{_situation(g)}. Paths: {_paths(g['pam_paths'])}.")
    for g in groups.get("pam_missing") or []:
        lines.append(f"In {_situations(g['count'])} the PAM has no decision where Athena says "
                     f"{_outcomes(g['athena_outcome'])}: {_situation(g)}.")
    if not lines:      # M02 did not run or found nothing: use the M01 scenario failures
        for row in d1.get("scenarios") or []:
            if row.get("status") == "fail":
                paths = [p.get("path_id") for p in row.get("matched_paths") or []]
                lines.append(f"Scenario {row['id']}: {_sentence(row.get('description'))} Athena: "
                             f"{_outcomes(row.get('expected_outcome'))} · PAM: {_outcomes(row.get('actual_outcome'))}"
                             + (f" ({_paths(paths)})." if paths else "."))
    return lines


def _why(g: dict) -> str:
    paths = _paths(g["pam_paths"])
    if g.get("athena_checks_pam_doesnt"):
        return (f"Why: {paths} doesn't check {_slots(g['athena_checks_pam_doesnt'])}, "
                f"which Athena uses to decide {_outcomes(g['athena_outcome'])} here.")
    if g.get("pam_checks_athena_doesnt"):
        return (f"Why: {paths} decides using {_slots(g['pam_checks_athena_doesnt'])}, "
                f"which Athena doesn't use here.")
    return f"Why: {paths} checks the same things as Athena but gives a different outcome."


# --- 2-3. Not supported by Athena: made-up decisions, conditions and questions ------------------------------

def _not_supported(d2: dict) -> list[str]:
    groups = d2.get("groups") or {}
    lines = []
    explained = set()
    for g in groups.get("pam_only") or []:
        explained.update(g["pam_paths"])
        lines.append(f"Made-up decision (not testable): the PAM says {_outcomes(g['pam_outcome'])} when "
                     f"{_situation(g)} ({_situations(g['count'])}); Athena doesn't say what happens here. "
                     f"Path: {_paths(g['pam_paths'])}.")
    for bucket in ("disagree", "pam_conflict"):
        explained.update(p for g in groups.get(bucket) or [] for p in g["pam_paths"])
    outcome_of = _path_outcomes(d2)
    unconfirmed = [p for p in d2.get("pam_paths_not_confirmed") or [] if p not in explained]
    if unconfirmed:
        lines.append("PAM outcomes Athena never states: " + "; ".join(
            f"{_outcomes(outcome_of.get(p))} ({_code(p)})" for p in unconfirmed) + ".")
    for row in d2.get("condition_comparison") or []:
        path, outcome = row.get("closest_pam_path"), _outcomes(row.get("outcome"))
        if not path:
            continue
        if row.get("extra_in_pam"):
            lines.append(f"Made-up condition: {_code(path)} ({outcome}) also checks "
                         f"{_slots(row['extra_in_pam'])}; Athena doesn't ask for this to decide {outcome}.")
        if row.get("missing_in_pam"):
            lines.append(f"Dropped condition: {_code(path)} ({outcome}) doesn't check "
                         f"{_slots(row['missing_in_pam'])}; Athena requires it for {outcome}.")
    for q in d2.get("pam_added_questions") or []:
        why = f": {_sentence(q.get('why'))}" if q.get("why") else "."
        lines.append(f"Made-up question: the PAM added {_code(q['key'])}, which is not in the Domain Pack{why}")
    for g in groups.get("pam_gap_question") or []:
        lines.append(f"In {_situations(g['count'])} the outcome depends on a question the PAM added: Athena says "
                     f"{_outcomes(g['athena_outcome'])}, PAM says {_outcomes(g['pam_outcome'])} when "
                     f"{_situation(g)}.")
    return lines


# --- Notes: assumptions and what could not be tested -------------------------------------------------------

def _notes(d1: dict, d2: dict) -> list[str]:
    lines = []
    for row in d1.get("scenarios") or []:
        if row.get("status") == "athena_undecided" and row.get("description"):
            lines.append(f"Not testable: Athena doesn't say what happens in scenario {row['id']} "
                         f"({_sentence(row['description']).rstrip('.')}).")
    for row in d2.get("condition_comparison") or []:
        for text in row.get("unexpressed") or []:
            lines.append(f"Assumed: Athena requires “{text}” for {_outcomes(row.get('outcome'))}, but the "
                         "Domain Pack has no question for it, so it was scored as if it holds.")
    for rule in d2.get("skipped_rules") or []:
        if rule.get("reason"):      # rules without a reason are ones Athena leaves undecided: covered above
            lines.append(f"Athena rule {_code(rule.get('id'))} was not used: {_sentence(rule.get('reason'))}")
    coverage = d2.get("reference_coverage")
    if isinstance(coverage, (int, float)) and coverage < 0.95:
        lines.append(f"The Athena rules cover only {coverage:.0%} of situations (needs 95%), so agreement "
                     "was not scored.")
    return lines


# --- Wording helpers --------------------------------------------------------------------------------------

def _situation(g: dict) -> str:
    parts = [_input(slot, values) for slot, values in (g.get("situation") or {}).items()]
    return ", ".join(parts) or "any inputs"


def _input(slot: str, values: list) -> str:
    name = slot.replace("_", " ")
    if len(values) == 1 and isinstance(values[0], bool):
        return f"{name}: {'yes' if values[0] else 'no'}"
    return f"{name}: " + " or ".join(str(v) for v in values)


def outcome_names(value: Any, empty: str = "no outcome", joiner: str = " / ") -> str:
    """Readable outcome names: ["drop_to_bau"] -> "Drop to BAU"."""
    values = value if isinstance(value, list) else [value] if value else []
    return joiner.join(OUTCOME_NAMES.get(v, str(v).replace("_", " ").capitalize()) for v in values) or empty


def _outcomes(value: Any, joiner: str = " / ") -> str:
    return outcome_names(value, joiner=joiner)


def _slots(slots: list) -> str:
    return ", ".join(s.replace("_", " ") for s in slots)


def _paths(paths: list) -> str:
    return ", ".join(_code(p) for p in paths) or "no PAM path"


def _situations(n: int) -> str:
    return f"{n} situation" if n == 1 else f"{n} situations"


def _path_outcomes(d2: dict) -> dict:
    out = {}
    for rows in (d2.get("groups") or {}).values():
        for g in rows:
            if len(g["pam_paths"]) == 1 and len(g["pam_outcome"]) == 1:
                out[g["pam_paths"][0]] = g["pam_outcome"][0]
    out.update({str(p["path_id"]): p.get("outcome") for p in d2.get("pam_paths") or [] if isinstance(p, dict)})
    return out


def _failed_reason(results) -> str:
    return next((r.reason for r in results if r.status == FAIL and r.reason), "the PAM does not match Athena.")


def _code(value: Any) -> str:
    return f"`{value}`"


def _sentence(text: Any) -> str:
    text = str(text or "").strip()
    return text if not text or text.endswith((".", "!", "?")) else text + "."


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _html(text: str) -> str:
    """Escape, then show `code` spans in monospace."""
    pieces = ui.esc(text).split("`")
    return "".join(f'<span class="mono">{p}</span>' if i % 2 else p for i, p in enumerate(pieces))


JUSTIFICATION_CSS = """
.pj-head { font-size:13.5px; font-weight:600; padding:8px 10px; border-radius:8px; margin-bottom:6px; }
.pj-good { background:var(--good-bg, #e9f7ef); } .pj-bad { background:var(--bad-bg, #fdecea); }
.pj-warn { background:var(--warn-bg, #fff6e0); }
.pj-list { margin:2px 0 6px 18px; padding:0; font-size:12.5px; line-height:1.5; }
"""
