"""Call the Complaints Workflow end to end (see e2e.py): one session from complaint reference to letter."""

from __future__ import annotations

import json
from typing import Any

from agents.complaints_workflow import e2e
from src.core.exceptions import AgentCallError


def call_agent(settings: dict[str, Any], message: str) -> dict[str, Any]:
    if not settings.get("base_url"):
        raise AgentCallError("Set COMPLAINTS_WORKFLOW_BASE_URL in env/.env.complaints_workflow")
    data = json.loads(message) if message.lstrip().startswith("{") else {"complaint_reference": message}
    return e2e.run(settings, str(data["complaint_reference"]), data.get("e2e") or {})
