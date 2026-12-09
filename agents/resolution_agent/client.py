"""Run the Complaints Workflow and send its handoff to the Resolution Agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from agents.resolution_agent import e2e
from src.clients.adk_client import call_agent as call_adk
from src.core.exceptions import AgentCallError
from src.utils.adk_trace import state

HANDOFF_KEYS = ("source", "case_id", "records", "analysis")
WORKFLOW_DIR = Path(__file__).parent / "Complaints Workflow Response"
CASE_INPUT_FOLDER = "Resolution Agent Case Input"


def call_agent(settings: dict[str, Any], message: str) -> dict[str, Any]:
    if not settings.get("base_url"):
        raise AgentCallError("Set RESOLUTION_AGENT_BASE_URL in env/.env.resolution_agent")
    if message.lstrip().startswith("{"):
        data = json.loads(message)
        if "e2e" in data:
            return e2e.run(_workflow_settings(settings), str(data["complaint_reference"]), data["e2e"])
        payload = data.get("resolution_input")
        if not isinstance(payload, dict) or any(
            key not in payload for key in (*HANDOFF_KEYS, "schema_version")
        ):
            raise AgentCallError("input.resolution_input must contain the complete Resolution Agent payload")
        return _run_resolution(settings, payload, {"raw_events": []})

    workflow_settings = _workflow_settings(settings)
    if message == "REPLACE_WITH_TEST_COMPLAINT_REFERENCE":
        raise AgentCallError("Set input.complaint_reference in the sanity test case before running")

    try:
        workflow = call_adk(workflow_settings, message)
    except AgentCallError as exc:
        raise AgentCallError(_request_error("Complaints Workflow", exc)) from None
    trace = {"complaints_workflow": workflow, "complaint_reference": message, "raw_events": []}
    handoff = state(workflow, "resolution_input")
    if not isinstance(handoff, dict) or any(key not in handoff for key in HANDOFF_KEYS):
        return {**trace, "pipeline_error": "Complaints Workflow returned an incomplete resolution_input"}

    payload = {"schema_version": 1, **{key: handoff[key] for key in HANDOFF_KEYS}}
    return _run_resolution(settings, payload, trace)


def _workflow_settings(settings: dict[str, Any]) -> dict[str, Any]:
    workflow_settings = dict(settings["complaints_workflow"])
    if not workflow_settings.get("base_url"):
        workflow_settings["base_url"] = settings["base_url"]
        workflow_settings["base_path"] = workflow_settings.get("base_path") or settings.get("base_path")
    return workflow_settings


def _run_resolution(settings: dict[str, Any], payload: dict[str, Any], trace: dict[str, Any]) -> dict[str, Any]:
    trace["resolution_input"] = payload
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


def split_trace(trace: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep the replay trace focused on the standalone response."""
    primary = dict(trace)
    primary.pop("complaint_reference", None)
    companions = {name: primary.pop(name) for name in ("complaints_workflow", "resolution_input") if name in primary}
    return primary, companions


def save_case_input(trace: dict[str, Any], run_id: str, case_rep: str) -> None:
    save_workflow_response(trace)
    payload = trace.get("resolution_input")
    if "complaints_workflow" not in trace or payload is None:
        return
    case_id = f"{run_id}__{case_rep}"
    folder = Path(__file__).parent / CASE_INPUT_FOLDER
    folder.mkdir(exist_ok=True)
    case = {
        "test_case_id": case_id,
        "input": {"complaint_reference": payload["case_id"], "resolution_input": payload},
    }
    (folder / f"{case_id}.json").write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _request_error(agent: str, exc: AgentCallError) -> str:
    # HTTP error bodies can contain complaint data.
    cause = exc.__cause__
    if isinstance(cause, httpx.HTTPStatusError):
        return f"{agent} ADK request failed (HTTP {cause.response.status_code})"
    return f"{agent} ADK request failed"


def save_workflow_response(trace: dict[str, Any]) -> None:
    """Keep the latest Complaints Workflow response per complaint reference, so it can be read
    without calling the workflow again (e.g. from Bruno). Saved even when the handoff is incomplete."""
    workflow = trace.get("complaints_workflow")
    reference = str(trace.get("complaint_reference") or "").strip()
    if workflow is None or not reference:
        return
    folder = WORKFLOW_DIR
    folder.mkdir(parents=True, exist_ok=True)
    name = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in reference)
    (folder / f"{name}.json").write_text(json.dumps(workflow, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
