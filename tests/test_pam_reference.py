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
    assert undecided["usable"] is False and undecided["declared_undecided"] is True   # never depends on the judge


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
    saved = tmp_path / "traces" / "resolution_agent" / "pam" / "TC_001.json"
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
    saved = tmp_path / "traces" / "resolution_agent" / "pam" / "TC_001.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(trace))
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "fixture"}}
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    decision = ["pam_decision_logic_correctness", "pam_reference_agreement"]
    run = run_suite("resolution_agent", "pam_full", offline=True, draft_missing=True, metrics=decision)
    results = {result.name: result.status for result in run.cases[0].results}
    assert results == {"pam_decision_logic_correctness": "pass", "pam_reference_agreement": "pass"}
    assert run.cases[0].details["pam_answer_key"]["scope"] == "athena-101"
    assert len(calls) == 2

    again = run_suite("resolution_agent", "pam_full", offline=True, draft_missing=True, metrics=decision)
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
    assert "leaves them undecided" in reason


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


# --- questions the PAM adds itself (proposed predicates) --------------------------------------------------

ADDED = {"key": "bank_error", "value_type": "boolean", "created_reason": "Athena asks for indications of bank error"}


def with_bank_error(*extra_paths):
    """GOOD, but not upheld also needs no bank error, and a bank error is upheld."""
    model = json.loads(json.dumps(GOOD))
    model["proposed_predicates"] = [ADDED]
    model["decision_paths"][2]["conditions"].append(cond("bank_error", "equals", "false"))
    model["decision_paths"].append({"path_id": "P5", "outcome": "upheld", "conditions": [
        cond("third_party", "equals", "false"), cond("code", "in", "58", "59"), cond("funds", "equals", "false"),
        cond("bank_error", "equals", "true")]})
    model["decision_paths"] += list(extra_paths)
    return model


def test_added_question_for_an_unexpressed_condition_is_a_finding_not_a_defect():
    status, score, reason, details = run(with_bank_error())
    assert status == "pass" and score == 1.0
    assert details["counts"]["pam_gap_question"] == 2 and details["counts"]["disagree"] == 0
    assert details["pam_added_questions"][0]["key"] == "bank_error" and "added" in reason


def test_added_question_that_creates_an_overlap_is_still_a_defect():
    overlap = {"path_id": "P6", "outcome": "upheld", "conditions": [cond("third_party", "equals", "true"),
                                                                    cond("bank_error", "equals", "true")]}
    status, _, _, details = run(with_bank_error(overlap))
    assert status == "fail" and details["counts"]["pam_conflict"] > 0


def test_m01_explains_outcomes_that_hinge_on_an_added_question():
    from agents.resolution_agent.pam_metric import evaluate as m01

    base = {"id": "S", "validation_status": "llm_validated", "athena_doc_id": "1", "athena_section": "s",
            "critical": True, "predicate_mappings": {}}
    no_funds = {**base, "id": "not_upheld", "expected_outcome": "not_upheld", "assumptions": ["No bank error"],
                "predicates": {"third_party": False, "code": 58, "funds": False}}
    third = {**base, "id": "third_party", "expected_outcome": "drop_to_bau", "assumptions": [],
             "predicates": {"third_party": True, "code": 58, "funds": False}}
    overlap = {"path_id": "P6", "outcome": "upheld", "conditions": [cond("third_party", "equals", "true"),
                                                                    cond("bank_error", "equals", "true")]}
    status, _, reason, details = m01({"answer": with_bank_error(overlap), "expected_answer": [no_funds, third],
                                      "contexts": DEFINITIONS}, 0.95)
    rows = {row["id"]: row for row in details["scenarios"]}
    assert rows["not_upheld"]["status"] == "pam_question" and "bank_error=false → not_upheld" in rows["not_upheld"]["reason"]
    assert rows["third_party"]["status"] == "fail" and "does not require" in rows["third_party"]["reason"]
    assert status == "fail" and details["planned"] == 1 and details["pam_question"] == 1


# --- undecided cases and stale keys ------------------------------------------------------------------------

def test_undecided_case_is_never_blocked_by_a_judge_objection(trace, reply):  # noqa: F811
    reply["scenarios"].append({**reply["scenarios"][0], "id": "S2", "rule_id": "R2", "expected_outcome": None,
                               "predicates": {"third_party": False}, "gaps": ["The page does not decide this."],
                               "condition_predicates": {"Raised by the customer": ["third_party"]}})
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    verdicts = judgments(key["scenarios"], logic="fail")
    verdicts["rules"][0]["logic"] = "pass"
    verdicts["scenarios"][1]["checks"]["outcome"] = "fail"
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(verdicts))
    scenarios, (status, *_rest) = _scored(trace, key)
    assert scenarios[1]["validation_status"] == "athena_undecided" and "Key judge note" in " ".join(scenarios[1]["gaps"])
    assert status == "pass"
    undecided = reference_rules(key)["rules"][1]
    assert undecided["declared_undecided"] is True and "Key judge note" in undecided["reason"]


def test_stale_cached_key_is_set_aside_and_redrafted(trace, reply, tmp_path, monkeypatch):  # noqa: F811
    from agents.resolution_agent import parser
    from agents.resolution_agent.pam_answer_key import cache_files
    from src.core import paths

    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    pending, _ = cache_files(trace, "athena-101", tmp_path / "pam-keys")
    pending.parent.mkdir(parents=True)
    old = draft(trace, "athena-101", lambda _: json.dumps(reply))
    old["judge"] = {"version": 0, "key_digest": "old", "scenarios": []}
    pending.write_text(json.dumps(old))

    def redraft(trace_, output, scope, issue=None):
        key = draft(trace_, scope, lambda _: json.dumps(reply))
        key["judge"] = judge_key(trace_, key, lambda _: json.dumps(judgments(key["scenarios"])))
        output.write_text(json.dumps(key))

    monkeypatch.setattr(parser, "write_draft", redraft)
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "x"}}
    with pytest.raises(ConfigError, match="older version"):
        parser.parse_for_run(trace, case, metrics=["pam_decision_logic_correctness"], draft_missing=False)
    fields = parser.parse_for_run(trace, case, metrics=["pam_decision_logic_correctness"], draft_missing=True)
    assert fields["pam_scenarios"][0]["validation_status"] == "llm_validated"
    assert len(list(pending.parent.glob("*.stale-*.json"))) == 1
