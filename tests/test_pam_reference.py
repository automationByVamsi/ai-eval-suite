import json

import pytest

from agents.resolution_agent.pam_answer_key import draft, judge_key, reference_rules, reviewed_scenarios
from agents.resolution_agent.pam_reference import evaluate
from src.core.exceptions import ConfigError
from tests.test_pam_answer_key import judgments, reply, trace  # noqa: F401 — shared fixtures

DEFINITIONS = {
    "third_party": {"value_type": "boolean"},
    "funds": {"value_type": "boolean"},
    "code": {"value_type": "number"},
}


def cond(slot, operator, *values):
    return {"slot_id": slot, "operator": operator, "values": list(values)}


def rule(rule_id, outcome, *when, unexpressed=()):
    return {"id": rule_id, "outcome": outcome, "when": list(when), "unexpressed": list(unexpressed), "usable": True}


REFERENCE = {"rules": [
    {**rule("funds_available", None, cond("third_party", "equals", "false"), cond("code", "in", "58", "59"),
            cond("funds", "equals", "true")), "usable": False, "declared_undecided": True},
    rule("third_party", "drop_to_bau", cond("third_party", "equals", "true")),
    rule("other_code", "drop_to_bau", cond("third_party", "equals", "false"), cond("code", "not_in", "58", "59")),
    rule("no_funds", "not_upheld", cond("third_party", "equals", "false"), cond("code", "in", "58", "59"),
         cond("funds", "equals", "false"), unexpressed=["No bank error"]),
]}


def pam(*paths):
    return {"decision_paths": [
        {"path_id": f"P{index}", "outcome": outcome, "conditions": list(conditions)}
        for index, (outcome, conditions) in enumerate(paths, 1)
    ]}


GOOD = pam(
    ("drop_to_bau", [cond("third_party", "equals", "true")]),
    ("drop_to_bau", [cond("third_party", "equals", "false"), cond("code", "not_in", "58", "59")]),
    ("not_upheld", [cond("third_party", "equals", "false"), cond("code", "in", "58", "59"),
                    cond("funds", "equals", "false")]),
    ("upheld", [cond("third_party", "equals", "false"), cond("code", "in", "58", "59"),
                cond("funds", "equals", "true")]),
)


def run(model, reference=REFERENCE):
    return evaluate({"answer": model, "expected_answer": reference, "contexts": DEFINITIONS}, 1.0)


def test_agreeing_pam_passes_and_reports_gaps():
    status, score, _, details = run(GOOD)
    assert status == "pass" and score == 1.0
    assert details["inputs"]["code"] == [57, 58, 59, 60]
    assert details["counts"]["pam_only"] == 2   # in-scope code with funds available: Athena is silent
    assert details["pam_paths_not_confirmed"] == ["P4"]
    assert details["condition_comparison"][2]["unexpressed"] == ["No bank error"]
    assert details["reference_coverage"] == 1.0


def test_wrong_outcome_fails():
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][2]["outcome"] = "upheld"
    status, score, _, details = run(model)
    assert status == "fail" and score < 1.0 and details["counts"]["disagree"] == 2
    assert details["examples"]["disagree"][0]["pam_paths"] == ["P3"]


def test_missing_condition_creates_overlap_and_extra_condition_creates_hole():
    model = json.loads(json.dumps(GOOD))
    model["decision_paths"][3]["conditions"].pop()                 # upheld no longer requires funds
    model["decision_paths"][0]["conditions"].append(cond("funds", "equals", "true"))
    status, _, _, details = run(model)
    assert status == "fail"
    assert details["counts"]["pam_conflict"] > 0 and details["counts"]["pam_missing"] > 0
    assert details["condition_comparison"][0]["extra_in_pam"] == ["funds"]


def test_unsupported_inputs_are_errors_not_scores():
    assert run({"decision_paths": []})[0] == "error"
    assert run(GOOD, {"rules": [{**REFERENCE["rules"][0], "usable": False, "reason": "x"}]})[0] == "error"
    text = {**DEFINITIONS, "code": {"value_type": "text"}}
    assert evaluate({"answer": GOOD, "expected_answer": REFERENCE, "contexts": text}, 1.0)[0] == "error"


@pytest.mark.parametrize(("logic", "usable"), [("pass", True), ("fail", False), ("unclear", False)])
def test_reference_rules_require_validated_logic(trace, reply, logic, usable):  # noqa: F811
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"], logic=logic)))
    reviewed_scenarios(trace, key, "debit")
    row, undecided = reference_rules(key)["rules"]
    assert row["usable"] is usable and row["when"] == reply["rules"][0]["when"]
    assert undecided["usable"] is False and undecided["declared_undecided"] is usable


@pytest.mark.parametrize("change", [
    {"when": [cond("unknown", "equals", "true")]},
    {"when": [cond("third_party", "equals", "maybe")]},
    {"when": [cond("third_party", "equals", "true", "false")]},
    {"outcome": "refund"},
    {"unexpressed": ["Not one of the rule conditions"]},
])
def test_draft_rejects_invalid_rule_logic(trace, reply, change):  # noqa: F811
    reply["rules"][0].update(change)
    with pytest.raises(ConfigError):
        draft(trace, "debit", lambda _: json.dumps(reply))


