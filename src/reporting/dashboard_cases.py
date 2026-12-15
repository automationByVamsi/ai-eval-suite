"""Dashboard test-case list: one expander per case, question and answer on the left, judges and checks on the right.

Used by the run page and both build tabs of the verdict page.
"""

import altair as alt
import pandas as pd
import streamlit as st

from src.core.results import ERROR, FAIL, PASS, SKIP, CaseResult, Run
from src.reporting import dashboard_parts as ui
from src.reporting.dashboard_style import html
from src.reporting.json_view import json_viewer, parse_json
from src.reporting.binding_report import BINDING_METRICS, binding_case_html
from src.reporting.pam_report import PAM_CSS, PAM_METRICS, pam_case_html

CASE_VIEW_METRICS = PAM_METRICS + BINDING_METRICS     # Resolution Agent cases shown as a verdict + table

PAGE_SIZE = 25          # cases shown per page


def _matches(case: CaseResult, status_filter: list | None, search: str) -> bool:
    """Return True when the case's status is ticked in the sidebar and it contains the search text."""
    wanted = {s.lower() for s in (status_filter or [])}
    if case.status not in wanted:
        return False
    text = search.strip().casefold()
    return not text or any(text in (v or "").casefold() for v in (case.case_id, case.question, case.answer))


def _case_header(case: CaseResult, reps: int) -> tuple[str, str]:
    """Return a case's expander title (status, id, question, tallies) and its icon."""
    judges, groups = ui.split(case)
    checks = [r for g in groups.values() for r in g]
    color = {PASS: "green", FAIL: "red", ERROR: "orange"}[case.status]
    icon = {PASS: ":material/check_circle:", FAIL: ":material/cancel:", ERROR: ":material/error:"}[case.status]
    question = ui.short(case.description or case.question or "", 80) if any(
        result.name in CASE_VIEW_METRICS for result in case.results
    ) else ui.short(case.question or case.description or "", 80)
    bits = [f":{color}[**{case.status.upper()}**]", f"**{case.case_id}**"]
    if reps > 1:
        bits.append(f"rep {case.rep + 1}")
    bits.append(question)
    tail = []
    if judges:
        tail.append(f"judges {ui.ran(ui.tally(judges))}")
    if checks:
        tail.append(f"checks {ui.ran(ui.tally(checks))}")
    if case.latency_ms:
        tail.append(f"{case.latency_ms / 1000:.1f}s")
    return "  ·  ".join(bits) + ("  —  " + " · ".join(tail) if tail else ""), icon


def show_answer_column(case: CaseResult, col, reference: bool = True, key: str = "") -> None:
    """Draw a case's left column: question, agent answer, expected answer and evidence pages."""
    d = case.details or {}
    with col.container(border=True):
        html('<div class="card-label">Question</div>')
        html(f'<div class="question">{ui.esc(case.question or "-")}</div>')
        extra = {k: v for k, v in case.input.items() if k != "question" and v not in (None, "")}
        if extra or case.description:
            html('<div class="chips">' + "".join(ui.chip(f"{k}: {ui.short(v, 40)}") for k, v in extra.items())
                 + "</div>" + (f'<div class="row-reason">{ui.esc(case.description)}</div>' if case.description else ""))
    with col.container(border=True):
        meta = []
        if d.get("question_type"):
            meta.append(ui.chip(f"type: {d['question_type']}", "accent"))
        if d.get("confidence"):
            conf = str(d["confidence"]).upper()
            meta.append(ui.chip(f"confidence: {conf}",
                                {"HIGH": "good-soft", "MEDIUM": "warn-soft", "LOW": "bad-soft"}.get(conf, "plain")))
        html(f'<div class="card-label">Agent answer<span class="count">{"".join(meta)}</span></div>')
        if d.get("resolution_result"):               # Resolution Agent: the real response, and a plain-words view
            from src.reporting.json_view import json_viewer, parse_json
            raw, cam, case_file, full, simple = st.tabs([
                "Agent response (JSON)", "Evidence binding (case adjudication model)", "Case file the agent had",
                "Full agent trace", "Simplified view"])
            with full:
                from src.reporting.html_report import load_trace
                st.caption("The whole saved trace: every event and state change, for debugging.")
                if st.toggle("Load the full trace", key=f"trace_{key}_{case.case_id}_{case.rep}_{id(case)}"):
                    trace = load_trace(case)
                    if trace is None:
                        st.info("The saved trace is not on this machine.")
                    else:
                        json_viewer(trace, height=560, open_levels=1)
            with raw:
                json_viewer(parse_json(d["resolution_result"]), height=460, open_levels=1)
            with cam:
                st.caption("Each fact the decision needs: value, status (confirmed / inferred / gap), the items it "
                           "cites and the agent's rationale. Checked by the binding metrics on the right.")
                json_viewer(parse_json(d.get("case_adjudication_model")), height=460, open_levels=2)
            with case_file:
                st.caption("accepted_case: the Fact Find and Analysis facts, claims and gaps the bindings can cite.")
                json_viewer(parse_json(d.get("case_file")), height=460, open_levels=2)
            with simple:
                if case.answer:
                    show_answer(case.answer)
                paths = d.get("pam_decision_paths") or []
                if paths:
                    html('<div class="card-label" style="margin-top:10px">Decision paths the PAM built in this run</div>')
                    st.markdown("\n".join(f"{i}. {p}" for i, p in enumerate(paths, 1)))
        elif case.answer:
            show_answer(case.answer)
        elif d.get("agent_error"):
            expected = (case.expected or {}).get("expected_error")
            html(f'<div class="note">The agent refused with an error'
                 f'{" (this case expects one: " + ui.esc(", ".join(expected)) + ")" if expected else ""}:</div>')
            st.code(str(d["agent_error"])[:1500], language=None)
        else:
            html('<div class="note">No answer.</div>')
        notes = [*(d.get("caveats") or []), *(d.get("user_warnings") or [])]
        for note in notes if isinstance(notes, list) else []:
            st.caption(f":material/info: {note}")
    with col.container(border=True) if reference else _no_container():
        if not reference:
            return
        html('<div class="card-label">Expected answer (reference)</div>')
        if case.expected_answer:
            st.markdown(case.expected_answer)
        else:
            html('<div class="note">This case has no reference answer, so correctness is skipped.</div>')
    pages = ui.evidence_pages(case)
    missed = ui.expected_pages_missed(case)
    if pages or missed:
        with col.container(border=True):
            roles = ("anchor = chosen first · expanded = related pages added · cited = in the answer · "
                     "expected = a page the test case expects")
            html(f'<div class="card-label">Supporting evidence<span class="count">{len(pages)} page'
                 f'{"s" * (len(pages) != 1)}</span></div>')
            html("".join(ui.page_html(p) for p in pages))
            if missed:
                html(f'<div class="missed">✗ Expected but not in the evidence: {ui.esc(", ".join(missed))}</div>')
            if pages and not any(p["text"] for p in pages):
                html('<div class="note">Page text was not fetched in this suite (no judge needed it).</div>')
            st.caption(roles)


