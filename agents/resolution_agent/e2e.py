"""Run the Complaints Workflow end to end, answering as the complaint manager would.

One test case = one Complaints Workflow session, the same messages the UI sends:
  1. the complaint reference         -> Fact Find, Analysis, Resolution Agent case run (questions)
  2. resolution-answers              -> the test case's answers to the questions shown
  3. accept-suggested-decision       -> accept the decision, with the colleague extension
  4. confirm-customer-communications -> generate the letter and email
Then the whole session is read back, so the trace holds every agent's state and events.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from src.clients.adk_client import call_agent as call_adk
from src.clients.adk_client import get_session
from src.core.exceptions import AgentCallError

ANSWERS = "resolution-answers"
ACCEPT = "accept-suggested-decision"
CONFIRM = "confirm-customer-communications"


def run(settings: dict[str, Any], reference: str, e2e: dict[str, Any]) -> dict[str, Any]:
    trace: dict[str, Any] = {"complaint_reference": reference, "e2e_steps": [], "raw_events": []}
    answers = e2e.get("answers") or {}
    step = "complaint_reference"
    try:
        first = call_adk(settings, reference)
        session = dict(settings, session_id=first["sessionId"])
        trace["sessionId"] = first["sessionId"]
        _record(trace, step, first)

        step = ANSWERS
        questions = (_state(session).get("resolution_request") or {}).get("questions") or []
        if questions:
            values, missing = answer_questions(questions, answers)
            trace["e2e_answers_sent"] = values
            trace["e2e_unused_answers"] = sorted(set(answers) - set(values))
            if missing:
                trace["pipeline_error"] = f"UNANSWERABLE_QUESTION: add {missing} to input.e2e.answers"
                return _finish(trace, session)
            _record(trace, step, call_adk(session, ui_message(ANSWERS, values)))

        if e2e.get("accept_decision", True):
            step = ACCEPT
            values = {"colleague-extension": str(e2e.get("colleague_extension", "")),
                      "confirm-suggested-decision": True}
            _record(trace, step, call_adk(session, ui_message(ACCEPT, values)))

        if e2e.get("confirm_communications", True):
            step = CONFIRM
            values = {"confirm-customer-communication": True}
            _record(trace, step, call_adk(session, ui_message(CONFIRM, values)))
    except AgentCallError as exc:
        trace["pipeline_error"] = _error(step, exc)
        if "sessionId" not in trace:
            return trace
    return _finish(trace, dict(settings, session_id=trace["sessionId"]))


def answer_questions(questions: list[dict[str, Any]], answers: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Answer the questions the UI would show, in order. Returns (values to send, required keys with no answer)."""
    given: dict[str, Any] = {}
    values: dict[str, Any] = {}
    missing: list[str] = []
    for question in questions:
        key = question.get("key")
        if question.get("type") == "form_submit" or not visible(question.get("appears_when"), given):
            continue
        if key in answers:
            given[key] = answers[key]
            values[key] = ui_value(question, answers[key])
        elif question.get("required"):
            missing.append(key)
    return values, missing


def visible(rule: dict[str, Any] | None, given: dict[str, Any]) -> bool:
    """A question shows when its appears_when rule holds for the answers given so far."""
    if not rule:
        return True
    if "any_of" in rule:
        return any(_holds(c, given) for c in rule["any_of"])
    return all(_holds(c, given) for c in rule.get("all_of", [rule]))


def _holds(condition: dict[str, Any], given: dict[str, Any]) -> bool:
    parent = condition.get("parent")
    if parent not in given:
        return False
    operator, expected = condition.get("operator", "equals"), condition.get("value")
    if operator == "equals":
        return given[parent] == expected
    if operator == "in":
        return given[parent] in expected
    raise AgentCallError(f"Unknown appears_when operator {operator!r} on {parent}")


def ui_value(question: dict[str, Any], value: Any) -> Any:
    """Format a value as the UI sends it: yes/no as "true"/"false", money as text, numbers as numbers."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if question.get("type") == "monetary_input":
        return str(value)
    return value


def ui_message(key: str, values: dict[str, Any]) -> str:
    return json.dumps({"key": key, "values": values}, separators=(",", ":"), ensure_ascii=False)


def summary(state: dict[str, Any]) -> dict[str, Any]:
    """The headline result, shown as agentOutput."""
    result = state.get("resolution_agent_result") or {}
    fulfilment = state.get("fulfilment") or {}
    return {
        "route": result.get("route"),
        "outcome": (result.get("decision") or {}).get("outcome"),
        "pwal_amount": (state.get("resolution_submission") or {}).get("pwal_amount"),
        "fulfilment_status": (state.get("fulfilment_envelope") or {}).get("fulfilment_status"),
        "fulfilment_stage": fulfilment.get("stage"),
        "fulfilment_error": _last_line(fulfilment.get("error_details")),
        "letter_generated": bool((fulfilment.get("frl") or {}).get("base64")),
        "email_stage": (fulfilment.get("email") or {}).get("stage"),
    }


def _last_line(text: Any) -> str | None:
    lines = [line for line in str(text or "").splitlines() if line.strip()]
    return lines[-1].strip() if lines else None


def _state(session: dict[str, Any]) -> dict[str, Any]:
    return get_session(session, session["session_id"]).get("state") or {}


def _record(trace: dict[str, Any], step: str, response: dict[str, Any]) -> None:
    trace["e2e_steps"].append({"step": step, "latency_ms": response.get("latency_ms"),
                               "events": len(response.get("raw_events") or [])})


def _finish(trace: dict[str, Any], session: dict[str, Any]) -> dict[str, Any]:
    """Read the whole session back: its events carry every agent's state changes."""
    try:
        full = get_session(session, session["session_id"])
    except AgentCallError as exc:
        trace.setdefault("pipeline_error", _error("read session", exc))
        return trace
    trace["raw_events"] = full.get("events") or []
    trace["agentOutput"] = json.dumps(summary(full.get("state") or {}), ensure_ascii=False)
    return trace


def _error(step: str, exc: AgentCallError) -> str:
    # HTTP error bodies can contain complaint data, so keep only the status code.
    cause = exc.__cause__
    code = f" (HTTP {cause.response.status_code})" if isinstance(cause, httpx.HTTPStatusError) else ""
    return f"Complaints Workflow step '{step}' failed{code}"
