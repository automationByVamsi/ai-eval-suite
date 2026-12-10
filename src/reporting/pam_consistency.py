"""
The Consistency view for a PAM case run more than once (REPS > 1): each run's verdict, then each answer-key rule
and action with what the PAM did in every run. Rows that change between runs are tinted. No LLM.
"""

from __future__ import annotations

from typing import Any

from src.core.results import ERROR, FAIL, PASS, CaseResult
from src.reporting import dashboard_parts as ui
from src.reporting.pam_report import ACTIONS, PAM_METRICS, RULES, outcome_names, pam_model_html, pam_verdict, words

PAM_CONSISTENCY_CSS = """
.pc-runs { display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:8px; margin:6px 0 14px; }
.pc-run { border:1px solid var(--border); border-radius:10px; padding:9px 11px; background:var(--surface);
  border-top:4px solid var(--muted); }
.pc-run.good { border-top-color:#16a34a; } .pc-run.bad { border-top-color:#dc2626; }
.pc-run.warn { border-top-color:#d97706; }
.pc-run-name { font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); }
.pc-run-verdict { font-weight:700; font-size:14px; margin:2px 0 3px; }
.pc-run-why { font-size:12px; color:var(--ink-2); line-height:1.4; }
.pc-summary { font-size:13.5px; line-height:1.6; margin:2px 0 10px; }
table.grid td.pc-cell, table.grid th.pc-cell { text-align:center; white-space:nowrap; }
table.grid td.pc-ok { color:#15803d; } table.grid td.pc-no { color:#b91c1c; font-weight:600; }
table.grid td.pc-na { color:var(--muted); }
.pc-count { font-size:11.5px; color:var(--muted); }
details.pc-pam { border:1px solid var(--border); border-radius:8px; padding:6px 10px; margin:6px 0; }
details.pc-pam > summary { cursor:pointer; font-weight:600; font-size:13px; }
"""


def is_pam_case(reps: list[CaseResult]) -> bool:
    return any(r.name in PAM_METRICS for c in reps for r in c.results)


def pam_consistency(reps: list[CaseResult]) -> dict[str, Any] | None:
    """The data behind the view, or None when the case has no PAM check."""
    if not is_pam_case(reps):
        return None
    runs = [_run(c) for c in reps]
    rules = _grid([_rows(c, RULES) for c in reps], _rule_cell)
    actions = _grid([_rows(c, ACTIONS) for c in reps], _action_cell)
    return {"runs": runs, "rules": rules, "actions": actions, "summary": _summary(runs, rules, actions)}


def _run(case: CaseResult) -> dict:
    v = pam_verdict(case.results)
    if case.error or not v or v["status"] == ERROR:
        return {"status": ERROR, "verdict": "Not checked", "why": ui.short(case.error or (v or {}).get("summary", ""), 140)}
    return {"status": v["status"], "verdict": "Matches the key" if v["status"] == PASS else "Differs from the key",
            "why": ui.short(v["summary"], 140)}


def _rows(case: CaseResult, metric: str) -> dict | None:
    result = next((r for r in case.results if r.name == metric), None)
    rows = (result.details or {}).get("rows") if result else None
    if not rows:
        return None
    if metric == RULES:
        return {f"Rule {r['id']}: {r['situation']}": r for r in rows if r["status"] != "not_checkable"}
    return {f"{outcome_names(r.get('outcome', 'not_upheld'))}: {words(r['action'])} ({r['rule']})": r for r in rows}


def _rule_cell(row: dict) -> tuple[str, bool]:
    pams = {tuple(v["pam"]) for v in row["variants"]}
    text = (outcome_names(row["variants"][0]["pam"]) if len(pams) == 1 else
            " / ".join(outcome_names(v["pam"]) for v in row["variants"]))
    return text, row["status"] == PASS


def _action_cell(row: dict) -> tuple[str, bool]:
    return ("✓" if row["status"] == PASS else "✗"), row["status"] == PASS


