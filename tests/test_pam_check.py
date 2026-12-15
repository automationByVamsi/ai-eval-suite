"""The PAM checks against the fixed answer key (pam_key.yaml), their report and the consistency view."""

from src.core.results import CaseResult, Result
from agents.resolution_agent import pam_check
from src.reporting.html_report import report_html
from src.core.results import Run
from src.reporting.pam_consistency import pam_consistency, pam_consistency_html
from src.reporting.pam_report import pam_case_html, pam_verdict, run_summary


def cond(slot, value, operator="equals"):
    values = value if isinstance(value, list) else [value]
    return {"slot_id": slot, "operator": operator, "values": values}


def path(pid, outcome, *conditions):
    return {"path_id": pid, "outcome": outcome, "conditions": list(conditions)}


GATE = [cond("third_party_complaint", "false"), cond("repeat_complainer", "false"), cond("debit_card_used", "true"),
        cond("debit_card_decline_code", ["58", "59"], "in")]
GOOD_PATHS = [
    path("third", "drop_to_bau", cond("third_party_complaint", "true")),
    path("repeat", "drop_to_bau", cond("third_party_complaint", "false"), cond("repeat_complainer", "true")),
    path("credit", "drop_to_bau", *GATE[:2], cond("debit_card_used", "false")),
    path("code", "drop_to_bau", *GATE[:3], cond("debit_card_decline_code", ["58", "59"], "not_in")),
    path("service", "drop_to_bau", *GATE, cond("service_complaint", "true")),
    path("nu", "not_upheld", *GATE, cond("service_complaint", "false"),
         cond("sufficient_funds_at_time_of_decline", "false")),
    path("cpa", "drop_to_bau", *GATE, cond("service_complaint", "false"),
         cond("sufficient_funds_at_time_of_decline", "true"), cond("decline_reason_cpa_block", "true")),
    path("up", "upheld", *GATE, cond("service_complaint", "false"), cond("sufficient_funds_at_time_of_decline", "true"),
         cond("decline_reason_cpa_block", "false"), cond("bank_error_identified", "true")),
    path("up2", "drop_to_bau", *GATE, cond("service_complaint", "false"),
         cond("sufficient_funds_at_time_of_decline", "true"), cond("decline_reason_cpa_block", "false"),
         cond("bank_error_identified", "false")),
]
GOOD_BRANCHES = [
    {"branch_id": "comms", "applies_to_outcomes": [], "conditions": [],
     "actions": [{"type": "apologise"}, {"type": "explain_outcome"}]},
    {"branch_id": "vuln", "applies_to_outcomes": [], "conditions": [cond("customer_vulnerable", "true")],
     "actions": [{"type": "signpost_vulnerable"}]},
    {"branch_id": "fin", "applies_to_outcomes": [], "conditions": [cond("customer_financial_difficulty", "true")],
     "actions": [{"type": "signpost_vulnerable"}]},
    {"branch_id": "pwal", "applies_to_outcomes": ["not_upheld"], "conditions": [], "actions": [{"type": "pay_pwal"}]},
    {"branch_id": "redress", "applies_to_outcomes": ["upheld"], "conditions": [],
     "actions": [{"type": "pay_distress"}, {"type": "pay_redress"}, {"type": "record_feedback"}]},
]


def pam(paths=GOOD_PATHS, branches=GOOD_BRANCHES):
    return {"decision_paths": paths, "plan_branches": branches}


def results(model):
    out = []
    for name, fn in (("pam_decision_accuracy", pam_check.rules), ("pam_action_accuracy", pam_check.actions)):
        status, score, reason, details = fn({"answer": model}, 1.0)
        out.append(Result(name, "judge", status, reason=reason, score=score, details=details))
    return out


def test_a_correct_pam_passes_and_rule_6_is_not_checkable():
    status, score, reason, d = pam_check.rules({"answer": pam()}, 1.0)
    assert status == "pass" and score == 1.0 and reason.startswith("8 of 8")
    rows = {r["id"]: r for r in d["rows"]}
    assert rows[6]["status"] == "not_checkable"
    assert [v["balance"] for v in rows[4]["variants"]] == ["not enough money", "enough money"]
    assert rows[9]["variants"][0]["assumed"] == ["bank_error_identified"]      # made-up question answered "no"
    assert pam_check.actions({"answer": pam()}, 1.0)[0] == "pass"


def test_ignoring_the_service_complaint_fails_rule_4_with_a_plain_reason():
    paths = [p for p in GOOD_PATHS if p["path_id"] != "service"]
    paths = [{**p, "conditions": [c for c in p["conditions"] if c["slot_id"] != "service_complaint"]} for p in paths]
    status, _, reason, d = pam_check.rules({"answer": pam(paths)}, 1.0)
    assert status == "fail" and "rule 4 (complaint is about our service)" in reason
    row = next(r for r in d["rows"] if r["id"] == 4)
    assert row["reason"] == "With not enough money: the PAM says Not upheld; the key says Drop to BAU."


