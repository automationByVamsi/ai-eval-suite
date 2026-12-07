"""Report pipeline failures and load selected PAM answer keys."""

import json
from pathlib import Path

from src.core import paths
from src.core.exceptions import ConfigError

from agents.resolution_agent.pam_answer_key import StaleAnswerKey, cache_files, reviewed_scenarios, write_draft


def parse(trace, case):
    if error := trace.get("pipeline_error"):
        raise ValueError(error)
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
        "pam_answer_key": {"path": str(key_path), "scope": key["scope"], "version": key["key_version"]},
    }


def parse_for_run(trace, case, *, metrics, draft_missing):
    if "pam_decision_logic_correctness" not in metrics:
        return parse(trace, case)

    expected = case.get("expected", {})
    scope = expected.get("pam_scope")
    try:
        fields = parse(trace, case)
    except (FileNotFoundError, StaleAnswerKey):
        if not scope:
            raise
        fields = {}
    if "pam_answer_key" in fields:
        return fields
    inline = fields.get("pam_scenarios")
    if isinstance(inline, list) and any(
        isinstance(scenario, dict) and scenario.get("validation_status") == "approved" for scenario in inline
    ):
        return fields
    if not scope and not draft_missing:
        return fields

    pending, reviewed = cache_files(trace, scope, paths.OUTPUTS_DIR / "pam-keys")
    if reviewed.is_file():
        return _read_key(trace, reviewed, scope)
    if not pending.exists() and draft_missing:
        write_draft(trace, pending, scope, issue=expected.get("pam_issue"))
    if pending.is_file():
        raise ConfigError(f"Awaiting rule review. Review {pending} and save the approved key to {reviewed}.")
    raise ConfigError("No matching reviewed PAM answer key. Run with PAM_DRAFT=1 and JUDGES=1 to prepare a draft.")