def _grid(per_run: list[dict | None], cell) -> list[dict]:
    labels = []
    for found in per_run:
        for label in found or {}:
            if label not in labels:
                labels.append(label)
    rows = []
    for label in labels:
        cells = [None if found is None or label not in found else cell(found[label]) for found in per_run]
        seen = [c for c in cells if c is not None]
        right = sum(ok for _, ok in seen)
        rows.append({"label": label, "cells": cells, "right": right, "of": len(seen),
                     "varies": len({text for text, _ in seen}) > 1})
    return rows


def _summary(runs: list[dict], rules: list[dict], actions: list[dict]) -> list[str]:
    checked = [r for r in runs if r["status"] in (PASS, FAIL)]
    lines = [f"The PAM matched the answer key in <b>{sum(r['status'] == PASS for r in checked)} of {len(checked)}</b> "
             "checked runs" + (f" ({len(runs) - len(checked)} not checked)." if len(checked) < len(runs) else ".")]
    changed = [r["label"].split(":")[0] for r in rules if r["varies"]]
    lines.append("The PAM decides every rule the same way in every run." if not changed else
                 f"The PAM's decision changes between runs for <b>{', '.join(changed)}</b>.")
    always_wrong = [r["label"].split(":")[0] for r in rules + actions if r["of"] and r["right"] == 0]
    if always_wrong:
        lines.append(f"Wrong in every run (a stable fault): <b>{ui.esc(', '.join(always_wrong))}</b>.")
    return lines


def pam_consistency_html(reps: list[CaseResult]) -> str:
    """The view as HTML (report grid and chip styles plus PAM_CONSISTENCY_CSS), or "" when not a PAM case."""
    data = pam_consistency(reps)
    if not data:
        return ""
    kind = {PASS: "good", FAIL: "bad", ERROR: "warn"}
    cards = "".join(f'<div class="pc-run {kind[r["status"]]}"><div class="pc-run-name">Run {c.rep + 1}</div>'
                    f'<div class="pc-run-verdict">{ui.esc(r["verdict"])}</div>'
                    f'<div class="pc-run-why">{ui.esc(r["why"])}</div></div>' for r, c in zip(data["runs"], reps))
    out = ['<ul class="pc-summary">' + "".join(f"<li>{line}</li>" for line in data["summary"]) + "</ul>",
           f'<div class="pc-runs">{cards}</div>']
    heads = [c.rep + 1 for c in reps]
    if data["rules"]:
        out.append(_table("What the PAM decides for each rule", data["rules"], heads))
    if data["actions"]:
        out.append(_table("Actions for each outcome", data["actions"], heads))
    out.append('<div class="caption">Red = differs from the answer key · tinted rows change between runs · '
               '– = run not checked.</div>')
    models = "".join(f'<details class="pc-pam"><summary>Run {c.rep + 1}: the PAM</summary>{model}</details>'
                     for c in reps if (model := pam_model_html((c.details or {}).get("procedure_application_model"))))
    if models:
        out.append('<div class="card-label" style="margin-top:14px">The PAM in each run</div>' + models)
    return "".join(out)


def _table(title: str, rows: list[dict], heads: list[int]) -> str:
    head = "".join(f'<th class="pc-cell">Run {h}</th>' for h in heads)
    body = "".join(
        f'<tr class="{"differs" if r["varies"] else ""}"><td>{ui.esc(r["label"])}'
        f'<div class="pc-count">right in {r["right"]} of {r["of"]} runs</div></td>'
        + "".join('<td class="pc-cell pc-na">–</td>' if c is None else
                  f'<td class="pc-cell {"pc-ok" if c[1] else "pc-no"}">{ui.esc(c[0])}</td>' for c in r["cells"])
        + "</tr>" for r in rows)
    return (f'<div class="card-label" style="margin-top:12px">{ui.esc(title)}</div><div class="grid-wrap">'
            f'<table class="grid"><thead><tr><th></th>{head}</tr></thead><tbody>{body}</tbody></table></div>')