def show_results_column(case: CaseResult, col, suite_checks: list | None) -> None:
    """Draw a case's right column: Evaluation metrics, then deterministic checks."""
    judges, groups = ui.split(case)
    with col.container(border=True):
        counts = ui.tally(judges)
        html(f'<div class="card-label">Evaluation metrics<span class="count">'
             f'{ui.ran(counts) + " passed" if judges else ""}</span></div>')
        if judges:
            html("".join(ui.judge_html(r) for r in judges))
            for result in judges:
                if scenarios := result.details.get("scenarios"):
                    with st.expander(f"{ui.label(result.name)} scenarios"):
                        st.dataframe([
                            {
                                "Scenario": row["id"],
                                "Status": row["status"].replace("_", " "),
                                "Critical": row["critical"],
                                "Expected": row["expected_outcome"],
                                "Actual": ", ".join(row["actual_outcome"]) if isinstance(
                                    row["actual_outcome"], list
                                ) else row["actual_outcome"],
                                "Matched paths": ", ".join(str(path["path_id"]) for path in row["matched_paths"]),
                                "Reason": row["reason"],
                            }
                            for row in scenarios
                        ], hide_index=True)
                        json_viewer(scenarios, height=420)
        else:
            html('<div class="note">Not run: the case stopped before the judges (see the error above).</div>'
                 if case.error else '<div class="note">This suite runs no Evaluation metrics.</div>')
    with col.container(border=True):
        checks = [r for g in groups.values() for r in g]
        counts = ui.tally(checks)
        skipped = f" · {counts[SKIP]} skipped" if counts[SKIP] else ""
        html(f'<div class="card-label">Deterministic checks<span class="count">'
             f'{ui.ran(counts) + " passed" + skipped if checks else ""}</span></div>')
        if checks:
            html(ui.checks_html(groups))
        elif suite_checks == []:
            html('<div class="note">This suite runs no deterministic checks (checks: none in agent.yaml).</div>')
        else:
            html('<div class="note">Not run: the case stopped before the checks (see the error above).</div>'
                 if case.error else '<div class="note">No checks ran for this case.</div>')


