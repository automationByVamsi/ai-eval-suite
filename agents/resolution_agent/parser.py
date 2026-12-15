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
    if view:                                     # deterministic checks (checks.yaml, group binding)
        from agents.resolution_agent.binding_check import questions, reliability
        out["binding_citation_problems"] = [f"{r['slot']}: {r['reason']}" for r in reliability(
            {"answer": view}, 1.0)[3].get("rows", []) if r.get("status") == "fail"]
        out["confirmed_values_asked"] = [r["slot"] for r in questions({"answer": view}, 1.0)[3].get("rows", [])]
    if text := _answer(result, view):
        out["answer"] = text                     # what the colleague is shown, for the case's "Agent answer" card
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


ROUTES = {"request_information": "Asks the colleague before deciding", "complete": "Decision made",
          "drop_to_bau": "Drop to BAU", "rejected": "Rejected by the colleague"}


def _answer(result, view) -> str:
    """The agent's output in plain words: where it stopped, its decision, what it confirmed and what it asks."""
    if not isinstance(result, dict):
        return ""
    lines = []
    route = result.get("route")
    if route:
        lines.append(f"**Outcome of this run:** {ROUTES.get(route, str(route).replace('_', ' '))}")
    decision = result.get("decision") if isinstance(result.get("decision"), dict) else {}
    if decision.get("summary"):
        lines.append(f"**Decision:** {decision['summary']}")
    if view:
        confirmed = [b for b in view["bindings"] if isinstance(b, dict) and b.get("status") == "confirmed"]
        if confirmed:
            lines.append("**Confirmed from the case data (not asked):**")
            lines += [f"- {str(b.get('slot_id')).replace('_', ' ')}: {b.get('value')}" for b in confirmed]
    questions = [q for q in result.get("questions") or [] if isinstance(q, dict) and q.get("label")]
    if questions:
        lines.append("**Asked to the colleague:**")
        lines += [f"- {q['label']}" for q in questions]
    return "\n".join(lines)