def test_two_outcomes_or_none_fail():
    overlap = GOOD_PATHS + [path("cpa_up", "upheld", cond("decline_reason_cpa_block", "true"))]
    row = next(r for r in pam_check.rules({"answer": pam(overlap)}, 1.0)[3]["rows"] if r["id"] == 8)
    assert row["status"] == "fail" and "two outcomes" in row["reason"]
    hole = [p for p in GOOD_PATHS if p["path_id"] != "cpa"]
    row = next(r for r in pam_check.rules({"answer": pam(hole)}, 1.0)[3]["rows"] if r["id"] == 8)
    assert row["reason"] == "The PAM gives no outcome."


def test_actions_need_financial_difficulty_and_no_upheld_actions():
    branches = [b for b in GOOD_BRANCHES if b["branch_id"] != "fin"]
    branches.append({"branch_id": "bad", "applies_to_outcomes": [], "conditions": [], "actions": [{"type": "pay_distress"}]})
    status, _, reason, d = pam_check.actions({"answer": pam(branches=branches)}, 1.0)
    assert status == "fail"
    assert "Not upheld, signpost vulnerable: Not planned when customer financial difficulty." in reason
    assert "Planned for Not upheld (Upheld only)." in reason
    only_bau = [p for p in GOOD_PATHS if p["outcome"] == "drop_to_bau"]
    assert pam_check.actions({"answer": pam(only_bau)}, 1.0)[0] == "skip"


def test_upheld_actions_are_checked_too():
    rows = pam_check.actions({"answer": pam()}, 1.0)[3]["rows"]
    assert {r["outcome"] for r in rows} == {"not_upheld", "upheld"}
    branches = GOOD_BRANCHES[:-1] + [{"branch_id": "up", "applies_to_outcomes": ["upheld"], "conditions": [],
                                      "actions": [{"type": "pay_redress"}, {"type": "pay_pwal"}]}]
    status, _, reason, d = pam_check.actions({"answer": pam(branches=branches)}, 1.0)
    assert status == "fail"
    assert "Upheld, pay distress: Not planned." in reason
    assert "Upheld, pay pwal: Planned for Upheld, which the page doesn't allow." in reason
    no_upheld = [p for p in GOOD_PATHS if p["outcome"] != "upheld"]
    status, _, reason, d = pam_check.actions({"answer": pam(no_upheld)}, 1.0)
    assert status == "pass" and d["not_decided"] == ["Upheld"] and "never decides Upheld" in reason


def test_report_and_consistency_views():
    good, bad = results(pam()), results(pam([p for p in GOOD_PATHS if p["path_id"] != "cpa"]))
    assert pam_verdict(good)["status"] == "pass" and pam_verdict(bad)["status"] == "fail"
    assert "Decision rules" in pam_case_html(bad) and "Actions for each outcome" in pam_case_html(bad)
    reps = [CaseResult("TC_001", rep=0, results=good), CaseResult("TC_001", rep=1, results=bad)]
    summary = run_summary(reps)
    assert summary["passed"] == 1 and summary["rules"] == [(8, "Code 58/59, balance equal to or more than the payment, CPA block", 1)]
    data = pam_consistency(reps)
    row8 = next(r for r in data["rules"] if r["label"].startswith("Rule 8"))
    assert row8["cells"] == [("Drop to BAU", True), ("No outcome", False)] and row8["varies"]
    assert any("Rule 8" in line for line in data["summary"])
    assert "What the PAM decides for each rule" in pam_consistency_html(reps)
    run = Run(agent="resolution_agent", suite="pam", reps=2, run_id="t", cases=reps,
              consistency={"all_pass": ["pam_decision_accuracy", "pam_action_accuracy"]})
    html = report_html(run)
    assert "1 of 2 PAMs match the answer key" in html and "What the PAM decides for each rule" in html


def test_other_agents_keep_the_generic_view():
    case = CaseResult("KA_1", results=[Result("correctness", "judge", "pass")])
    assert pam_consistency([case, case]) is None and pam_consistency_html([case, case]) == ""
    assert pam_case_html(case.results) == "" and pam_verdict(case.results) is None


def test_the_pam_itself_is_shown_in_the_case_and_per_run():
    model = {**pam(), "proposed_predicates": [{"key": "bank_error_identified"}]}
    page = pam_case_html(results(model), model)
    assert "The PAM in this run" in page and "Decision paths (9)" in page and "Plan branches (5)" in page
    assert "debit card decline code: not 58 or 59" in page and "bank error identified" in page
    reps = [CaseResult("TC_001", rep=0, results=results(model), details={"procedure_application_model": model})] * 2
    assert pam_consistency_html(reps).count("the PAM</summary>") == 2
