"""Plan check (M03): the plan answer key, the deterministic comparison, the suite run and the report."""

import copy
import json

import pytest

from agents.resolution_agent import pam_plan_key
from agents.resolution_agent.pam_answer_key import InvalidCitation
from agents.resolution_agent.pam_plan_metric import evaluate
from src.core.exceptions import ConfigError

COMMS = "Apologise to the customer for any inconvenience caused."
EXPLAIN = "Explain clearly the reason for the complaint outcome and what this means for the customer's complaint."
VULNERABLE = ("If you have identified a potential vulnerability or financial difficulty the customer is "
              "experiencing, review the Customer Vulnerability Hub to support in your conversation and signposting.")
PWAL = "Is Payment Without Admission of Liability (PWAL) appropriate for the customer's complaint?"
DNI = "Review whether a Distress & Inconvenience (D&I) payment is appropriate using the D&I guidance."
PAGE = (f"## Complaint outcome - mandatory communications\n{COMMS}\n{EXPLAIN}\n"
        f"## Supporting vulnerable customers\n{VULNERABLE}\n"
        f"## Complaint is not upheld\n{PWAL}\n## Complaint is upheld\n{DNI}\n")
BOTH = ["not_upheld", "upheld"]


def cite(section, passage):
    return [{"doc_id": "45907", "section": section, "passage": passage}]


def ob(id_, outcomes, action, strength, when, section, passage):
    return {"id": id_, "outcomes": outcomes, "action_type": action, "strength": strength, "when": when,
            "description": id_.replace("_", " "), "note": "", "sources": cite(section, passage)}


OBLIGATIONS = [
    ob("apologise", BOTH, "apologise", "required", [], "Complaint outcome - mandatory communications", COMMS),
    ob("explain", BOTH, "explain_outcome", "required", [], "Complaint outcome - mandatory communications", EXPLAIN),
    ob("signpost", BOTH, "signpost_vulnerable", "required",
       [{"slot_id": "customer_vulnerable", "values": ["true"]},
        {"slot_id": "customer_financial_difficulty", "values": ["true"]}],
       "Supporting vulnerable customers", VULNERABLE),
    ob("consider_pwal", ["not_upheld"], "pay_pwal", "consider", [], "Complaint is not upheld", PWAL),
    ob("consider_dni", ["upheld"], "pay_distress", "consider", [], "Complaint is upheld", DNI),
]


def branch(branch_id, outcomes, actions, conditions=()):
    return {"branch_id": branch_id, "title": branch_id, "applies_to_outcomes": outcomes, "required_steps": [],
            "conditions": [{"slot_id": s, "operator": "equals", "values": [v]} for s, v in conditions],
            "actions": [{"action_id": a, "type": a} for a in actions]}


def tc_001_pam():
    """The TC_001 shape: signposting only for vulnerability, not financial difficulty."""
    return {"decision_paths": [{"path_id": "P1", "outcome": "not_upheld", "conditions": []}],
            "plan_branches": [branch("comms", BOTH, ["apologise", "explain_outcome"]),
                              branch("vulnerable", [], ["signpost_vulnerable"], [("customer_vulnerable", "true")]),
                              branch("upheld", ["upheld"], ["pay_distress", "pay_redress", "record_feedback"]),
                              branch("pwal", ["not_upheld"], ["pay_pwal"])]}


def key_field(obligations=OBLIGATIONS):
    return {"scope": "athena-45907", "version": 1, "content": {"obligations": obligations}}


def run(pam, field=None):
    return evaluate({"answer": pam, "expected_answer": field or key_field(), "contexts": {}}, 1.0)


def test_missing_financial_difficulty_trigger_fails_and_says_so():
    status, score, reason, d = run(tc_001_pam())
    assert status == "fail" and score == pytest.approx(3 / 4)
    signpost = next(r for r in d["obligations"] if r["id"] == "signpost")
    assert signpost["status"] == "condition_missing"
    assert "customer financial difficulty: true" in signpost["detail"] and "signpost vulnerable" in reason
    assert {r["id"]: r["status"] for r in d["obligations"]}["consider_pwal"] == "match"
    assert not d["wrong_outcome"] and "required_steps" in d["notes"][0]


def test_all_actions_under_the_right_triggers_pass():
    pam = tc_001_pam()
    pam["plan_branches"].append(branch("hardship", [], ["signpost_vulnerable"],
                                       [("customer_financial_difficulty", "true")]))
    status, score, _, d = run(pam)
    assert (status, score) == ("pass", 1.0) and d["counts"]["failed"] == 0


def test_upheld_only_action_planned_for_not_upheld_fails():
    pam = tc_001_pam()
    pam["plan_branches"][0]["actions"].append({"action_id": "dni", "type": "pay_distress"})
    status, _, reason, d = run(pam)
    assert status == "fail" and d["wrong_outcome"][0]["type"] == "pay_distress"
    assert "only for another outcome: pay_distress" in reason


