import json

import pytest

from agents.resolution_agent.pam_answer_key import JUDGE_CHECKS, draft, judge_key, reviewed_scenarios
from src.core import paths
from src.core.exceptions import ConfigError
from src.runners.suite_runner import run_suite

PASSAGE = "For an eligible third-party complaint, route to the alternate procedure."


@pytest.fixture
def trace():
    return {"raw_events": [{"actions": {"stateDelta": {
        "procedure_documents": [{"doc_id": 101, "title": "Procedure", "content": "## Routing\n" + PASSAGE, "is_anchor": True}],
        "accepted_case": {"envelope": {"issues": [{"statement": "Test issue"}], "records": "exclude me"}},
        "domain_pack": {"pack_ref": "complaints", "version": "1",
                        "predicates": {"third_party": {"value_type": "boolean"}},
                        "outcome_classes": {"drop_to_bau": "Alternate procedure"}},
        "procedure_application_model": {"decision_paths": [{
            "path_id": "P1", "outcome": "drop_to_bau",
            "conditions": [{"slot_id": "third_party", "operator": "equals", "values": ["true"]}],
        }]},
        "procedure_judge_trace": "exclude me",
        "resolution_agent_result": "exclude me",
    }}}]}


@pytest.fixture
def reply():
    return {
        "rules": [{
            "id": "R1", "description": "Third party", "conditions": ["Third party"],
            "business_outcome": "Route to alternate procedure", "exclusions": [], "exceptions": [],
            "dependencies": [], "gaps": [],
            "sources": [{"doc_id": "101", "section": "Routing", "passage": PASSAGE}],
            "outcome": "drop_to_bau", "unexpressed": [],
            "when": [{"slot_id": "third_party", "operator": "equals", "values": ["true"]}],
        }, {
            "id": "R2", "description": "Customer complaint", "conditions": ["Raised by the customer"],
            "business_outcome": "Not decided by this page", "exclusions": [], "exceptions": [],
            "dependencies": [], "gaps": ["The page does not decide complaints raised by the customer."],
            "sources": [{"doc_id": "101", "section": "Routing", "passage": PASSAGE}],
            "outcome": None, "unexpressed": [],
            "when": [{"slot_id": "third_party", "operator": "equals", "values": ["false"]}],
        }],
        "scenarios": [{
            "id": "S1", "rule_id": "R1", "description": "Third party routes to alternate procedure",
            "critical": True, "predicates": {"third_party": True}, "expected_outcome": "drop_to_bau",
            "gaps": [], "validation_status": "approved", "condition_predicates": {"Third party": ["third_party"]},
        }],
    }


def approve(key):
    key["reviewed_by"] = "Test reviewer"
    key["scenarios"][0]["validation_status"] = "approved"
    return key


def test_draft_input_and_review_gate(trace, reply):
    def generate(prompt):
        context = json.loads(prompt.split("\n\nINPUT JSON\n", 1)[1])
        assert set(context) == {"scope", "issue_statements", "documents", "domain_pack"}
        assert context["issue_statements"] == ["General issue"]
        assert "exclude me" not in prompt and "procedure_application_model" not in prompt
        return json.dumps(reply)

    key = draft(trace, "debit", generate, issue="General issue")
    assert key["scenarios"][0]["validation_status"] == "generated"
    assert reviewed_scenarios(trace, key, "debit")[0]["validation_status"] == "unverified"
    scenarios = reviewed_scenarios(trace, approve(key), "debit")
    assert scenarios[0]["athena_doc_id"] == "101"


@pytest.mark.parametrize(("section", "field", "value", "message"), [
    ("procedure_documents", "content", "Changed source", "stale"),
    ("domain_pack", "version", "2", "stale"),
    ("domain_pack", "outcome_classes", {"drop_to_bau": "New definition"}, "stale"),
])
def test_changed_context_rejects_reviewed_key(trace, reply, section, field, value, message):
    key = approve(draft(trace, "debit", lambda _: json.dumps(reply)))
    section_data = trace["raw_events"][0]["actions"]["stateDelta"][section]
    (section_data[0] if isinstance(section_data, list) else section_data)[field] = value
    with pytest.raises(ConfigError, match=message):
        reviewed_scenarios(trace, key, "debit")


