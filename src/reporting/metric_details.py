"""
Readable detail for metrics that return structured diagnostics, for the HTML report.
Today: PAM scenario verdicts (M01, details["scenarios"]) and the input sweep (M02, details["counts"]).
Any other metric returns "", so its report stays as it was.
"""

from __future__ import annotations

from typing import Any

from src.reporting import dashboard_parts as ui
from src.reporting.pam_justification import (id_words, inputs_words, outcome_names, slot_words,
                                              value_words)

RESULT_KIND = {"pass": "good-soft", "fail": "bad-soft", "non_evaluable": "warn-soft", "athena_undecided": "plain",
               "pam_question": "plain"}
RESULT_TEXT = {"non_evaluable": "not scored", "athena_undecided": "undecided by Athena",
               "pam_question": "depends on PAM's own question"}
BUCKETS = [("agree", "Agree", "good-soft"), ("disagree", "Different outcome", "bad-soft"),
           ("pam_missing", "No PAM path", "bad-soft"), ("pam_conflict", "Conflicting PAM paths", "bad-soft"),
           ("pam_gap_question", "Depends on a question the PAM added", "warn-soft"),
           ("pam_only", "PAM decides, answer key silent", "warn-soft"),
           ("reference_conflict", "Answer-key rules overlap", "warn-soft"), ("both_undecided", "Both undecided", "plain")]


def metric_details_html(result: Any) -> str:
    """The detail block for one result, or "" when the metric has none."""
    details = result.details or {}
    if isinstance(details.get("scenarios"), list):
        return _scenarios(result, details)
    if isinstance(details.get("counts"), dict) and "condition_comparison" in details:
        return _sweep(details)
    if isinstance(details.get("obligations"), list):
        return _plan(details)
    return ""


PLAN_STATUS = {"match": ("✓ Planned", "good-soft"), "missing": ("✗ Not planned", "bad-soft"),
               "condition_missing": ("✗ Missing a trigger", "bad-soft"),
               "only_sometimes": ("✗ Only under a condition", "bad-soft"),
               "partial": ("Partly planned (consider)", "warn-soft"), "not_checkable": ("Not checkable", "plain")}


def _plan(d: dict) -> str:
    """Plan check: each action the answer key requires for Not upheld, and what the PAM plans."""
    c = d.get("counts") or {}
    chips = "".join(ui.chip(t, k) for t, k in [
        (f"{c.get('matched', 0)} of {c.get('required', 0)} planned", "good-soft" if not c.get("failed") else "bad-soft"),
        (f"{c.get('wrong_outcome', 0)} for the wrong outcome", "bad-soft"),
        (f"{c.get('extra', 0)} extra (SME)", "warn-soft"), (f"{c.get('not_checkable', 0)} not checkable", "plain")]
        if not t.startswith("0 "))
    rows = "".join(
        f'<tr><td><b>{ui.esc(str(r.get("action_type") or "—").replace("_", " "))}</b>'
        f'{_small(r.get("description"))}</td>'
        f'<td>{ui.esc(r.get("strength") or "")}</td>'
        f'<td>{ui.esc(" or ".join(_when(w) for w in r.get("when") or []) or "always")}</td>'
        f'<td>{_small(", ".join(r.get("pam_branches") or []) or "—", mono=True)}</td>'
        f'<td>{ui.chip(*PLAN_STATUS.get(r["status"], (r["status"], "plain")))}{_small(r.get("detail"))}</td>'
        f'<td>{_small(_quote(r))}</td></tr>' for r in d["obligations"])
    parts = [f'<div class="md-block"><div class="card-label">Plan check · actions for Not upheld<span class="count">'
             f'{chips}</span></div><div class="caption">Each row is an action our plan answer key says Athena requires '
             'for a Not upheld outcome. We look for the same action type in the PAM\'s plan branches that apply to Not '
             'upheld, and check it fires under the same conditions. Plain code, no LLM.</div>'
             '<div class="grid-wrap"><table class="grid"><tr><th>Action</th><th>Athena says</th><th>When</th>'
             f'<th>PAM branch</th><th>Result</th><th>Athena quote</th></tr>{rows}</table></div>']
    for key, title in (("wrong_outcome", "Planned for Not upheld, but the answer key gives it only for another "
                                         "outcome (fails)"),
                       ("extra", "Planned for Not upheld, but the answer key doesn't mention it (for SME review)")):
        if d.get(key):
            parts.append(f'<div class="sub-title">{ui.esc(title)}</div><ul class="pj-list">' + "".join(
                f'<li><span class="mono">{ui.esc(a["type"])}</span> in <span class="mono">{ui.esc(a["branch_id"])}'
                f'</span> (when {ui.esc(a["when"])})</li>' for a in d[key]) + "</ul>")
    if d.get("branches"):
        rows = "".join(f'<tr><td class="mono">{ui.esc(b.get("branch_id"))}</td>'
                       f'<td>{ui.esc(", ".join(outcome_names(o) for o in b.get("applies_to_outcomes") or []) or "any")}'
                       f'</td><td>{ui.esc(b.get("when"))}</td><td>{ui.esc(", ".join(b.get("actions") or []))}</td></tr>'
                       for b in d["branches"])
        parts.append('<div class="sub-title">The PAM\'s plan branches</div><div class="grid-wrap"><table class="grid">'
                     f'<tr><th>Branch</th><th>Outcomes</th><th>When</th><th>Actions</th></tr>{rows}</table></div>')
    parts += [f'<div class="caption">{ui.esc(n)}</div>' for n in d.get("notes") or []]
    return "".join(parts) + "</div>"


