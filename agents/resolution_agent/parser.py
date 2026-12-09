"""Report pipeline failures. A PAM check still runs when the agent failed after building its PAM."""

from src.core.exceptions import ConfigError
from src.utils.adk_trace import state


def parse(trace, case):
    if error := trace.get("pipeline_error"):
        pam = state(trace, "procedure_application_model")
        if not isinstance(pam, dict) or not pam.get("decision_paths"):
            raise ConfigError(error)
        return {"pam_trace_warning": error}
    return {}
