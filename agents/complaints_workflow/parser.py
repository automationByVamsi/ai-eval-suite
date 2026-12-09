"""Complaints Workflow: decode the letter and email, and build judge inputs that combine several values.

Every value comes from the session trace (state = every stateDelta merged, latest wins). No API calls.
"""

from __future__ import annotations

import base64
import email
import html
import json
import re
from email import policy
from io import BytesIO
from typing import Any


def parse(trace: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    state = merged_state(trace)
    fulfilment = state.get("fulfilment") or {}
    envelope = state.get("resolution_envelope") or {}
    pdf = (fulfilment.get("frl") or {}).get("base64")
    letter = pdf_text(pdf)
    return {
        "letter_text": letter,
        "letter_read_error": "the letter PDF can't be read: install pypdf (uv add pypdf)"
                             if pdf and not _has_pypdf() else None,
        "email_text": email_text((fulfilment.get("email") or {}).get("base64")),
        "decision_explanation": decision_explanation(state),
        "case_facts": case_facts(state, envelope),
        "journey_story": journey_story(state, letter),
    }


def merged_state(trace: dict[str, Any]) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for event in trace.get("raw_events") or []:
        state.update((event.get("actions") or {}).get("stateDelta") or {})
    return state


def decision_explanation(state: dict[str, Any]) -> str | None:
    """The decision, the rationale, and the rule path the Resolution Agent followed, as one text."""
    result = state.get("resolution_agent_result") or {}
    outcome = (result.get("decision") or {}).get("outcome_label")
    if not outcome:
        return None
    rationale = ((state.get("resolution_envelope") or {}).get("case_decision_info") or {}).get("rationale")
    paths = (state.get("case_adjudication_model") or {}).get("path_evaluations") or []
    taken = [p for p in paths if p.get("status") == "supported"]
    lines = [f"Outcome: {outcome}"]
    if rationale:
        lines.append(f"Rationale: {rationale}")
    for path in taken:
        lines.append(f"Rule path taken ({path.get('path_id')}):")
        lines += [f"- {c.get('statement')}" for c in path.get("checks") or []]
    return "\n".join(lines)


def case_facts(state: dict[str, Any], envelope: dict[str, Any]) -> list[str]:
    """What the letter may rely on: the complaint, the colleague's answers, the decision, the customer."""
    complaint = (state.get("normalised_complaint") or {}).get("complaint_verbatim")
    facts = [
        f"Complaint (customer's words): {complaint}" if complaint else None,
        _labelled("Complaint summary", state.get("complaint_summary")),
        _labelled("Complaint manager's answers to the case questions", state.get("resolution_submission")),
        decision_explanation(state),
        _labelled("Case and customer details", envelope.get("case_info")),
        _labelled("Customer", envelope.get("customer_info")),
        _labelled("Decision details", envelope.get("case_decision_info")),
        _labelled("Analysis of the customer's transactions",
                  (state.get("predictive_reasoning_result") or {}).get("summary")),
    ]
    return [f for f in facts if f]


def journey_story(state: dict[str, Any], letter: str | None) -> str | None:
    """What each stage produced for this complaint, in order, for the whole-journey judge."""
    cards = [c.get("layer_1_insight_card") or {} for c in state.get("all_cards") or []]
    sections = [
        _labelled("1. Complaint summary (Fact Find)", state.get("complaint_summary")),
        _labelled("2. Transaction analysis (Analysis Agent)", [
            f"Match status: {state.get('complaint_match_status')}",
            str((state.get("predictive_reasoning_result") or {}).get("summary") or ""),
            *[str(c["why_unusual"]) for c in cards if c.get("why_unusual")]]),
        _labelled("3. Complaint manager's answers", state.get("resolution_submission")),
        _labelled("4. Decision (Resolution Agent)", decision_explanation(state)),
        _labelled("5. Letter to the customer (Fulfilment)", letter),
    ]
    present = [s for s in sections if s]
    return "\n\n".join(present) if len(present) >= 3 else None


def pdf_text(b64: str | None) -> str | None:
    """Text of a base64 PDF (needs pypdf). None when there is no PDF or pypdf is missing."""
    if not b64:
        return None
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    reader = PdfReader(BytesIO(base64.b64decode(b64)))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return _tidy(text) or None


def email_text(b64: str | None) -> str | None:
    """Subject and body text of a base64 .eml file."""
    if not b64:
        return None
    message = email.message_from_bytes(base64.b64decode(b64), policy=policy.default)
    body = message.get_body(preferencelist=("plain", "html"))
    content = body.get_content() if body else ""
    if body is not None and body.get_content_type() == "text/html":
        content = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", content)
        content = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", content)
        content = html.unescape(re.sub(r"<[^>]+>", " ", content))
    return _tidy(f"Subject: {message['Subject']}\n{content}") or None


def _has_pypdf() -> bool:
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def _labelled(label: str, value: Any) -> str | None:
    if value in (None, "", [], {}):
        return None
    text = "\n".join(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) \
        else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return f"{label}: {text}"


def _tidy(text: str) -> str:
    lines = (" ".join(line.replace("\xa0", " ").split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line).strip()
