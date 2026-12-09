"""Run the Complaints Workflow end to end, answering as the complaint manager would.

One test case = one Complaints Workflow session, the same messages the UI sends:
  1. the complaint reference         -> Fact Find, Analysis, Resolution Agent case run (questions)
  2. resolution-answers              -> answers to the questions the UI would show
  3. accept-suggested-decision       -> accept the decision, with the colleague extension
  4. confirm-customer-communications -> generate the letter and email
Then the whole session is read back, so the trace holds every agent's state and events.

The Resolution Agent's questions can change between runs (they come from the procedure it reads).
Each shown question is answered, in this order, from:
  1. input.e2e.answers, by the question's key
  2. question_aliases.yaml: the key is a known variant of an answer's key
  3. an LLM, when input.e2e.llm_fallback is true: it picks from the question's own options using
     input.e2e.facts (the scenario in plain English). Flagged in the trace, never silent.
Otherwise the run stops with UNANSWERABLE_QUESTION. Every question not answered by its own key is
listed in trace.e2e_unknown_questions (question drift).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import yaml

from src.clients.adk_client import call_agent as call_adk
from src.clients.adk_client import get_session
from src.core.exceptions import AgentCallError

ANSWERS = "resolution-answers"
ACCEPT = "accept-suggested-decision"
CONFIRM = "confirm-customer-communications"
ALIASES_FILE = Path(__file__).parent / "question_aliases.yaml"


def run(settings: dict[str, Any], reference: str, e2e: dict[str, Any]) -> dict[str, Any]:
    trace: dict[str, Any] = {"complaint_reference": reference, "e2e_steps": [], "raw_events": []}
    step = "complaint_reference"
    try:
        first = call_adk(settings, reference)
        session = dict(settings, session_id=first["sessionId"])
        trace["sessionId"] = first["sessionId"]
        _record(trace, step, first)

        step = ANSWERS
        questions = (_state(session).get("resolution_request") or {}).get("questions") or []
        if questions:
            answerer = Answerer(e2e)
            values, missing = answer_questions(questions, answerer)
            trace["e2e_questions"] = answerer.log
            trace["e2e_unknown_questions"] = [q["key"] for q in answerer.log if q["answered_by"] != "test case"]
            trace["e2e_answers_sent"] = values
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


# --- Answering the questions ------------------------------------------------------------------------

class Answerer:
    """Finds the answer to one question: test case key, then alias, then (if allowed) the LLM."""

    def __init__(self, e2e: dict[str, Any], aliases: dict[str, list[str]] | None = None, llm: Any = None) -> None:
        self.answers = e2e.get("answers") or {}
        self.facts = e2e.get("facts") or ""
        self.use_llm = bool(e2e.get("llm_fallback"))
        self.aliases = load_aliases() if aliases is None else aliases
        self.llm = llm
        self.log: list[dict[str, Any]] = []

    def answer(self, question: dict[str, Any], given: dict[str, Any]) -> tuple[bool, Any]:
        key = question.get("key")
        if key in self.answers:
            return self._found(question, self.answers[key], "test case")
        for canonical, variants in self.aliases.items():
            if key in variants and canonical in self.answers:
                return self._found(question, self.answers[canonical], f"alias of {canonical}")
        if self.use_llm and self.facts:
            value = llm_answer(question, self.facts, given, self.llm)
            if value is not None:
                return self._found(question, value, "llm")
        self.log.append({"key": key, "label": question.get("label"), "answered_by": "missing", "value": None})
        return False, None

    def _found(self, question: dict[str, Any], value: Any, source: str) -> tuple[bool, Any]:
        self.log.append({"key": question.get("key"), "label": question.get("label"),
                         "answered_by": source, "value": value})
        return True, value


def answer_questions(questions: list[dict[str, Any]], answerer: Answerer) -> tuple[dict[str, Any], list[str]]:
    """Answer the questions the UI would show, in order. Returns (values to send, required keys left unanswered)."""
    given: dict[str, Any] = {}
    values: dict[str, Any] = {}
    missing: list[str] = []
    for question in questions:
        key = question.get("key")
        if question.get("type") == "form_submit" or not visible(question.get("appears_when"), given):
            continue
        found, value = answerer.answer(question, given)
        if found:
            given[key] = value
            values[key] = ui_value(question, value)
        elif question.get("required"):
            missing.append(key)
    return values, missing


def load_aliases() -> dict[str, list[str]]:
    data = yaml.safe_load(ALIASES_FILE.read_text()) if ALIASES_FILE.is_file() else None
    return {str(k): list(v or []) for k, v in (data or {}).items()}


def llm_answer(question: dict[str, Any], facts: str, given: dict[str, Any], llm: Any = None) -> Any:
    """Ask the judge LLM to answer one question from the scenario facts. None when it can't, or picks
    something the question doesn't allow."""
    options = question.get("values") or {}
    prompt = (
        "You are a bank complaint manager answering one question about a complaint case.\n"
        f"Case facts: {facts}\n"
        f"Answers given so far: {json.dumps(given)}\n"
        f"Question: {question.get('label')}\n"
        f"Help: {question.get('help') or ''}\n"
        + (f"Choose exactly one of these options: {list(options)}\n" if options
           else f"Answer type: {question.get('type')} (a number)\n")
        + 'Reply with JSON only: {"answer": <option or number>, "reason": "<one sentence>"}. '
          'If the facts do not tell you, reply {"answer": null}.')
    try:
        if llm is None:
            from src.clients.cortex_client import deepeval_llm
            llm = deepeval_llm()
        reply = llm.generate(prompt)
        reply = reply[0] if isinstance(reply, tuple) else reply
        text = str(reply).strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        picked = json.loads(text).get("answer")
    except Exception:  # noqa: BLE001  - any failure means "no answer", and the run stops as unanswerable
        return None
    if picked is None:
        return None
    if options:
        return options.get(picked) if picked in options else None
    return picked if isinstance(picked, (int, float)) and not isinstance(picked, bool) else None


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


# --- The trace ---------------------------------------------------------------------------------------

def summary(state: dict[str, Any]) -> dict[str, Any]:
    """The headline result, shown as agentOutput."""
    result = state.get("resolution_agent_result") or {}
    fulfilment = state.get("fulfilment") or {}
    return {
        "route": result.get("route"),
        "outcome": (result.get("decision") or {}).get("outcome"),
        "pwal_amount": (state.get("resolution_submission") or {}).get("pwal_amount"),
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