def show_debug_tabs(case: CaseResult) -> None:
    """Draw the debug tabs under a case: fields, stage timings, test case and raw result."""
    fields_tab, timing_tab, case_tab, raw_tab = st.tabs([
        ":material/data_object: Pipeline fields", ":material/timer: Stage timings",
        ":material/description: Test case", ":material/code: Raw result"])
    with fields_tab:
        if case.details:
            st.dataframe(pd.DataFrame([{"field": k, "value": ui.short(v, 300)} for k, v in case.details.items()
                                       if k != "contexts"]),
                         hide_index=True, width="stretch", height=300)
            st.caption("Every field from fields.yaml for this case (make fields shows the same for a saved trace).")
            names = [k for k in case.details if k != "contexts"]
            chosen = st.selectbox("Open a field in full", ["—", *names],
                                  key=f"field_{case.case_id}_{case.rep}_{id(case)}")
            if chosen != "—":
                show_value(case.details[chosen])
        else:
            st.caption("No fields saved for this case (older run, or the case errored before reading the trace).")
        if case.trace:
            st.caption(f"Trace: `{case.trace}`")
    with timing_tab:
        stages = (case.details or {}).get("stage_seconds")
        if isinstance(stages, dict):            # steps missing from this trace are null: leave them out
            stages = {k: v for k, v in stages.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        split = {k.removesuffix("_seconds"): v for k, v in (case.details or {}).items()
                 if k.endswith("_seconds") and isinstance(v, (int, float)) and not isinstance(v, bool)}
        if split:
            st.markdown(" · ".join(f"**{name}** {seconds:.1f}s" for name, seconds in split.items()))
        if isinstance(stages, dict) and stages:
            frame = pd.DataFrame({"stage": list(stages), "seconds": list(stages.values())})
            st.altair_chart(alt.Chart(frame).mark_bar(cornerRadiusEnd=4, color="#6366f1").encode(
                x=alt.X("seconds:Q", title="seconds"), y=alt.Y("stage:N", sort=None, title=None),
                tooltip=["stage", alt.Tooltip("seconds:Q", format=".2f")]), width="stretch")
        else:
            st.caption("No stage timings in this trace.")
    with case_tab:
        json_viewer({"input": case.input, "expected": case.expected}, height=320)
    with raw_tab:
        json_viewer({"case_id": case.case_id, "rep": case.rep, "status": case.status, "error": case.error,
                     "results": [r.__dict__ for r in case.results]}, height=560)


def show_answer(answer: str) -> None:
    """A JSON answer as a navigable tree, any other answer as Markdown."""
    data = parse_json(answer)
    if data is None:
        st.markdown(answer)
        return
    st.caption("Structured output · open nodes, or use Find to jump to a key or value")
    json_viewer(data, height=560)


def show_value(value) -> None:
    """One field in full: JSON as a tree, text as text."""
    data = parse_json(value)
    if data is not None:
        json_viewer(data, height=440)
    else:
        st.code(str(value), language=None, wrap_lines=True)


def show_pam_case(case: CaseResult, key: str) -> None:
    """A PAM case: the verdict and the answer key's rules, then the saved trace on demand."""
    from src.reporting.html_report import ra_case_html
    html(f"<style>{PAM_CSS}</style>" + ra_case_html(case.results, case.details or {}))
    if warning := case.details.get("pam_trace_warning"):
        st.warning(f"The checks used the saved PAM. The agent's final response reported an error: {warning}")
    if st.checkbox("Show saved trace and pipeline details", key=f"pam_{key}_{case.case_id}_{case.rep}_pipeline"):
        if case.answer:
            show_answer(case.answer)
        show_debug_tabs(case)


def show_case_list(r: Run, key: str, status_filter: list | None, search: str) -> None:
    """Draw a run's filtered cases, problems first, one expander each.
    key keeps the page-number box unique when two lists share a page."""
    shown = [c for c in r.cases if _matches(c, status_filter, search)]
    shown.sort(key=lambda c: {ERROR: 0, FAIL: 1, PASS: 2}[c.status])
    top = st.columns([3, 1])
    top[0].caption(f"{len(shown)} of {len(r.cases)} cases · problems first · use the sidebar to filter. "
                   "Left: what was asked and answered. Right: Evaluation metrics, then deterministic checks.")
    pages = max(1, -(-len(shown) // PAGE_SIZE))
    page = (top[1].number_input("Page", 1, pages, 1, label_visibility="collapsed", key=f"page_{key}")
            if pages > 1 else 1)
    if not shown:
        st.info("No case matches the filters.")
    for case in shown[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]:
        title, icon = _case_header(case, r.reps)
        with st.expander(title, icon=icon, expanded=len(shown) == 1):
            for problem in ui.problems(case):
                html(ui.problem_html(problem))
            if banners := ui.banners_html(case):
                html(banners)
            ra_case = any(result.name in CASE_VIEW_METRICS for result in case.results)
            left, right = st.columns([1.15, 1], gap="medium")
            show_answer_column(case, left, reference=not ra_case)
            show_results_column(case, right, r.checks)
            if ra_case:                                  # Resolution Agent: the PAM and binding tables, full width
                show_pam_case(case, key)
            show_debug_tabs(case)


class _no_container:
    """A stand-in for st.container() when a card is left out."""
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
