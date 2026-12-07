"""Report pipeline failures and load selected PAM answer keys."""

import json
from pathlib import Path

from src.core import paths
from src.core.exceptions import ConfigError

from agents.resolution_agent.pam_answer_key import reviewed_scenarios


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
    key = json.loads((paths.ROOT / Path(key_path)).read_text(encoding="utf-8"))
    scenarios = reviewed_scenarios(trace, key, expected.get("pam_scope"))
    return {
        "pam_scenarios": scenarios,
        "pam_answer_key": {"path": key_path, "scope": key["scope"], "version": key["key_version"]},
    }
