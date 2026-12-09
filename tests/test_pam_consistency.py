"""The Resolution Agent's Consistency view: what changed between repeated runs of one case."""

import json

from src.core.results import CaseResult, Result
from src.reporting.pam_consistency import pam_consistency, pam_consistency_html

M01, M02 = "pam_decision_logic_correctness", "pam_reference_agreement"
THIRD_PARTY = {"slot_id": "third_party_complaint", "operator": "equals", "values": ["true"]}
FUNDS = {"slot_id": "sufficient_funds_at_time_of_decline", "operator": "equals", "values": ["false"]}
SERVICE_GAP = {"situation": {"service_complaint": [True]}, "count": 2, "athena_outcome": "drop_to_bau",
               "pam_outcome": "not_upheld", "pam_paths": ["p2"], "athena_checks_pam_doesnt": ["service_complaint"]}


def _rep(rep, *, problem=False, paths=None, questions=("third_party_complaint",), error=""):
    groups = {"disagree": [dict(SERVICE_GAP, pam_paths=[f"name_{rep}"])]} if problem else {}
    status = "fail" if problem else "pass"
    results = [] if error else [Result(M01, "judge", status, details={"scenarios": []}),
                                Result(M02, "judge", status, details={"groups": groups})]
    paths = paths if paths is not None else [{"path_id": f"bau_{rep}", "outcome": "drop_to_bau", "conditions": [THIRD_PARTY]},
                                             {"path_id": f"nu_{rep}", "outcome": "not_upheld", "conditions": [FUNDS]}]
    answer = json.dumps({"questions": [{"key": k, "type": "selector"} for k in questions]
                        + [{"key": "fulfilment_input", "type": "form_submit"}]})
    return CaseResult("TC_001", rep=rep, answer=answer, error=error, results=results,
                      details={"procedure_application_model": {"decision_paths": paths}, "athena_pages": ["45907"],
                               "anchor_page": "45907"})


def test_a_problem_in_some_runs_is_shown_per_run_and_marked_as_varying():
    reps = [_rep(0), _rep(1, problem=True), _rep(2, problem=True)]
    data = pam_consistency(reps)
    assert [r["status"] for r in data["runs"]] == ["pass", "fail", "fail"]
    [problem] = data["problems"]            # path names differ per run, but it is the same problem
    assert problem["cells"] == [False, True, True] and problem["varies"]
    assert "service complaint: yes" in problem["label"] and "PAM says Not upheld" in problem["label"]
    assert "Drop to BAU" in problem["label"] and "doesn't check service complaint" in problem["label"]
    assert any("matched the answer key in <b>1 of 3</b>" in line for line in data["summary"])


def test_rules_match_across_runs_whatever_their_names():
    reps = [_rep(0), _rep(1), _rep(2, paths=[{"path_id": "x", "outcome": "drop_to_bau", "conditions": [THIRD_PARTY]}])]
    rules = pam_consistency(reps)["rules"]
    by_label = {r["label"]: r["cells"] for r in rules}
    assert by_label["Drop to BAU when third party complaint: yes"] == [True, True, True]
    assert by_label["Not upheld when sufficient funds at time of decline: no"] == [True, True, False]


def test_questions_and_unscored_runs():
    reps = [_rep(0), _rep(1, questions=("third_party_complaint", "pwal_amount"), error="agent: timed out")]
    data = pam_consistency(reps)
    assert data["runs"][1]["status"] == "error" and "timed out" in data["runs"][1]["why"]
    assert {r["label"]: r["cells"] for r in data["questions"]}["PWAL amount"] == [False, True]
    assert "fulfilment_input" not in json.dumps(data["questions"])     # the submit button is not a question
    html = pam_consistency_html(reps)
    assert "What went wrong" in html and "Questions the complaint manager would see" in html


def test_other_agents_keep_the_generic_view():
    case = CaseResult("KA_1", results=[Result("correctness", "judge", "pass")])
    assert pam_consistency([case, case]) is None and pam_consistency_html([case, case]) == ""
