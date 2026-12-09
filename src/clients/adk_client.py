"""Call a Google ADK agent over HTTP (create a session, then /run) and return its trace.

Settings come from `connection:` in the agent's agent.yaml.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from src.core import tls
from src.core.exceptions import AgentCallError
from src.utils.adk_trace import final_text


def call_agent(connection: dict[str, Any], message: str) -> dict[str, Any]:
    """Use a configured session or create one, send a message, and return its trace.
    Retries 5xx and network errors; raises AgentCallError at once on a 4xx."""
    base = str(connection["base_url"]).rstrip("/") + str(connection.get("base_path") or "")
    app = connection["app_name"]
    user = connection.get("user_id") or "eval_user"
    retries = int(connection.get("retries", 1))
    client_args = _client_args(connection)

    last_error: Exception | str | None = None
    for attempt in range(retries + 1):
        start = time.perf_counter()
        try:
            with httpx.Client(**client_args) as http:
                session_id = connection.get("session_id")
                if not session_id:
                    session = http.post(f"{base}/apps/{app}/users/{user}/sessions", json={})
                    session.raise_for_status()
                    session_id = session.json()["id"]
                run = http.post(f"{base}/run", json={
                    "app_name": app,
                    "user_id": user,
                    "session_id": session_id,
                    connection.get("message_key", "new_message"): {
                        "role": "user", "parts": [{"text": message}],
                    },
                    # Extra request fields the agent reads, e.g. custom_metadata (agent.yaml run_fields).
                    **(connection.get("run_fields") or {}),
                })
                run.raise_for_status()
                events = run.json()
            return {
                "agentOutput": final_text(events),
                "sessionId": session_id,
                "latency_ms": round((time.perf_counter() - start) * 1000, 1),
                "raw_events": events,
            }
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise AgentCallError(f"{app}: HTTP {exc.response.status_code} {exc.response.text[:300]}") from exc
            last_error = f"HTTP {exc.response.status_code} {exc.response.text[:1000]}"
        except (httpx.TransportError, KeyError, ValueError) as exc:
            # Network trouble, or a reply without a session id / not JSON: worth another try.
            last_error = exc
        if attempt < retries:
            time.sleep(2)
    raise AgentCallError(f"{app}: failed after {retries + 1} attempt(s): {last_error}")


def get_session(connection: dict[str, Any], session_id: str) -> dict[str, Any]:
    """Read a whole session (state and every event) with ADK's GET session endpoint."""
    base = str(connection["base_url"]).rstrip("/") + str(connection.get("base_path") or "")
    user = connection.get("user_id") or "eval_user"
    try:
        with httpx.Client(**_client_args(connection)) as http:
            response = http.get(f"{base}/apps/{connection['app_name']}/users/{user}/sessions/{session_id}")
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AgentCallError(f"{connection['app_name']}: could not read session {session_id}") from exc


def _client_args(connection: dict[str, Any]) -> dict[str, Any]:
    return {
        "timeout": float(connection.get("timeout_s", 120)),
        "verify": tls.httpx_verify(connection.get("verify_tls", True)),
        "headers": _headers(connection.get("headers") or {}),
    }


def _headers(headers: dict[str, Any]) -> dict[str, str]:
    """Return extra headers from agent.yaml; raises AgentCallError if any is empty (env variable missing)."""
    empty = [k for k, v in headers.items() if not str(v or "").strip()]
    if empty:
        raise AgentCallError(f"Header(s) {empty} are empty — set the matching variable in env/.env")
    return {str(k): str(v) for k, v in headers.items()}
