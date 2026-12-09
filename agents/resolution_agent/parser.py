"""Report pipeline failures and load selected PAM answer keys."""

import json
import time
from pathlib import Path

from src.core import paths
from src.core.exceptions import ConfigError
from src.utils.adk_trace import state

from agents.resolution_agent.pam_answer_key import (
    StaleAnswerKey, cache_files, reference_rules, reviewed_scenarios, write_draft,
)
from agents.resolution_agent.pam_plan_key import plan_key_for_run

PAM_METRICS = {"pam_decision_logic_correctness", "pam_reference_agreement"}
PLAN_METRIC = "pam_plan_actions"


def parse(trace, case):
    if error := trace.get("pipeline_error"):
        raise ConfigError(error)
    return _case_fields(trace, case)


def _case_fields(trace, case):
    expected = case.get("expected", {})
    if "pam_answer_key" not in expected:
        return {"pam_scenarios": expected.get("pam_scenarios")}

    key_path = expected["pam_answer_key"]
    if not isinstance(key_path, str) or not key_path.strip():
        raise ConfigError("expected.pam_answer_key must be a JSON path, relative to the repository root or absolute.")
    if "pam_scenarios" in expected:
        raise ConfigError("Choose either expected.pam_answer_key or inline expected.pam_scenarios.")
    return _read_key(trace, paths.ROOT / Path(key_path), expected.get("pam_scope"))


def _read_key(trace, key_path, scope):
    key = json.loads(key_path.read_text(encoding="utf-8"))
    scenarios = reviewed_scenarios(trace, key, scope)
    return {
        "pam_scenarios": scenarios,
        "pam_reference": reference_rules(key),
        # the whole key goes with the case, so the report can publish it for review
        "pam_answer_key": {"path": str(key_path), "scope": key["scope"], "version": key["key_version"],
                           "content": key},
    }


def parse_for_run(trace, case, *, metrics, draft_missing):
    if PLAN_METRIC not in metrics:
        return _decision_fields(trace, case, metrics=metrics, draft_missing=draft_missing)
    if error := trace.get("pipeline_error"):
        pam = state(trace, "procedure_application_model")
        if not isinstance(pam, dict) or not pam.get("plan_branches"):
            raise ConfigError(error)
    fields = (_decision_fields(trace, case, metrics=metrics, draft_missing=draft_missing)
              if PAM_METRICS & set(metrics) else {})
    scope = case.get("expected", {}).get("pam_scope") or _anchor_scope(trace)
    fields["pam_plan_key"] = plan_key_for_run(trace, scope, paths.OUTPUTS_DIR / "pam-keys", draft_missing=draft_missing)
    return fields


def _decision_fields(trace, case, *, metrics, draft_missing):
    if not PAM_METRICS & set(metrics):
        return parse(trace, case)

    warning = {}
    if error := trace.get("pipeline_error"):
        pam = state(trace, "procedure_application_model")
        decision_paths = pam.get("decision_paths") if isinstance(pam, dict) else None
        if not set(metrics) <= PAM_METRICS | {PLAN_METRIC} or not isinstance(decision_paths, list) or not decision_paths:
            raise ConfigError(error)
        warning = {"pam_trace_warning": error}

    expected = case.get("expected", {})
    scope = expected.get("pam_scope") or _anchor_scope(trace)
    try:
        fields = _case_fields(trace, case)
    except (FileNotFoundError, StaleAnswerKey):
        if not scope:
            raise
        fields = {}
    if "pam_answer_key" in fields:
        return {**fields, **warning}
    inline = fields.get("pam_scenarios")
    if isinstance(inline, list) and any(
        isinstance(scenario, dict) and scenario.get("validation_status") == "approved" for scenario in inline
    ):
        return {**fields, **warning}
    if not scope and not draft_missing:
        return {**fields, **warning}

    pending, reviewed = cache_files(trace, scope, paths.OUTPUTS_DIR / "pam-keys")
    if reviewed.is_file():
        return {**_read_key(trace, reviewed, scope), **warning}
    if pending.is_file():
        try:
            return {**_read_key(trace, pending, scope), **warning}
        except StaleAnswerKey:
            if not draft_missing:
                raise ConfigError("The cached PAM answer key was made by an older version of the checks. "
                                  "Run with PAM_DRAFT=1 to redraft it.") from None
            pending.replace(pending.with_name(f"{pending.stem}.stale-{time.strftime('%Y%m%d%H%M%S')}.json"))
    if draft_missing:
        write_draft(trace, pending, scope, issue=expected.get("pam_issue"))
        return {**_read_key(trace, pending, scope), **warning}
    raise ConfigError("No matching PAM answer key. Run with PAM_DRAFT=1 and JUDGES=1 to prepare a draft.")


def _anchor_scope(trace):
    """Name the answer key after the anchor Athena page when the case sets no pam_scope."""
    documents = state(trace, "procedure_documents")
    anchors = [doc.get("doc_id") for doc in documents or [] if isinstance(doc, dict) and doc.get("is_anchor")]
    return f"athena-{anchors[0]}" if len(anchors) == 1 and anchors[0] not in (None, "") else None