def test_required_action_only_under_a_condition_fails_and_extras_are_for_the_sme():
    pam = tc_001_pam()
    pam["plan_branches"][0] = branch("comms", BOTH, ["apologise", "explain_outcome"], [("complaint_channel", "email")])
    pam["plan_branches"].append(branch("refund", ["not_upheld"], ["refund_amount"]))
    status, _, _, d = run(pam)
    rows = {r["id"]: r["status"] for r in d["obligations"]}
    assert status == "fail" and rows["apologise"] == rows["explain"] == "only_sometimes"
    assert [a["type"] for a in d["extra"]] == ["refund_amount"]


def test_no_not_upheld_path_is_skipped_and_key_problems_are_errors():
    pam = tc_001_pam()
    pam["decision_paths"][0]["outcome"] = "upheld"
    assert run(pam)[0] == "skip"
    assert run(tc_001_pam(), {"error": "No plan answer key yet."})[:3] == ("error", None, "No plan answer key yet.")


# --- The plan answer key: drafted by CorteX, every quote checked, cached ---------------------------------

@pytest.fixture
def trace():
    pack = {"pack_ref": "complaints", "version": "0.1.3",
            "outcome_classes": {"drop_to_bau": "x", "not_upheld": "x", "upheld": "x"},
            "action_types": {a: "x" for a in ("apologise", "explain_outcome", "signpost_vulnerable", "pay_pwal",
                                              "pay_distress", "pay_redress", "record_feedback", "refund_amount")},
            "predicates": {"customer_vulnerable": {"value_type": "boolean"},
                           "customer_financial_difficulty": {"value_type": "boolean"},
                           "complaint_channel": {"value_type": "enum"}}}
    return {"raw_events": [{"actions": {"stateDelta": {
        "procedure_documents": [{"doc_id": "45907", "title": "PCA", "content": PAGE, "is_anchor": True}],
        "accepted_case": {"envelope": {"issues": [{"statement": "Declined payment"}]}},
        "domain_pack": pack, "procedure_application_model": tc_001_pam()}}}]}


def test_key_rejects_a_quote_not_on_the_page_and_an_unknown_action_type(trace):
    pages = [{"id": "45907", "content": PAGE}]
    pack = trace["raw_events"][0]["actions"]["stateDelta"]["domain_pack"]
    bad_quote = copy.deepcopy(OBLIGATIONS)
    bad_quote[0]["sources"][0]["passage"] = "Apologise profusely."
    with pytest.raises(InvalidCitation):
        pam_plan_key.validate_plan(bad_quote, pages, pack)
    bad_type = copy.deepcopy(OBLIGATIONS)
    bad_type[0]["action_type"] = "send_flowers"
    with pytest.raises(ConfigError, match="not a Domain Pack action type"):
        pam_plan_key.validate_plan(bad_type, pages, pack)


def test_draft_retries_with_the_error_then_caches_and_reuses(trace, tmp_path):
    prompts = []
    bad = copy.deepcopy(OBLIGATIONS)
    bad[0]["sources"][0]["passage"] = "Apologise profusely."

    def generate(prompt):
        prompts.append(prompt)
        return json.dumps({"obligations": bad if len(prompts) == 1 else OBLIGATIONS})

    path = pam_plan_key.plan_key_file(trace, "athena-45907", tmp_path)
    pam_plan_key.write_plan(trace, "athena-45907", path, generate)
    assert len(prompts) == 2 and "could not be found" in prompts[1]
    field = pam_plan_key.plan_key_for_run(trace, "athena-45907", tmp_path, draft_missing=False)
    assert field["content"]["obligations"] == OBLIGATIONS and field["scope"] == "athena-45907"

    changed = copy.deepcopy(trace)
    changed["raw_events"][0]["actions"]["stateDelta"]["domain_pack"]["action_types"]["new_action"] = "x"
    stale = pam_plan_key.plan_key_for_run(changed, "athena-45907", tmp_path, draft_missing=False)
    assert "stale" in stale["error"]
    missing = pam_plan_key.plan_key_for_run(trace, "other-scope", tmp_path, draft_missing=False)
    assert "PAM_DRAFT=1" in missing["error"]


def test_plan_suite_drafts_scores_and_reports(trace, tmp_path, monkeypatch):
    from src.core import paths
    from src.core.results import Run
    from src.reporting.html_report import report_html
    from src.runners.suite_runner import run_suite

    class CorteX:
        def generate(self, prompt):
            return json.dumps({"obligations": OBLIGATIONS})

        def get_model_name(self):
            return "mock"

    monkeypatch.setattr("src.clients.cortex_client.deepeval_llm", CorteX)
    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    saved = tmp_path / "traces" / "resolution_agent" / "pam" / "TC_001.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(trace))
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "fixture"}, "expected": {}}
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    run_ = run_suite("resolution_agent", "pam_plan", offline=True, draft_missing=True)
    result = run_.cases[0].results[-1]
    assert (result.name, result.status, result.engine) == ("pam_plan_actions", "fail", "deterministic")
    assert run_.cases[0].details["pam_plan_key"]["content"]["model"] == "mock"
    page = report_html(Run(agent="resolution_agent", suite="pam_plan", run_id="r", cases=run_.cases,
                           metrics=["pam_plan_actions"]))
    assert "Plan check · actions for Not upheld" in page and "✗ Missing a trigger" in page
    assert "The plan answer key (JSON)" in page and "Plan check (actions for Not upheld)" in page