def test_fabricated_citation_is_rejected(trace, reply):
    reply["rules"][0]["sources"][0]["passage"] = "Fabricated quotation"
    with pytest.raises(ConfigError, match="could not be found"):
        draft(trace, "debit", lambda _: json.dumps(reply))


def test_unresolved_rule_cannot_be_approved(trace, reply):
    reply["rules"][0]["gaps"] = ["Outcome requires clarification"]
    key = approve(draft(trace, "debit", lambda _: json.dumps(reply)))
    with pytest.raises(ConfigError, match="resolve"):
        reviewed_scenarios(trace, key, "debit")


def test_scenario_values_must_match_pack(trace, reply):
    reply["scenarios"][0]["predicates"]["third_party"] = "yes"
    with pytest.raises(ConfigError, match="invalid Domain Pack"):
        draft(trace, "debit", lambda _: json.dumps(reply))


def test_reviewed_key_runs_in_existing_offline_suite(trace, reply, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    saved = tmp_path / "traces" / "resolution_agent" / "sanity" / "TC_001.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(trace))
    key_path = tmp_path / "reviewed.json"
    key_path.write_text(json.dumps(approve(draft(trace, "debit", lambda _: json.dumps(reply)))))
    case = {"test_case_id": "TC_001", "input": {"complaint_reference": "fixture"},
            "expected": {"pam_scope": "debit", "pam_answer_key": str(key_path)}}
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    run = run_suite("resolution_agent", "pam", offline=True, judges=False)
    (result,) = run.cases[0].results
    assert (result.status, result.score) == ("pass", 1.0)
    assert run.cases[0].details["pam_answer_key"]["version"] == 1


def test_automatic_draft_review_and_reuse(trace, reply, tmp_path, monkeypatch):
    from agents.resolution_agent.pam_answer_key import cache_files

    class CorteX:
        calls = 0

        def generate(self, prompt):
            self.calls += 1
            assert "Generalized issue" in prompt
            context = json.loads(prompt.split("\n\nINPUT JSON\n", 1)[1])
            assert "procedure_application_model" not in context
            assert "resolution_agent_result" not in context
            if "scenarios" in context:
                return json.dumps(judgments(context["scenarios"]))
            return json.dumps(reply)

        def get_model_name(self):
            return "mock"

    model = CorteX()
    monkeypatch.setattr("src.clients.cortex_client.deepeval_llm", lambda: model)
    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    for case_id in ("TC_001", "TC_002"):
        saved = tmp_path / "traces" / "resolution_agent" / "sanity" / f"{case_id}.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(trace))
    cases = [
        {"test_case_id": case_id, "input": {"complaint_reference": "fixture"},
         "expected": {"pam_scope": "debit", "pam_issue": "Generalized issue"}}
        for case_id in ("TC_001", "TC_002")
    ]
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: cases)

    def run(**kwargs):
        return run_suite("resolution_agent", "pam", offline=True, **kwargs)

    result = run(judges=False, draft_missing=True)
    assert all(case.error.startswith("No matching PAM answer key") for case in result.cases)
    assert model.calls == 0

    generated, _ = cache_files(trace, "debit", tmp_path / "pam-keys")
    for kwargs in ({"draft_missing": True}, {"draft_missing": True}, {"judges": False}):
        result = run(**kwargs)
        assert len(result.cases) == 2 and result.passed
        assert all(case.details["pam_answer_key"]["path"] == str(generated) for case in result.cases)
    assert model.calls == 2

    trace["raw_events"][0]["actions"]["stateDelta"]["procedure_documents"][0]["content"] += "\nNew guidance."
    saved.write_text(json.dumps(trace))
    new_pending, _ = cache_files(trace, "debit", tmp_path / "pam-keys")
    result = run(draft_missing=True)
    assert result.cases[0].status == "pass"
    assert result.cases[1].details["pam_answer_key"]["path"] == str(new_pending)
    assert result.cases[1].status == "pass"
    assert model.calls == 4


