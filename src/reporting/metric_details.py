"""
Readable detail for metrics that return structured diagnostics, for the HTML report.
Today: PAM scenario verdicts (M01, details["scenarios"]) and the input sweep (M02, details["counts"]).
Any other metric returns "", so its report stays as it was.
"""

from __future__ import annotations

from typing import Any

from src.reporting import dashboard_parts as ui
from src.reporting.pam_justification import (condition_words, id_words, inputs_words, outcome_names, slot_words,
                                              value_words)

RESULT_KIND = {"pass": "good-soft", "fail": "bad-soft", "non_evaluable": "warn-soft", "athena_undecided": "plain",
               "pam_question": "plain"}
RESULT_TEXT = {"non_evaluable": "not scored", "athena_undecided": "undecided by Athena",
               "pam_question": "depends on PAM's own question"}
BUCKETS = [("agree", "Agree", "good-soft"), ("disagree", "Different outcome", "bad-soft"),
           ("pam_missing", "No PAM path", "bad-soft"), ("pam_conflict", "Conflicting PAM paths", "bad-soft"),
           ("pam_gap_question", "Depends on a question the PAM added", "warn-soft"),
           ("pam_only", "PAM decides, Athena silent", "warn-soft"),
           ("reference_conflict", "Athena rules overlap", "warn-soft"), ("both_undecided", "Both undecided", "plain")]


def metric_details_html(result: Any) -> str:
    """The detail block for one result, or "" when the metric has none."""
    details = result.details or {}
    if isinstance(details.get("scenarios"), list):
        return _scenarios(result, details)
    if isinstance(details.get("counts"), dict) and "condition_comparison" in details:
        return _sweep(details)
    return ""


def _scenarios(result: Any, d: dict) -> str:
    chips = "".join(ui.chip(text, kind) for text, kind in [
        (f"{d.get('passed', 0)} passed", "good-soft"), (f"{d.get('failed', 0)} failed", "bad-soft"),
        (f"{d.get('non_evaluable', 0)} not scored", "warn-soft"),
        (f"{d.get('athena_undecided', 0)} undecided by Athena", "plain"),
        (f"{d.get('pam_question', 0)} depend on PAM's own question", "plain"),
        (f"{d.get('scored_with_assumptions', 0)} with assumptions", "plain")] if not text.startswith("0 "))
    rows = "".join(
        f'<tr><td><b>{ui.esc(id_words(r["id"]))}</b>{_small(r.get("description"))}</td>'
        f'<td class="inputs">{ui.esc(inputs_words(r.get("predicates")))}</td>'
        f'<td><b>{ui.esc(outcome_names(r.get("expected_outcome"), "—"))}</b></td>'
        f'<td><b>{ui.esc(outcome_names(r.get("actual_outcome"), "—"))}</b>'
        f'{_small(", ".join(str(p["path_id"]) for p in r.get("matched_paths") or []), mono=True)}</td>'
        f'<td>{ui.chip(_verdict_text(r), RESULT_KIND.get(r["status"], "plain"))}'
        f'{_small(r.get("reason") if r["status"] != "pass" or r.get("assumptions") else "")}</td></tr>'
        for r in d["scenarios"])
    return (f'<div class="md-block"><div class="card-label">Step 3 · Test scenarios we wrote from Athena (M01)'
            f'<span class="count">{chips}</span></div><div class="caption">Each scenario is a complaint we made up '
            'from the Athena page, with the outcome Athena gives it. We ran it through the PAM and compared.</div>'
            '<div class="grid-wrap scroll-lg"><table class="grid"><tr><th>Scenario</th><th>Answers we gave</th>'
            f'<th>Athena says</th><th>PAM says</th><th>Result</th></tr>{rows}</table></div></div>')


def _verdict_text(row: dict) -> str:
    athena, pam = outcome_names(row.get("expected_outcome"), "—"), outcome_names(row.get("actual_outcome"), "—")
    return {"pass": f"✓ Both say {athena}", "fail": f"✗ Different: {pam} vs {athena}",
            "athena_undecided": "Not a test: Athena undecided",
            "pam_question": "Not a test: depends on the PAM's own question"}.get(row["status"], "Not scored")