def test_full_pam_suite_runs_both_metrics_offline(trace, reply, tmp_path, monkeypatch):  # noqa: F811
    from src.core import paths
    from src.runners.suite_runner import run_suite

    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    saved = tmp_path / "traces" / "resolution_agent" / "sanity" / "TC_001.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(trace))
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"])))
    key_path = tmp_path / "key.json"
    key_path.write_text(json.dumps(key))
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "fixture"},
            "expected": {"pam_scope": "debit", "pam_answer_key": str(key_path)}}
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    run = run_suite("resolution_agent", "pam_full", offline=True, judges=False)
    results = {result.name: result for result in run.cases[0].results}
    assert results["pam_decision_logic_correctness"].status == "pass"
    assert (results["pam_reference_agreement"].status, results["pam_reference_agreement"].score) == ("pass", 1.0)


def test_sanity_style_case_drafts_and_scores_without_pam_fields(trace, reply, tmp_path, monkeypatch):  # noqa: F811
    from src.core import paths
    from src.runners.suite_runner import run_suite

    calls = []

    class CorteX:
        def generate(self, prompt):
            calls.append(prompt)
            return json.dumps(reply if len(calls) == 1 else judgments(reply["scenarios"]))

        def get_model_name(self):
            return "mock"

    monkeypatch.setattr("src.clients.cortex_client.deepeval_llm", CorteX)
    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    saved = tmp_path / "traces" / "resolution_agent" / "sanity" / "TC_001.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(trace))
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "fixture"}}
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    run = run_suite("resolution_agent", "pam_full", offline=True, draft_missing=True)
    results = {result.name: result.status for result in run.cases[0].results}
    assert results == {"pam_decision_logic_correctness": "pass", "pam_reference_agreement": "pass"}
    assert run.cases[0].details["pam_answer_key"]["scope"] == "athena-101"
    assert len(calls) == 2

    again = run_suite("resolution_agent", "pam_full", offline=True, draft_missing=True)
    assert again.cases[0].status == "pass" and len(calls) == 2          # the cached key is reused


def test_incomplete_reference_is_not_scored():
    only_not_upheld = {"rules": [REFERENCE["rules"][3]]}
    status, score, reason, details = run(GOOD, only_not_upheld)
    assert status == "error" and score == 1.0 and "incomplete" in reason
    assert details["reference_coverage"] < 0.95


def test_incomplete_draft_is_retried_with_the_missing_combinations(trace, reply):  # noqa: F811
    from copy import deepcopy

    incomplete = deepcopy(reply)
    incomplete["rules"].pop()                       # nothing decides third_party = false
    prompts = []

    def generate(prompt):
        prompts.append(prompt)
        return json.dumps(incomplete if len(prompts) == 1 else reply)

    key = draft(trace, "debit", generate)
    assert len(prompts) == 2 and len(key["rules"]) == 2
    assert "COMPLETENESS CORRECTION" in prompts[1] and "third_party = false" in prompts[1]
    assert "COMPLETENESS CORRECTION" not in prompts[0]


def test_draft_that_stays_incomplete_is_rejected(trace, reply):  # noqa: F811
    from agents.resolution_agent.pam_answer_key import DRAFT_ATTEMPTS, IncompleteAnswerKey

    reply["rules"].pop()
    prompts = []
    with pytest.raises(IncompleteAnswerKey, match="no applicable rule"):
        draft(trace, "debit", lambda prompt: prompts.append(prompt) or json.dumps(reply))
    assert len(prompts) == DRAFT_ATTEMPTS


def _scored(trace, key):
    from agents.resolution_agent.pam_metric import evaluate as m01

    scenarios = reviewed_scenarios(trace, key, "debit")
    pam = trace["raw_events"][0]["actions"]["stateDelta"]["procedure_application_model"]
    return scenarios, m01({"answer": pam, "expected_answer": scenarios}, 0.95)


def test_case_athena_leaves_undecided_is_not_a_test(trace, reply):  # noqa: F811
    reply["scenarios"].append({**reply["scenarios"][0], "id": "S2", "rule_id": "R2", "expected_outcome": None,
                               "predicates": {"third_party": False}, "gaps": ["The page does not decide this."],
                               "condition_predicates": {"Raised by the customer": ["third_party"]}})
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"])))
    scenarios, (status, score, reason, details) = _scored(trace, key)
    assert scenarios[1]["validation_status"] == "athena_undecided"
    assert (status, score, details["planned"], details["athena_undecided"]) == ("pass", 1.0, 1, 1)
    assert "leaves undecided" in reason


def test_condition_without_predicate_is_scored_as_an_assumption(trace, reply):  # noqa: F811
    reply["rules"][0]["conditions"].append("No bank error")
    reply["rules"][0]["unexpressed"] = ["No bank error"]
    reply["scenarios"][0]["gaps"] = ["The Domain Pack has no bank-error predicate."]
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"])))
    scenarios, (status, _, reason, details) = _scored(trace, key)
    assert scenarios[0]["validation_status"] == "llm_validated" and scenarios[0]["assumptions"] == ["No bank error"]
    assert status == "pass" and details["scored_with_assumptions"] == 1
    assert "assuming: No bank error" in details["scenarios"][0]["reason"]


def test_unexplained_gap_still_blocks_scoring(trace, reply):  # noqa: F811
    reply["scenarios"][0]["gaps"] = ["Some other material condition cannot be represented."]
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"])))
    scenarios, (status, *_rest) = _scored(trace, key)
    assert scenarios[0]["validation_status"] == "unmappable" and status == "error"