def _when(condition: dict) -> str:
    return f'{slot_words(condition.get("slot_id"))}: {"/".join(value_words(v) for v in condition.get("values") or [])}'


def _quote(row: dict) -> str:
    sources = row.get("sources") or []
    return f'“{sources[0].get("passage")}” ({sources[0].get("section")})' if sources else ""


def _scenarios(result: Any, d: dict) -> str:
    chips = "".join(ui.chip(text, kind) for text, kind in [
        (f"{d.get('passed', 0)} passed", "good-soft"), (f"{d.get('failed', 0)} failed", "bad-soft"),
        (f"{d.get('non_evaluable', 0)} not scored", "warn-soft"),
        (f"{d.get('athena_undecided', 0)} undecided by the answer key", "plain"),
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
    return (f'<div class="md-block"><div class="card-label">Step 3 · Scenario check: example complaints we wrote from Athena'
            f'<span class="count">{chips}</span></div><div class="caption">Each scenario is a complaint we made up '
            'from the Athena page, with the outcome our answer key gives it. We ran it through the PAM and compared.</div>'
            '<div class="grid-wrap scroll-lg"><table class="grid"><tr><th>Scenario</th><th>Answers we gave</th>'
            f'<th>Answer key says</th><th>PAM says</th><th>Result</th></tr>{rows}</table></div></div>')


def _verdict_text(row: dict) -> str:
    athena, pam = outcome_names(row.get("expected_outcome"), "—"), outcome_names(row.get("actual_outcome"), "—")
    return {"pass": f"✓ Both say {athena}", "fail": f"✗ Different: {pam} vs {athena}",
            "athena_undecided": "Not a test: answer key undecided",
            "pam_question": "Not a test: depends on the PAM's own question"}.get(row["status"], "Not scored")


def pam_setup_html(results: list) -> str:
    """Steps 1-2 of a PAM case as decision tables with the same columns: the PAM the agent built and
    Athena's rules (the answer key). One column per question, one row per path or rule."""
    d = next((r.details or {} for r in results if r.name == "pam_reference_agreement"), {})
    paths, rules = d.get("pam_paths") or [], d.get("athena_rules") or []
    if not paths and not rules:
        return ""
    columns = list(dict.fromkeys(c["slot_id"] for item in rules + paths
                                 for c in item.get("when") or item.get("conditions") or []))
    head = "".join(f'<th class="q">{ui.esc(slot_words(c))}</th>' for c in columns)
    legend = ('<div class="caption">Each cell is the answer that row needs. <span class="dt-skip">·</span> = '
              'not checked.</div>')
    parts = []
    if paths:
        rows = "".join(f'<tr><td class="mono">{ui.esc(p["path_id"])}</td>{_cells(p.get("conditions"), columns)}'
                       f'<td class="nowrap"><b>{ui.esc(outcome_names(p.get("outcome")))}</b></td></tr>' for p in paths)
        parts.append('<div class="card-label">Step 1 · The decision rules the agent built (PAM)</div>'
                     '<div class="caption">The agent read Athena and wrote these rules. The first row whose '
                     f'answers all match gives the outcome.</div>{legend}<div class="grid-wrap"><table class="grid dt">'
                     f'<tr><th>PAM path</th>{head}<th>Outcome</th></tr>{rows}</table></div>')
    if rules:
        rows = "".join(
            f'<tr><td><b>{ui.esc(id_words(r["id"]))}</b>'
            + "".join(f'<div class="caption">+ assumes: {ui.esc(t)}</div>' for t in r.get("unexpressed") or [])
            + f'</td>{_cells(r.get("when"), columns)}<td class="nowrap"><b>{ui.esc(_rule_outcome(r))}</b></td></tr>'
            for r in rules)
        parts.append('<div class="card-label" style="margin-top:16px">Step 2 · Our answer key (drafted from Athena)'
                     '</div><div class="caption">Written from the Athena page without seeing the PAM. Same columns '
                     'as Step 1, so rows can be compared directly. “Assumes” = a condition the Domain Pack '
                     'can\'t ask.</div><div class="grid-wrap"><table class="grid dt">'
                     f'<tr><th>Answer-key rule</th>{head}<th>Outcome</th></tr>{rows}</table></div>')
    return '<div class="md-block">' + "".join(parts) + "</div>"


def _cells(conditions: Any, columns: list) -> str:
    """One cell per question: a chip with the answer the row needs, or a faint dot when it isn't checked."""
    by_slot: dict = {}
    for c in conditions or []:
        by_slot.setdefault(c["slot_id"], []).append(c)
    return "".join(f'<td class="dt-cell">{"".join(_chip(c) for c in by_slot[col])}</td>' if col in by_slot
                   else '<td class="dt-cell"><span class="dt-skip">·</span></td>' for col in columns)


def _chip(condition: dict) -> str:
    values = [value_words(v) for v in condition.get("values") or []]
    text = "·".join(v.capitalize() if v in ("yes", "no") else v for v in values)
    operator = condition.get("operator")
    prefix = {"not_equals": "not ", "not_in": "not ", "greater_than": "> ", "less_than": "< "}.get(operator, "")
    kind = {"Yes": "dt-yes", "No": "dt-no"}.get(text, "dt-val") if not prefix else "dt-not"
    return f'<span class="dt-chip {kind}">{ui.esc(prefix + text)}</span>'


def _rule_outcome(rule: dict) -> str:
    return "Answer key doesn't decide" if rule.get("undecided") else outcome_names(rule.get("outcome"))


def _sweep(d: dict) -> str:
    counts = d.get("counts") or {}
    coverage = d.get("reference_coverage")
    chips = (ui.chip(f"{d.get('combinations', 0)} combinations", "accent")
             + (ui.chip(f"Answer-key coverage {coverage:.0%}", "good-soft" if coverage >= 0.95 else "warn-soft")
                if isinstance(coverage, (int, float)) else ""))
    tiles = "".join(f'<span class="tile">{ui.chip(str(counts.get(key, 0)), kind)}<span>{ui.esc(name)}</span></span>'
                    for key, name, kind in BUCKETS if counts.get(key) or key == "agree")
    parts = [f'<div class="card-label">Step 4 · All-combinations check: every possible set of answers<span class="count">'
             f'{chips}</span></div><div class="tiles">{tiles}</div>']

    rows = "".join(
        f'<tr><td><b>{ui.esc(id_words(r["rule"]))}</b></td><td>{ui.esc(outcome_names(r.get("outcome"), "—"))}</td>'
        f'<td class="mono">{ui.esc(r.get("closest_pam_path") or "—")}</td>'
        f'<td>{_list([slot_words(x) for x in r.get("missing_in_pam") or []], "bad")}</td>'
        f'<td>{_list([slot_words(x) for x in r.get("extra_in_pam") or []], "warn")}</td>'
        f'<td>{_list(r.get("unexpressed"), "muted")}</td></tr>'
        for r in d.get("condition_comparison") or [])
    if rows:
        parts.append('<div class="sub-title">Each answer-key rule vs the PAM path that gives the same outcome</div>'
                     '<div class="grid-wrap">'
                     '<table class="grid"><tr><th>Answer-key rule</th><th>Outcome</th><th>Closest PAM path</th>'
                     "<th>Answer key checks this, PAM doesn't</th><th>PAM checks this, answer key doesn't</th>"
                     "<th>Athena condition with no Domain Pack question</th></tr>"
                     f'{rows}</table></div>')
    if added := d.get("pam_added_questions"):
        parts.append('<div class="sub-title">Questions the PAM added (not in the Domain Pack)</div>' + "".join(
            f'<div class="caption"><span class="mono">{ui.esc(q["key"])}</span> ({ui.esc(q.get("value_type") or "?")})'
            f' — {ui.esc(q.get("why") or "")}</div>' for q in added))
    if unconfirmed := d.get("pam_paths_not_confirmed"):
        parts.append(f'<div class="caption">PAM paths that never match an answer-key decision: '
                     f'<span class="mono">{ui.esc(", ".join(unconfirmed))}</span></div>')
    if skipped := d.get("skipped_rules"):
        parts.append('<div class="caption">Answer-key rules left out (no usable outcome or condition): '
                     + ui.esc("; ".join(f"{r['id']}: {r.get('reason') or 'the answer key leaves it undecided'}" for r in skipped)) + "</div>")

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
                      "reference_conflict": ("⚠ Answer-key rules overlap", "warn-soft"),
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
    table_head = f'<tr><th>#</th><th>Result</th><th>Answer key says</th><th>PAM says</th>{head}</tr>'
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
table.grid td.num { color:var(--muted); }
table.dt { table-layout:fixed; width:100%; min-width:900px; }
table.dt th:first-child { width:250px; } table.dt th:last-child { width:130px; }
table.dt td:first-child { word-break:break-word; }
table.dt th.q { white-space:normal; font-size:10.5px; line-height:1.25; text-align:center; }
table.dt td.dt-cell { text-align:center; }
.dt-chip { display:inline-block; padding:1px 8px; border-radius:999px; font-size:11.5px; font-weight:600;
  white-space:nowrap; }
.dt-yes { background:rgba(22,163,74,.16); color:#16a34a; } .dt-no { background:rgba(100,116,139,.18); }
.dt-val { background:rgba(79,70,229,.16); } .dt-not { background:rgba(217,119,6,.18); }
.dt-skip { color:var(--muted); opacity:.6; font-weight:700; } table.grid td.nowrap { white-space:nowrap; }
"""
