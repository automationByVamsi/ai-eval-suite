"""The run page's Consistency tab (REPS > 1): per case, whether repeated runs agreed, their pages and answers.

The numbers come from release.consistency().
"""

import streamlit as st

from src.core.results import ERROR, FAIL, PASS, SKIP, CaseResult, Run
from src.reporting import dashboard_parts as ui
from src.reporting import release
from src.reporting.dashboard_style import html
from src.reporting.binding_report import binding_consistency_html
from src.reporting.pam_consistency import PAM_CONSISTENCY_CSS, pam_consistency_html


def show_consistency_tab(run: Run, consistency_rows: list[dict]) -> None:
    """Draw the Consistency tab: the rule in one line, then one expander per case."""
    spec = run.consistency or {}
    reps_by_case: dict[str, list[CaseResult]] = {}
    for c in run.cases:
        reps_by_case.setdefault(c.case_id, []).append(c)

    st.caption(f"Each case was asked {run.reps} times. {_consistency_rule(spec)}")
    for row in consistency_rows:
        reps = sorted(reps_by_case[row["case"]], key=lambda c: c.rep)
        show_case(row, reps, spec)


def _consistency_rule(spec: dict) -> str:
    """Return the consistency rule from agent.yaml `consistency:` as a sentence."""
    parts = []
    if spec.get("same"):
        parts.append(f"the {release.field_label(spec['same'])} are the same in every run")
    names = spec.get("all_pass") or ["every evaluation metric"]
    parts.append(f"{', '.join(ui.label(n).lower() for n in names)} passes in every run")
    return "A case is consistent when " + " and ".join(parts) + ". The wording of the answer may differ."


def _friendly(reason: str) -> str:
    """Reword 'case has no expected_answer' as 'no reference answer'; return other reasons unchanged."""
    return "no reference answer" if "expected_answer" in reason else reason


def show_case(row: dict, reps: list[CaseResult], spec: dict) -> None:
    """Draw one case's expander, open when the case was inconsistent."""
    ok = row["consistent"]
    title = (f":{'green' if ok else 'red'}[**{'CONSISTENT' if ok else 'INCONSISTENT'}**]  ·  "
             f"**{row['case']}**  ·  {_case_headline(row, ok)}")
    with st.expander(title, icon=":material/check_circle:" if ok else ":material/cancel:", expanded=not ok):
        html(f'<div class="question">{ui.esc(reps[0].question or "-")}</div>')
        show_stats_line(row, spec)
        from src.reporting.html_report import _join_sections
        from src.reporting.ra_consistency import ra_consistency_extras
        if pam := _join_sections(pam_consistency_html(reps), binding_consistency_html(reps)):    # Resolution Agent: what changed between runs
            pam += ra_consistency_extras(reps)
            html(f"<style>{PAM_CONSISTENCY_CSS}</style>{pam}")
            show_each_run(reps, "Each run's full output")
            return
        show_pages_grid(reps)
        show_each_run(reps)


def _case_headline(row: dict, ok: bool) -> str:
    """Return the short summary shown after the case name, e.g. 'same pages in every run'."""
    if ok:
        headline = (f"same {release.field_label(row['same'])} in every run" if row["same"]
                    else "same result in every run")
    else:
        headline = row["why"]
    headline += "".join(f" · {ui.label(n).lower()} not judged ({_friendly(why)})"
                        for n, why in row["not_judged"].items())
    return headline


def show_stats_line(row: dict, spec: dict) -> None:
    """Draw the chips showing how much the runs had in common and how often each judge passed."""
    chips = []
    if row["same"]:
        overlap = row["overlap"]
        chips.append(ui.chip(f"{release.field_label(row['same'])}: {overlap:.0%} in common",
                             "good-soft" if overlap >= spec.get("min_overlap", 1.0) else "bad-soft"))
    for name, value in row["passes"].items():          # value looks like "3/5"
        k, n = (int(x) for x in value.split("/"))
        chips.append(ui.chip(f"{ui.label(name).lower()} passed {k} of {n}",
                             "good-soft" if k == n else "bad-soft"))
    for name, why in row["not_judged"].items():
        chips.append(ui.chip(f"{ui.label(name).lower()}: not judged ({_friendly(why)})", "ghost"))
    for field, overlap in row["also"].items():
        chips.append(ui.chip(f"{release.field_label(field)}: {overlap:.0%} in common", "ghost"))
    html(f'<div class="stat-line">{"".join(chips)}</div>')


def show_pages_grid(reps: list[CaseResult]) -> None:
    """Draw a grid of pages (rows) by runs (columns), if the agent reported any pages."""
    grid = ui.pages_by_run(reps)
    if not grid:
        return
    html('<div class="card-label">Pages used in each run</div>')
    html(ui.pages_grid_html(grid, len(reps)))
    st.caption("anchor = the main page the answer is built on · expanded = related page added · "
               "cited = referenced in the answer · used = in the evidence list only. "
               "Highlighted rows changed between runs.")


def show_each_run(reps: list[CaseResult], title: str = "The answer in each run") -> None:
    """Draw one tab per run with that run's answer and scores."""
    html(f'<div class="card-label" style="margin-top:14px">{ui.esc(title)}</div>')
    for tab, case in zip(st.tabs([f"Run {c.rep + 1}" for c in reps]), reps, strict=True):
        with tab:
            show_repetition(case)


def show_repetition(case: CaseResult) -> None:
    """Draw one run of a repeated case: answer, confidence, latency and judge scores."""
    d = case.details or {}
    if d.get("resolution_result"):                  # Resolution Agent: the run in full, like the Test cases tab
        from src.reporting.dashboard_cases import show_answer_column, show_pam_case, show_results_column
        left, right = st.columns([1.15, 1], gap="medium")
        show_answer_column(case, left, reference=False, key="consistency")
        show_results_column(case, right, None)
        show_pam_case(case, f"rep{case.rep}")
        return
    meta = [ui.chip(case.status.upper(), {PASS: "good-soft", FAIL: "bad-soft", ERROR: "warn-soft"}[case.status])]
    if d.get("confidence"):
        conf = str(d["confidence"]).upper()
        meta.append(ui.chip(f"confidence: {conf}",
                            {"HIGH": "good-soft", "MEDIUM": "warn-soft", "LOW": "bad-soft"}.get(conf, "plain")))
    if case.latency_ms:
        meta.append(ui.chip(f"{case.latency_ms / 1000:.1f}s"))
    for r in ui.split(case)[0]:                         # evaluation metrics only
        if r.score is not None:
            kind = "good-soft" if r.status == PASS else "bad-soft"
            meta.append(ui.chip(f"{ui.label(r.name).lower()} {r.score:.2f}", kind, title=r.reason))
        elif r.status == SKIP:
            meta.append(ui.chip(f"{ui.label(r.name).lower()} not judged", "ghost", title=r.reason))
    html(f'<div class="stat-line">{"".join(meta)}</div>')
    if case.error:
        html(f'<div class="problem-reason">{ui.esc(case.error)}</div>')
    if case.answer:
        from src.reporting.dashboard_cases import show_answer

        show_answer(case.answer)
    else:
        st.markdown("_No answer._")
    for note in [*(ui.as_list(d.get("caveats"))), *(ui.as_list(d.get("user_warnings")))]:
        st.caption(f":material/info: {note}")