def pam_setup_html(results: list) -> str:
    """Steps 1-2 of a PAM case: the PAM the agent built and Athena's rules (the answer key)."""
    d = next((r.details or {} for r in results if r.name == "pam_reference_agreement"), {})
    paths, rules = d.get("pam_paths") or [], d.get("athena_rules") or []
    if not paths and not rules:
        return ""
    parts = []
    if paths:
        rows = "".join(f'<tr><td class="mono">{ui.esc(p["path_id"])}</td><td>{_when(p.get("conditions"))}</td>'
                       f'<td class="nowrap"><b>{ui.esc(outcome_names(p.get("outcome")))}</b></td></tr>' for p in paths)
        parts.append('<div class="card-label">Step 1 · The decision rules the agent built (PAM)</div>'
                     '<div class="caption">The agent read Athena and wrote these rules. The first one whose '
                     'conditions all hold gives the outcome.</div><div class="grid-wrap"><table class="grid">'
                     f'<tr><th>PAM path</th><th>When</th><th>Outcome</th></tr>{rows}</table></div>')
    if rules:
        rows = "".join(
            f'<tr><td><b>{ui.esc(id_words(r["id"]))}</b></td><td>{_when(r.get("when"))}'
            + "".join(f'<div class="caption">+ assumed: {ui.esc(t)} (the Domain Pack can&#x27;t ask this)</div>'
                      for t in r.get("unexpressed") or [])
            + f'</td><td class="nowrap"><b>{ui.esc(_rule_outcome(r))}</b></td></tr>' for r in rules)
        parts.append('<div class="card-label" style="margin-top:16px">Step 2 · What Athena says (our answer key)'
                     '</div><div class="caption">Written from the Athena page without seeing the PAM.</div>'
                     '<div class="grid-wrap"><table class="grid">'
                     f'<tr><th>Athena rule</th><th>When</th><th>Outcome</th></tr>{rows}</table></div>')
    return '<div class="md-block">' + "".join(parts) + "</div>"


def _rule_outcome(rule: dict) -> str:
    return "Athena doesn't say" if rule.get("undecided") else outcome_names(rule.get("outcome"))


def _when(conditions: Any) -> str:
    items = [ui.esc(condition_words(c)) for c in conditions or []]
    return " <b>and</b> ".join(items) or "always"


def _sweep(d: dict) -> str:
    counts = d.get("counts") or {}
    coverage = d.get("reference_coverage")
    chips = (ui.chip(f"{d.get('combinations', 0)} combinations", "accent")
             + (ui.chip(f"Athena coverage {coverage:.0%}", "good-soft" if coverage >= 0.95 else "warn-soft")
                if isinstance(coverage, (int, float)) else ""))
    tiles = "".join(f'<span class="tile">{ui.chip(str(counts.get(key, 0)), kind)}<span>{ui.esc(name)}</span></span>'
                    for key, name, kind in BUCKETS if counts.get(key) or key == "agree")
    parts = [f'<div class="card-label">Step 4 · Every possible combination of answers (M02)<span class="count">'
             f'{chips}</span></div><div class="tiles">{tiles}</div>']

    rows = "".join(
        f'<tr><td><b>{ui.esc(id_words(r["rule"]))}</b></td><td>{ui.esc(outcome_names(r.get("outcome"), "—"))}</td>'
        f'<td class="mono">{ui.esc(r.get("closest_pam_path") or "—")}</td>'
        f'<td>{_list([slot_words(x) for x in r.get("missing_in_pam") or []], "bad")}</td>'
        f'<td>{_list([slot_words(x) for x in r.get("extra_in_pam") or []], "warn")}</td>'
        f'<td>{_list(r.get("unexpressed"), "muted")}</td></tr>'
        for r in d.get("condition_comparison") or [])
    if rows:
        parts.append('<div class="sub-title">Each Athena rule vs the PAM path that gives the same outcome</div>'
                     '<div class="grid-wrap">'
                     '<table class="grid"><tr><th>Athena rule</th><th>Outcome</th><th>Closest PAM path</th>'
                     "<th>Athena checks this, PAM doesn't</th><th>PAM checks this, Athena doesn't</th>"
                     "<th>Athena condition with no Domain Pack question</th></tr>"
                     f'{rows}</table></div>')
    if added := d.get("pam_added_questions"):
        parts.append('<div class="sub-title">Questions the PAM added (not in the Domain Pack)</div>' + "".join(
            f'<div class="caption"><span class="mono">{ui.esc(q["key"])}</span> ({ui.esc(q.get("value_type") or "?")})'
            f' — {ui.esc(q.get("why") or "")}</div>' for q in added))
    if unconfirmed := d.get("pam_paths_not_confirmed"):
        parts.append(f'<div class="caption">PAM paths that never match an Athena decision: '
                     f'<span class="mono">{ui.esc(", ".join(unconfirmed))}</span></div>')
    if skipped := d.get("skipped_rules"):
        parts.append('<div class="caption">Athena rules left out (no usable outcome or condition): '
                     + ui.esc("; ".join(f"{r['id']}: {r.get('reason') or 'Athena leaves it undecided'}" for r in skipped)) + "</div>")

    parts.append(_combinations(d))
    return '<div class="md-block">' + "".join(parts) + "</div>"


