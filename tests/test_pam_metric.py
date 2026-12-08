import json

import pytest

from agents.resolution_agent.pam_metric import evaluate
from src.core import paths
from src.core.results import ERROR, FAIL, PASS, load_run
from src.runners.suite_runner import run_suite


def scenario(**overrides):
    return {
        "id": "RULE-1",
        "athena_doc_id": "fixture",
        "athena_section": "section",
        "expected_outcome": "not_upheld",
        "critical": False,
        "validation_status": "approved",
        "predicates": {"eligible": True, "decline_code": 58},
        **overrides,
    }


def condition(slot="eligible", operator="equals", values=None):
    return {"slot_id": slot, "operator": operator, "values": values if values is not None else ["true"]}


def path(outcome="not_upheld", conditions=None, path_id="generated"):
    return {"path_id": path_id, "outcome": outcome, "conditions": [condition()] if conditions is None else conditions}


@pytest.mark.parametrize(("paths", "expected_status", "scenario_status"), [
    ([path(path_id="different-id")], PASS, "pass"),
    ([path(conditions=[condition("decline_code", "in", ["58", "59"])])], PASS, "pass"),
    ([path(conditions=[condition("decline_code", "not_in", ["58", "59"])])], FAIL, "fail"),
    ([path("upheld")], FAIL, "fail"),
    ([path(), path("upheld", path_id="overlap")], FAIL, "fail"),
    ([path(), path(path_id="same-outcome")], PASS, "pass"),
    ([path(), path(path_id="unknown-same", conditions=[condition("unknown")])], PASS, "pass"),
    ([path(), path("upheld", conditions=[condition("unknown")])], ERROR, "non_evaluable"),
    ([path(conditions=[condition(values=["false"])])], FAIL, "fail"),
    ([path(conditions=[condition(), condition("decline_code", "equals", ["59"])])], FAIL, "fail"),
    ([path(conditions=[condition("new_predicate")])], ERROR, "non_evaluable"),
    ([path(conditions=[condition(operator="unsupported")])], ERROR, "non_evaluable"),
    ([path(), path("upheld", conditions=[condition(values=["false"]), condition("unknown")])], PASS, "pass"),
])
def test_decision_paths(paths, expected_status, scenario_status):
    status, score, _, details = evaluate({"answer": {"decision_paths": paths}, "expected_answer": [scenario()]}, 0.95)
    assert status == expected_status
    assert details["scenarios"][0]["status"] == scenario_status
    assert score == {PASS: 1, FAIL: 0, ERROR: None}[status]


def test_missing_condition_exposes_wrong_outcome():
    pam = {"decision_paths": [path(conditions=[])]}
    negative = scenario(predicates={"eligible": False}, expected_outcome="drop_to_bau")
    assert evaluate({"answer": pam, "expected_answer": [negative]}, 0.95)[:2] == (FAIL, 0.0)


def test_reviewed_predicate_mapping_and_coverage():
    pam = {"decision_paths": [path(conditions=[condition("generated_slot")])]}
    mapped = scenario(predicate_mappings={"generated_slot": "eligible"})
    pending = scenario(id="RULE-2", validation_status="pending")
    status, score, _, details = evaluate({"answer": pam, "expected_answer": [mapped, pending]}, 0.95)
    assert (status, score, details["coverage"]) == (ERROR, 1.0, 0.5)


def test_critical_failure_overrides_score():
    pam = {"decision_paths": [path()]}
    scenarios = [scenario(id=str(i)) for i in range(19)]
    scenarios.append(scenario(id="critical", critical=True, expected_outcome="upheld"))
    status, score, _, details = evaluate({"answer": pam, "expected_answer": scenarios}, 0.95)
    assert (status, score, details["critical_failures"]) == (FAIL, 0.95, 1)


@pytest.mark.parametrize("pam", [None, {}, {"decision_paths": "not a list"}])
def test_missing_or_malformed_pam(pam):
    assert evaluate({"answer": pam, "expected_answer": [scenario()]}, 0.95)[:2] == (ERROR, None)


@pytest.mark.parametrize("pipeline_error", [None, "Resolution Agent returned an error in resolution_agent_result"])
def test_offline_suite_uses_standalone_pam_without_llm(tmp_path, monkeypatch, pipeline_error):
    monkeypatch.setattr(paths, "OUTPUTS_DIR", tmp_path)
    trace = tmp_path / "traces" / "resolution_agent" / "sanity" / "TC_001.json"
    trace.parent.mkdir(parents=True)
    def event(decision):
        return {"actions": {"stateDelta": {"procedure_application_model": {"decision_paths": [decision]}}}}

    trace.write_text(json.dumps({
        "pipeline_error": pipeline_error,
        "raw_events": [event(path())],
        "complaints_workflow": {"raw_events": [event(path("upheld"))]},
    }))
    case = {
        "test_case_id": "TC_001",
        "input": {"complaint_reference": "fixture"},
        "expected": {"pam_scenarios": [scenario()]},
    }
    monkeypatch.setattr("src.runners.suite_runner.load_cases", lambda *_: [case])

    def unexpected_llm():
        pytest.fail("M01 requested an LLM")

    monkeypatch.setattr("src.clients.cortex_client.deepeval_llm", unexpected_llm)
    run = run_suite("resolution_agent", "pam", offline=True, judges=False)
    (result,) = load_run(run.folder).cases[0].results
    assert (result.status, result.engine, result.score) == (PASS, "deterministic", 1.0)
    assert result.details["scenarios"][0]["actual_outcome"] == "not_upheld"
    assert run.cases[0].details.get("pam_trace_warning") == pipeline_error


@pytest.mark.parametrize(("fallback_outcome", "expected_outcome", "status"), [
    ("drop_to_bau", "drop_to_bau", PASS),
    ("drop_to_bau", "upheld", FAIL),
    ("upheld", "drop_to_bau", ERROR),
    (None, "drop_to_bau", ERROR),
])
def test_partial_boolean_completions(fallback_outcome, expected_outcome, status):
    paths = [path("drop_to_bau", [condition("third_party")], path_id="third-party")]
    if fallback_outcome:
        paths.append(path(fallback_outcome, [condition("third_party", values=["false"]),
                                            condition("repeat")], path_id="repeat"))
    actual, _, _, details = evaluate({
        "answer": {"decision_paths": paths},
        "expected_answer": [scenario(predicates={"repeat": True}, expected_outcome=expected_outcome)],
        "contexts": {"third_party": {"value_type": "boolean"}, "repeat": {"value_type": "boolean"}},
    }, 0.95)
    assert actual == status
    if status in (PASS, FAIL):
        assert details["scenarios"][0]["boolean_completion"] == {
            "predicates": ["third_party"], "combinations": 2, "path_ids": ["repeat", "third-party"],
        }
    else:
        assert details["scenarios"][0]["actual_outcome"] is None


def test_boolean_completions_require_domain_pack_types():
    paths = [path(conditions=[condition("unknown")]), path(conditions=[condition("unknown", values=["false"])])]
    status, score, _, _ = evaluate({
        "answer": {"decision_paths": paths},
        "expected_answer": [scenario()],
        "contexts": {"unknown": {"value_type": "enum"}},
    }, 0.95)
    assert (status, score) == (ERROR, None)
