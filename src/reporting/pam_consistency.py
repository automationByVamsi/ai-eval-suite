"""
The Consistency view for a PAM case run more than once (REPS > 1): what actually changed between runs.

The generic view only says "passed 3 of 5" and shows each run's raw output. For the Resolution Agent
this says, per case and in plain English:
  1. each run's verdict against the answer key, side by side;
  2. what went wrong, problem by problem, and in which runs (the same problem in every run is a stable
     fault; one that comes and goes is LLM variability);
  3. the PAM's decision rules, rule by rule, and in which runs the LLM wrote them;
  4. the questions a complaint manager would see, and the Athena pages used, in each run.
Rows that change between runs are tinted. Everything comes from the run's saved results: no LLM.
"""

from __future__ import annotations

import json
from typing import Any

from src.core.results import ERROR, FAIL, PASS, CaseResult
from src.reporting import dashboard_parts as ui
from src.reporting.pam_justification import (PAM_METRICS, condition_words, outcome_names, pam_justification,
                                              slot_words)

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
.pc-summary li { margin-bottom:2px; }
.pc-section { margin-top:16px; }
.pc-section-note { font-size:12.5px; color:var(--ink-2); margin:-2px 0 6px; }
table.grid td.pc-cell, table.grid th.pc-cell { text-align:center; width:64px; }
.pc-dot { display:inline-block; width:13px; height:13px; border-radius:50%; vertical-align:middle; }
.pc-dot.on { background:var(--accent, #2563eb); }
.pc-dot.bad { background:#dc2626; }
.pc-dot.off { border:1.5px solid var(--border); background:transparent; }
.pc-na { font-size:11px; color:var(--muted); }
.pc-count { font-size:11.5px; color:var(--muted); white-space:nowrap; }
.pc-tag { font-size:10.5px; font-weight:650; text-transform:uppercase; letter-spacing:.04em; padding:1px 6px;
  border-radius:6px; margin-left:6px; white-space:nowrap; }
.pc-tag.stable { background:rgba(220,38,38,.12); color:#b91c1c; }
.pc-tag.varies { background:rgba(217,119,6,.16); color:#b45309; }
.pc-legend { font-size:11.5px; color:var(--muted); margin-top:4px; }
"""

NOT_SCORED = None     # a run with no result for a row (it errored or the metric did not run)


def is_pam_case(reps: list[CaseResult]) -> bool:
    """True when the repeated case was scored by a PAM metric."""
    return any(r.name in PAM_METRICS for c in reps for r in c.results)


def pam_consistency(reps: list[CaseResult]) -> dict[str, Any] | None:
    """The data behind the view, or None when the case has no PAM metric."""
    if not is_pam_case(reps):
        return None
    runs = [_run_verdict(c) for c in reps]
    scored = [i for i, r in enumerate(runs) if r["status"] in (PASS, FAIL)]
    problems = _matrix([_problems(c) if i in scored else NOT_SCORED for i, c in enumerate(reps)])
    rules = sorted(_matrix([_rules(c) for c in reps]),    # grouped by outcome, rules that change first
                   key=lambda r: (r["label"].split(" when ")[0], not r["varies"], -r["count"]))
    questions = _matrix([_questions(c) for c in reps])
    pages = _matrix([_pages(c) for c in reps])
    return {"runs": runs, "scored": len(scored), "problems": problems, "rules": rules,
            "questions": questions, "pages": pages, "summary": _summary(runs, problems, rules, questions, pages)}


# --- per run -------------------------------------------------------------------------------------------

def _run_verdict(case: CaseResult) -> dict[str, str]:
    j = pam_justification(case.results)
    if case.error or not j or j["status"] == ERROR:
        why = case.error or (j or {}).get("summary") or "the checks could not run"
        return {"status": ERROR, "verdict": "Not scored", "why": ui.short(why, 140)}
    if j["status"] == PASS:
        return {"status": PASS, "verdict": "Matches the key", "why": "Every situation the answer key decides is right."}
    return {"status": FAIL, "verdict": "Differs from the key", "why": ui.short(j["summary"], 140)}


def _problems(case: CaseResult) -> dict[str, str]:
    """{stable key: plain-English problem} for one run. Path names are left out: they change every run."""
    by_name = {r.name: r.details or {} for r in case.results if r.name in PAM_METRICS}
    groups = by_name.get(PAM_METRICS[1], {}).get("groups") or {}
    found = {}
    for bucket in ("disagree", "pam_conflict", "pam_missing"):
        for g in groups.get(bucket) or []:
            situation = g.get("situation") or {}
            where = ", ".join(_input(slot, values) for slot, values in situation.items()) or "every in-scope complaint"
            key_says = outcome_names(g.get("athena_outcome"))
            pam_says = {"disagree": f"PAM says {outcome_names(g.get('pam_outcome'))}",
                        "pam_conflict": f"PAM gives two outcomes ({outcome_names(g.get('pam_outcome'), joiner=' and ')})",
                        "pam_missing": "PAM has no decision"}[bucket]
            label = f"When {where}: {pam_says}; the answer key says {key_says}."
            missed = g.get("athena_checks_pam_doesnt") or []
            if bucket == "disagree" and missed:
                label += f" (The PAM doesn't check {', '.join(slot_words(s) for s in missed)}.)"
            key = json.dumps([bucket, sorted((k, sorted(map(str, v))) for k, v in situation.items()),
                              g.get("athena_outcome"), g.get("pam_outcome") if bucket != "pam_missing" else None],
                             default=str)
            found[key] = label
    if not found:     # no all-combinations groups: fall back to the failed answer-key scenarios
        for row in by_name.get(PAM_METRICS[0], {}).get("scenarios") or []:
            if row.get("status") == "fail":
                found[f"scenario:{row.get('id')}"] = (
                    f"{_sentence(row.get('description'))} PAM says {outcome_names(row.get('actual_outcome'))}; "
                    f"the answer key says {outcome_names(row.get('expected_outcome'))}.")
    return found


def _rules(case: CaseResult) -> dict[str, str] | None:
    """{normalised rule: "conditions → outcome"} from the run's PAM, or None when it isn't saved."""
    pam = (case.details or {}).get("procedure_application_model")
    paths = pam.get("decision_paths") if isinstance(pam, dict) else None
    if not isinstance(paths, list):
        return None
    found = {}
    for path in paths:
        if not isinstance(path, dict):
            continue
        conditions = [c for c in path.get("conditions") or [] if isinstance(c, dict)]
        key = json.dumps([path.get("outcome"), sorted(
            [str(c.get("slot_id")), str(c.get("operator")), sorted(str(v).lower() for v in c.get("values") or [])]
            for c in conditions)])
        words = " · ".join(sorted(condition_words(c) for c in conditions)) or "always"
        found[key] = f"{outcome_names(path.get('outcome'))} when {words}"
    return found


def _questions(case: CaseResult) -> dict[str, str] | None:
    """{question key: label} for the questions the complaint manager would see in this run."""
    try:
        output = json.loads(case.answer) if case.answer else None
    except ValueError:
        return None
    questions = output.get("questions") if isinstance(output, dict) else None
    if not isinstance(questions, list):
        return None
    return {str(q.get("key")): _first_upper(slot_words(q.get("key"))) for q in questions
            if isinstance(q, dict) and q.get("key") and q.get("type") != "form_submit"}


def _pages(case: CaseResult) -> dict[str, str] | None:
    pages = (case.details or {}).get("athena_pages")
    if not isinstance(pages, list):
        return None
    anchor = (case.details or {}).get("anchor_page")
    return {str(p): f"Athena page {p}" + (" (anchor)" if str(p) == str(anchor) else "") for p in pages}


# --- across runs ---------------------------------------------------------------------------------------

def _matrix(per_run: list[dict[str, str] | None]) -> list[dict[str, Any]]:
    """Rows of {label, cells: [True / False / None per run], count, varies}; rows that change first."""
    labels: dict[str, str] = {}
    for found in per_run:
        for key, label in (found or {}).items():
            labels.setdefault(key, label)
    rows = []
    for key, label in labels.items():
        cells = [NOT_SCORED if found is None else key in found for found in per_run]
        seen = [c for c in cells if c is not None]
        count = sum(seen)
        rows.append({"label": label, "cells": cells, "count": count, "of": len(seen),
                     "varies": 0 < count < len(seen)})
    rows.sort(key=lambda r: (not r["varies"], -r["count"], r["label"]))
    return rows


def _summary(runs: list[dict], problems: list[dict], rules: list[dict], questions: list[dict],
             pages: list[dict]) -> list[str]:
    n = len(runs)
    passed = sum(r["status"] == PASS for r in runs)
    scored = sum(r["status"] in (PASS, FAIL) for r in runs)
    lines = []
    if scored:
        lines.append(f"The PAM matched the answer key in <b>{passed} of {scored}</b> scored runs"
                     + (f" ({n - scored} not scored)." if scored < n else "."))
    else:
        lines.append("No run could be scored against the answer key.")
    stable = [p for p in problems if not p["varies"] and p["count"]]
    varies = [p for p in problems if p["varies"]]
    if stable:
        lines.append(f"<b>{len(stable)}</b> problem{'s' * (len(stable) != 1)} in <b>every</b> scored run: "
                     "a stable fault, not chance.")
    if varies:
        lines.append(f"<b>{len(varies)}</b> problem{'s' * (len(varies) != 1)} come and go between runs: "
                     "the LLM writes different rules each time.")
    if rules:
        same = sum(not r["varies"] for r in rules)
        lines.append(f"Decision rules: <b>{same} of {len(rules)}</b> written the same in every run"
                     + (" — the rules are identical." if same == len(rules) else "."))
    if questions:
        differ = [q for q in questions if q["varies"]]
        lines.append("Questions for the complaint manager: the same in every run." if not differ else
                     f"Questions for the complaint manager: <b>{len(differ)}</b> asked in some runs only.")
    if pages and any(p["varies"] for p in pages):
        lines.append("The Athena pages used changed between runs.")
    return lines


# --- HTML ----------------------------------------------------------------------------------------------

def pam_consistency_html(reps: list[CaseResult]) -> str:
    """The view as HTML (uses the report's grid and chip styles plus PAM_CONSISTENCY_CSS), or "" if not PAM."""
    data = pam_consistency(reps)
    if not data:
        return ""
    n = len(reps)
    kind = {PASS: "good", FAIL: "bad", ERROR: "warn"}
    cards = "".join(f'<div class="pc-run {kind[r["status"]]}"><div class="pc-run-name">Run {c.rep + 1}</div>'
                    f'<div class="pc-run-verdict">{ui.esc(r["verdict"])}</div>'
                    f'<div class="pc-run-why">{ui.esc(r["why"])}</div></div>'
                    for r, c in zip(data["runs"], reps))
    out = ['<ul class="pc-summary">' + "".join(f"<li>{line}</li>" for line in data["summary"]) + "</ul>",
           f'<div class="pc-runs">{cards}</div>']
    heads = [c.rep + 1 for c in reps]
    if data["problems"]:
        out.append(_section("What went wrong, and in which runs",
                            "Each row is one problem against the answer key. Red = the problem is in that run.",
                            data["problems"], heads, dot="bad", tags=True))
    elif data["scored"]:
        out.append(_section("What went wrong, and in which runs",
                            "No problems: every scored run matches the answer key.", [], heads))
    if data["rules"]:
        out.append(_section("The PAM's decision rules in each run",
                            "The LLM rebuilds the rules from Athena on every run. Each row is one rule: "
                            "the outcome and every condition it needs (rule names are ignored).",
                            data["rules"], heads))
    if data["questions"]:
        out.append(_section("Questions the complaint manager would see",
                            "From each run's output, before any answers.", data["questions"], heads))
    if data["pages"]:
        out.append(_section("Athena pages used", "", data["pages"], heads))
    out.append(f'<div class="pc-legend">Tinted rows change between runs. ● in that run · ○ not in that run · '
               f'– run not scored. {n} runs.</div>')
    return "".join(out)


def _section(title: str, note: str, rows: list[dict], heads: list[int], dot: str = "on", tags: bool = False) -> str:
    head = "".join(f'<th class="pc-cell">Run {h}</th>' for h in heads)
    body = []
    for row in rows:
        cells = "".join(
            f'<td class="pc-cell">{_cell(c, dot)}</td>' for c in row["cells"])
        tag = ""
        if tags:
            tag = ('<span class="pc-tag varies">comes and goes</span>' if row["varies"]
                   else '<span class="pc-tag stable">every run</span>')
        body.append(f'<tr class="{"differs" if row["varies"] else ""}"><td>{ui.esc(row["label"])}{tag}'
                    f'<div class="pc-count">in {row["count"]} of {row["of"]} runs</div></td>{cells}</tr>')
    table = (f'<div class="grid-wrap"><table class="grid"><thead><tr><th></th>{head}</tr></thead>'
             f'<tbody>{"".join(body)}</tbody></table></div>') if rows else ""
    note_html = f'<div class="pc-section-note">{ui.esc(note)}</div>' if note else ""
    return f'<div class="pc-section"><div class="card-label">{ui.esc(title)}</div>{note_html}{table}</div>'


def _cell(value: bool | None, dot: str) -> str:
    if value is None:
        return '<span class="pc-na">–</span>'
    return f'<span class="pc-dot {dot if value else "off"}"></span>'


def _input(slot: str, values: list) -> str:
    if len(values) == 1 and isinstance(values[0], bool):
        return f"{slot_words(slot)}: {'yes' if values[0] else 'no'}"
    return f"{slot_words(slot)}: " + " or ".join(str(v) for v in values)


def _sentence(text: Any) -> str:
    text = str(text or "").strip()
    return text if not text or text.endswith((".", "!", "?")) else text + "."


def _first_upper(text: str) -> str:
    return text[:1].upper() + text[1:]
