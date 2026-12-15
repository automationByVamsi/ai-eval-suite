"""Report pipeline failures and build the evidence binding view. A PAM or binding check still runs when the agent
failed after building its PAM or binding its evidence."""

from agents.resolution_agent.binding_check import _json, binding_view
from src.core.exceptions import ConfigError
from src.utils.adk_trace import state


def parse(trace, case):
    out = {}
    result = _json(state(trace, "resolution_agent_result")) or _json(state(trace, "resolution_request"))
    view = binding_view(state(trace, "accepted_case"), state(trace, "case_adjudication_model"),
                        state(trace, "domain_pack"), state(trace, "procedure_application_model"),
                        result.get("questions") if isinstance(result, dict) else None)
    if view:
        out["evidence_binding"] = view
        # one line per fact, for the Consistency tab ("slot: value (status)")
        out["binding_facts"] = [f"{b.get('slot_id')}: {b.get('value')} ({b.get('status')})"
                                for b in view["bindings"] if isinstance(b, dict)]
    pam_now = _json(state(trace, "procedure_application_model"))
    judge = _json(state(trace, "procedure_judge_trace"))
    if isinstance(result, dict) and not isinstance(judge, dict):
        judge = _json(result.get("procedure_judge_trace"))
    if isinstance(pam_now, dict):
        out["pam_guardrails"] = {"pam": pam_now, "judge": judge if isinstance(judge, dict) else None}
    if error := trace.get("pipeline_error"):
        pam = _json(state(trace, "procedure_application_model"))
        if (not isinstance(pam, dict) or not pam.get("decision_paths")) and not view:
            raise ConfigError(error)
        out["pam_trace_warning"] = error
    return out
