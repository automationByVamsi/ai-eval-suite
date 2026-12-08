import json

from src.core.results import Result
from src.reporting.html_report import _case  # noqa: F401 — import check: the report wires the justification in
from src.reporting.pam_justification import pam_justification, pam_justification_html, pam_justification_markdown
from tests.test_pam_reference import GOOD, REFERENCE, cond, run


def m02(model, reference=REFERENCE):
    status, score, reason, details = run(model, reference)
    return Result(name="pam_reference_agreement", kind="judge", status=status, reason=reason, score=score,
                  details=details)


def test_pass_says_so_and_still_lists_what_athena_does_not_support():
    j = pam_justification([m02(GOOD)])
    assert j["headline"] == "✅ PASS: the PAM matches Athena in every situation Athena decides."
    assert not j["contradictions"]
    assert any(line.startswith("Made-up decision (not testable): the PAM says Upheld when") and "`P4`" in line
               for line in j["not_supported"])
    assert any("“No bank error”" in line for line in j["notes"])


def test_fail_names_the_situation_the_outcomes_and_why():
    # TC_004 shape: the upheld path ignores the third-party check, so it overrides Athena's Drop to BAU.
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][0]["conditions"].append(cond("funds", "equals", "false"))
    model["decision_paths"][3]["conditions"] = [cond("code", "in", "58", "59"), cond("funds", "equals", "true")]
    j = pam_justification([m02(model)])
    assert j["headline"].startswith("❌ FAIL: in 2 situations the PAM says Upheld where Athena says Drop to BAU: ")
    assert "third party: yes" in j["headline"] and "funds: yes" in j["headline"]
    assert "Why: `P4` doesn't check third party, which Athena uses to decide Drop to BAU here." in j["headline"]
    assert any(line.startswith("Made-up condition: `P1` (Drop to BAU) also checks funds") for line in j["not_supported"])


def test_html_and_markdown_have_the_three_sections():
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][2]["outcome"] = "upheld"
    results = [m02(model)]
    page = pam_justification_html(results)
    assert "❌ Contradicts Athena" in page and "needs SME confirmation" in page and '<span class="mono">P3</span>' in page
    text = pam_justification_markdown(results)
    assert text.startswith("**❌ FAIL: in 2 situations the PAM says Upheld where Athena says Not upheld")


def test_cases_without_pam_metrics_get_nothing():
    other = Result(name="faithfulness", kind="judge", status="pass")
    assert pam_justification([other]) is None and pam_justification_html([other]) == ""
