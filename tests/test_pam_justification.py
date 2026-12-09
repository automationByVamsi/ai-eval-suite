import json

from src.core.results import CaseResult, Result
from src.reporting.html_report import report_html
from src.reporting.pam_justification import (pam_justification, pam_justification_html, pam_justification_markdown,
                                              run_summary, run_summary_html)
from tests.test_pam_reference import GOOD, REFERENCE, cond, run


def m02(model, reference=REFERENCE):
    status, score, reason, details = run(model, reference)
    return Result(name="pam_reference_agreement", kind="judge", status=status, reason=reason, score=score,
                  details=details)


def tc_004_shape():
    """The upheld path ignores the third-party check, so it overrides Athena's Drop to BAU."""
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][0]["conditions"].append(cond("funds", "equals", "false"))
    model["decision_paths"][3]["conditions"] = [cond("code", "in", "58", "59"), cond("funds", "equals", "true")]
    return model


def test_pass_says_so_and_still_lists_what_athena_does_not_support():
    j = pam_justification([m02(GOOD)])
    assert j["headline"] == ("✅ PASS: the PAM matches the answer key in all 14 situations the answer key decides. "
                             "1 point needs SME confirmation.")
    assert not j["contradictions"]
    # in-scope inputs (third party: no, code 58 or 59) are left out of the situation
    assert j["not_supported"][0].startswith("Made-up decision (not testable): the PAM says Upheld when funds: yes (2")
    assert j["sme_points"] == ["PAM decides Upheld for funds: yes; the answer key doesn't decide."]
    assert any("“No bank error”" in line for line in j["notes"])


def test_fail_names_the_situation_the_outcomes_and_why():
    j = pam_justification([m02(tc_004_shape())])
    assert j["headline"].startswith("❌ FAIL: the PAM differs from the answer key in 4 of 14 situations.")
    first = j["contradictions"][0]
    assert first.startswith("In 2 situations the PAM says Upheld where the answer key says Drop to BAU: ")
    assert "third party: yes" in first and "funds: yes" in first
    assert "Why: `P4` doesn't check third party, which the answer key uses to decide Drop to BAU here." in first
    assert j["summary"].startswith("PAM says Upheld where the answer key says Drop to BAU for ")
    assert any(line.startswith("Made-up condition: `P1` (Drop to BAU) also checks funds") for line in j["differences"])
    assert not any(line.startswith("Made-up condition") for line in j["not_supported"])   # not an SME point


def test_html_and_markdown_have_the_three_sections():
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][2]["outcome"] = "upheld"
    results = [m02(model)]
    page = pam_justification_html(results)
    assert "❌ Differs from the answer key" in page and "needs SME confirmation" in page and '<span class="mono">P3</span>' in page
    assert pam_justification_markdown(results).startswith("**❌ FAIL: the PAM differs from the answer key in 2 of 14 situations.")


def test_run_summary_counts_cases_and_merges_repeated_sme_points():
    cases = [CaseResult(case_id=f"TC_{i}", question=f"NC{i}", results=[m02(model)])
             for i, model in enumerate([GOOD, GOOD, tc_004_shape()], 1)]
    cases.append(CaseResult(case_id="TC_9", error="parser: boom"))
    s = run_summary(cases)
    assert s["verdict"] == "❌ The PAM differs from the answer key in 1 of 3 scored cases."
    assert [c.case_id for c, _ in s["failed"]] == ["TC_3"] and [c.case_id for c, _ in s["not_run"]] == ["TC_9"]
    assert s["sme_points"][0] == ("PAM decides Upheld for funds: yes; the answer key doesn't decide.", ["TC_1", "TC_2", "TC_3"])
    page = run_summary_html(cases)
    assert "Fails: differs from the answer key" in page and "Raise with SME" in page
    assert "TC_1, TC_2, TC_3" in page and "×" not in page and "count before" not in page


def test_report_puts_the_summary_first_and_the_verdict_at_the_top_of_the_case():
    from src.core.results import Run
    case = CaseResult(case_id="TC_3", question="NC3", results=[m02(tc_004_shape())])
    page = report_html(Run(agent="resolution_agent", suite="pam_full", run_id="r", cases=[case]))
    assert page.index('class="exec') < page.index('class="kpis"')
    assert page.index("pj-head") < page.index("Evaluation metrics<span")
    assert "All-combinations check (every possible set of answers)" in page
    # metric glossary: plain name, the name in the code, how it's scored and what it measures
    assert "About these metrics" in page and '<div class="mono muted">pam_reference_agreement</div>' in page
    assert "Deterministic (code, no LLM)" in page and "Pass = the same outcome wherever the answer key decides." in page


def test_cases_without_pam_metrics_get_nothing():
    other = Result(name="faithfulness", kind="judge", status="pass")
    assert pam_justification([other]) is None and pam_justification_html([other]) == ""
    assert run_summary([CaseResult(case_id="x", results=[other])]) is None


def test_case_shows_pam_athena_rules_and_every_combination():
    from src.reporting.metric_details import metric_details_html, pam_setup_html
    result = m02(tc_004_shape())
    table = result.details["combination_table"]
    assert len(table["rows"]) == result.details["combinations"] == 16
    setup = pam_setup_html([result])
    assert "Step 1 · The decision rules the agent built (PAM)" in setup and "Step 2 · Our answer key" in setup
    assert '<span class="dt-chip dt-val">58·59</span>' in setup and 'dt-skip' in setup and "Answer key doesn&#x27;t decide" in setup
    sweep = metric_details_html(result)
    assert "6 combinations to look at" in sweep and "All 16 combinations" in sweep and "✗ Different outcome" in sweep


def test_report_publishes_the_answer_key_as_json():
    import base64
    import re as regex
    from src.core.results import Run
    from src.runners.suite_runner import _for_display
    key = {"scope": "athena-45907", "key_version": 1, "model": "vertex_ai/gemini-3.7-flash",
           "rules": [{"id": "r", "quote": "x" * 5000}] * 60, "scenarios": []}
    field = {"path": "k.json", "scope": "athena-45907", "version": 1, "content": key}
    details = _for_display({"pam_answer_key": field})
    assert details["pam_answer_key"]["content"] == key                # saved whole, not cut like other fields
    cases = [CaseResult(case_id=f"TC_{i}", question="NC", results=[m02(GOOD)], details=details) for i in (1, 2)]
    page = report_html(Run(agent="resolution_agent", suite="pam_full", run_id="r", cases=cases))
    assert "The answer key (JSON)" in page and "not SME-approved" in page and "drafted by vertex_ai/gemini-3.7-flash" in page
    links = regex.findall(r'download="([^"]+)" href="data:application/json;base64,([^"]+)"', run_summary_html(cases))
    assert len(links) == 1 and links[0][0] == "answer-key-athena-45907-v1.json"     # one link for one shared key
    assert json.loads(base64.b64decode(links[0][1])) == key