def test_automatic_scoring_preserves_unmapped_conditions(trace, reply):
    from agents.resolution_agent.pam_metric import evaluate

    reply["rules"][0]["gaps"] = ["Unrelated branch needs additional guidance."]
    complete = reply["scenarios"][0]
    reply["scenarios"].append({**complete, "id": "S2", "condition_predicates": {}})
    reply["scenarios"].append({**complete, "id": "S3", "expected_outcome": None})
    reply["scenarios"].append({**complete, "id": "S4", "gaps": ["Bank-error condition cannot be assigned."]})
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"])))
    scenarios = reviewed_scenarios(trace, key, "debit")
    pam = trace["raw_events"][0]["actions"]["stateDelta"]["procedure_application_model"]
    status, score, _, details = evaluate({"answer": pam, "expected_answer": scenarios}, 0.95)
    assert status == "error" and score == 1.0 and details["non_evaluable"] == 3
    assert details["scenarios"][0]["status"] == "pass"
    assert all("Unrelated branch" not in row["reason"] for row in details["scenarios"])
    assert "No assigned predicate" in details["scenarios"][1]["reason"]
    assert "usable expected outcome" in details["scenarios"][2]["reason"]
    assert "Bank-error condition" in details["scenarios"][3]["reason"]


def judgments(scenarios, logic="pass", **overrides):
    return {
        "scenarios": [
            {"id": row["id"], "checks": dict.fromkeys(JUDGE_CHECKS, "pass") | overrides, "reason": "Test finding"}
            for row in scenarios
        ],
        "rules": [{"id": rule_id, "logic": logic, "reason": "Test logic finding"} for rule_id in ("R1", "R2")],
    }


@pytest.mark.parametrize(("check", "value", "status"), [
    ("outcome", "fail", "rejected"),
    ("mapping", "unclear", "ambiguous"),
])
def test_independent_judge_gates_scoring(trace, reply, check, value, status):
    key = draft(trace, "debit", lambda _: json.dumps(reply))
    key["judge"] = judge_key(trace, key, lambda _: json.dumps(judgments(key["scenarios"], **{check: value})))
    assert reviewed_scenarios(trace, key, "debit")[0]["validation_status"] == status
    key["scenarios"][0]["description"] = "Modified after validation"
    with pytest.raises(ConfigError, match="validation is stale"):
        reviewed_scenarios(trace, key, "debit")


def test_wrong_athena_section_rejected(trace, reply):
    reply["rules"][0]["sources"][0]["section"] = "Invented heading"
    with pytest.raises(ConfigError, match="could not be found"):
        draft(trace, "debit", lambda _: json.dumps(reply))


def test_generated_key_retries_invalid_citation_once(trace, reply, tmp_path, monkeypatch):
    from copy import deepcopy

    from agents.resolution_agent.pam_answer_key import write_draft

    invalid = deepcopy(reply)
    invalid["rules"][0]["sources"][0]["section"] = "Wrong heading"
    calls = []

    class Model:
        def generate(self, prompt):
            calls.append(prompt)
            if len(calls) == 1:
                return json.dumps(invalid)
            if len(calls) == 2:
                assert "CITATION CORRECTION" in prompt
                assert "Wrong heading" in prompt
                return json.dumps(reply)
            return json.dumps(judgments(reply["scenarios"]))

        def get_model_name(self):
            return "mock"

    monkeypatch.setattr("src.clients.cortex_client.deepeval_llm", Model)
    output = tmp_path / "key.json"
    write_draft(trace, output, "debit")
    assert len(calls) == 3
    assert reviewed_scenarios(trace, json.loads(output.read_text()), "debit")[0]["validation_status"] == "llm_validated"