def _situation_text(group: dict) -> str:
    text = ", ".join(f"{slot_words(slot)}: " + " or ".join(_value(v) for v in values)
                     for slot, values in (group.get("situation") or {}).items()) or "every in-scope complaint"
    return text[:1].upper() + text[1:]


def _value(value: Any) -> str:
    return {True: "yes", False: "no"}.get(value, str(value)) if isinstance(value, bool) else str(value)


def _list(values: Any, kind: str) -> str:
    items = values or []
    return "".join(ui.chip(str(v), f"{kind}-soft" if kind != "muted" else "plain") for v in items) or "—"


def _small(text: Any, mono: bool = False) -> str:
    return f'<div class="caption{" mono" * mono}">{ui.esc(text)}</div>' if text else ""


COMBINATION_RESULT = {"agree": ("✓ Match", "good-soft"), "disagree": ("✗ Different outcome", "bad-soft"),
                      "pam_missing": ("✗ No PAM outcome", "bad-soft"), "pam_conflict": ("✗ Two PAM outcomes", "bad-soft"),
                      "pam_only": ("⚠ Only the PAM decides", "warn-soft"),
                      "pam_gap_question": ("⚠ Depends on PAM's own question", "warn-soft"),
                      "reference_conflict": ("⚠ Athena rules overlap", "warn-soft"),
                      "both_undecided": ("– Neither decides", "plain")}


def _combinations(d: dict) -> str:
    """Every combination as a table: the ones to look at first (open), then all of them (folded)."""
    table = d.get("combination_table") or {}
    slots, rows = table.get("slots") or [], table.get("rows") or []
    if not rows:
        return ""
    asked = [c["slot_id"] for r in d.get("athena_rules") or [] for c in r.get("when") or []]
    order = sorted(range(len(slots)), key=lambda i: asked.index(slots[i]) if slots[i] in asked else len(asked))
    head = "".join(f"<th>{ui.esc(slot_words(slots[i]))}</th>" for i in order)

    def body(selected: list) -> str:
        return "".join(
            f'<tr><td class="num">{i}</td><td>{ui.chip(*COMBINATION_RESULT.get(bucket, (bucket, "plain")))}</td>'
            f'<td class="nowrap"><b>{ui.esc(outcome_names(athena, "—"))}</b></td>'
            f'<td class="nowrap"><b>{ui.esc(outcome_names(pam, "—"))}</b>{_small(", ".join(paths), mono=True)}</td>'
            + "".join(f"<td>{ui.esc(value_words(values[j]))}</td>" for j in order) + "</tr>"
            for i, (values, athena, pam, paths, bucket) in selected)

    numbered = list(enumerate(rows, 1))
    flagged = [r for r in numbered if r[1][4] not in ("agree", "both_undecided")]
    table_head = f'<tr><th>#</th><th>Result</th><th>Athena says</th><th>PAM says</th>{head}</tr>'
    out = ""
    if flagged:
        out += (f'<details open class="combo"><summary>{len(flagged)} combinations to look at</summary>'
                f'<div class="grid-wrap"><table class="grid compact">{table_head}{body(flagged)}</table></div></details>')
    out += (f'<details class="combo"><summary>All {len(rows)} combinations</summary><div class="grid-wrap scroll-lg">'
            f'<table class="grid compact">{table_head}{body(numbered)}</table></div></details>')
    return out


DETAILS_CSS = """
.md-block { margin-top:10px; }
.sub-title { font-size:12.5px; font-weight:700; color:var(--ink-2); margin:12px 0 6px; }
.scroll-lg { max-height:460px; overflow:auto; }
.tiles { display:flex; flex-wrap:wrap; gap:8px; margin:6px 0 4px; }
.tile { display:inline-flex; gap:6px; align-items:center; font-size:12.5px; color:var(--ink-2);
  background:var(--surface-2); border:1px solid var(--border); border-radius:8px; padding:4px 8px; }
table.grid.compact td, table.grid.compact th { font-size:12px; padding:4px 8px; white-space:nowrap; }
table.grid.compact td.mono { white-space:normal; min-width:200px; max-width:320px; }
.md-block table.grid td { vertical-align:top; }
.md-block table.grid td.mono { word-break:break-word; max-width:240px; }
.md-block table.grid td.why { min-width:300px; }
.md-block table.grid td.inputs { min-width:260px; max-width:420px; font-size:12px; color:var(--ink-2); }
details.combo { margin:8px 0; } details.combo > summary { cursor:pointer; font-weight:600; font-size:13px; }
table.grid td.num { color:var(--muted); } table.grid td.nowrap { white-space:nowrap; }
"""
