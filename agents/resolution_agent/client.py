"""Run the Complaints Workflow and send its handoff to the Resolution Agent."""

from __future__ import annotations

import json
from typing import Any

import httpx

from src.clients.adk_client import call_agent as call_adk
from src.core.exceptions import AgentCallError
from src.utils.adk_trace import state


def call_agent(settings: dict[str, Any], message: str) -> dict[str, Any]:
    workflow_settings = dict(settings["complaints_workflow"])
    if not settings.get("base_url"):
        raise AgentCallError("Set RESOLUTION_AGENT_BASE_URL in env/.env.resolution_agent")
    if not workflow_settings.get("base_url"):
        workflow_settings["base_url"] = settings["base_url"]
        workflow_settings["base_path"] = workflow_settings.get("base_path") or settings.get("base_path")

    if message == "REPLACE_WITH_TEST_COMPLAINT_REFERENCE":
        raise AgentCallError("Set input.complaint_reference in the sanity test case before running")

    try:
        workflow = call_adk(workflow_settings, message)
    except AgentCallError as exc:
        raise AgentCallError(_request_error("Complaints Workflow", exc)) from None
    trace = {"complaints_workflow": workflow, "raw_events": []}
    handoff = state(workflow, "resolution_input")
    keys = ("source", "case_id", "records", "analysis")
    if not isinstance(handoff, dict) or any(key not in handoff for key in keys):
        return {**trace, "pipeline_error": "Complaints Workflow returned an incomplete resolution_input"}

    payload = {"schema_version": 1, **{key: handoff[key] for key in keys}}
    try:
        resolution = call_adk(settings, json.dumps(payload, ensure_ascii=False))
    except AgentCallError as exc:
        return {**trace, "pipeline_error": _request_error("Resolution Agent", exc)}

    trace.update(resolution)
    result = state(resolution, "resolution_agent_result")
    if not isinstance(result, dict) or not result:
        trace["pipeline_error"] = "Resolution Agent response is missing resolution_agent_result"
    elif result.get("error"):
        trace["pipeline_error"] = "Resolution Agent returned an error in resolution_agent_result"
    else:
        trace["agentOutput"] = json.dumps(result, ensure_ascii=False)
    return trace


def _request_error(agent: str, exc: AgentCallError) -> str:
    # HTTP error bodies can contain complaint data.
    cause = exc.__cause__
    if isinstance(cause, httpx.HTTPStatusError):
        return f"{agent} ADK request failed (HTTP {cause.response.status_code})"
    return f"{agent} ADK request failed"
