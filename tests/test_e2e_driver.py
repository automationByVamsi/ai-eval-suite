"""The end-to-end driver answers like the UI: same questions shown, same message format, one session."""

import json

from agents.resolution_agent import e2e

YES_NO = {"No": False, "Yes": True}
QUESTIONS = [
    {"key": "third_party_complaint", "type": "selector", "values": YES_NO, "required": True},
    {"key": "debit_card_decline_code", "type": "number_input", "required": True,
     "appears_when": {"value": False, "parent": "third_party_complaint", "operator": "equals"}},
    {"key": "sufficient_funds_at_time_of_decline", "type": "selector", "values": YES_NO, "required": True,
     "appears_when": {"all_of": [{"value": False, "parent": "third_party_complaint", "operator": "equals"},
                                 {"value": [58, 59], "parent": "debit_card_decline_code", "operator": "in"}]}},
    {"key": "decline_reason_cpa_block", "type": "selector", "values": YES_NO, "required": True,
     "appears_when": {"value": True, "parent": "sufficient_funds_at_time_of_decline", "operator": "equals"}},
    {"key": "pwal_amount", "type": "monetary_input", "required": True,
     "appears_when": {"value": False, "parent": "sufficient_funds_at_time_of_decline", "operator": "equals"}},
    {"key": "fulfilment_input", "type": "form_submit", "inputs": []},
]
ANSWERS = {"third_party_complaint": False, "debit_card_decline_code": 58,
           "sufficient_funds_at_time_of_decline": False, "decline_reason_cpa_block": False, "pwal_amount": 25}


def test_answers_only_shown_questions_in_ui_format():
    values, missing = e2e.answer_questions(QUESTIONS, ANSWERS)
    assert missing == []
    assert values == {"third_party_complaint": "false", "debit_card_decline_code": 58,
                      "sufficient_funds_at_time_of_decline": "false", "pwal_amount": "25"}
    # Same text the UI sent in session 070ee6de.
    assert e2e.ui_message("resolution-answers", {"pwal_amount": "25"}) == \
        '{"key":"resolution-answers","values":{"pwal_amount":"25"}}'


def test_reports_required_question_without_answer():
    _, missing = e2e.answer_questions(QUESTIONS, {"third_party_complaint": False})
    assert missing == ["debit_card_decline_code"]


def test_runs_every_step_on_one_session(monkeypatch):
    sent = []

    def fake_call(settings, message):
        sent.append((settings.get("session_id"), message))
        return {"sessionId": "s1", "latency_ms": 1.0, "raw_events": []}

    state = {"resolution_request": {"questions": QUESTIONS},
             "resolution_agent_result": {"route": "complete", "decision": {"outcome": "not_upheld"}},
             "fulfilment": {"frl": {"base64": "JVBER"}, "email": {"stage": "completed"}}}
    monkeypatch.setattr(e2e, "call_adk", fake_call)
    monkeypatch.setattr(e2e, "get_session", lambda settings, sid: {"state": state, "events": [{"id": "e1"}]})

    trace = e2e.run({"app_name": "cw"}, "NC1", {"answers": ANSWERS, "colleague_extension": "1580999"})

    assert "pipeline_error" not in trace
    assert sent[0] == (None, "NC1")
    assert [s for s, _ in sent[1:]] == ["s1", "s1", "s1"]
    assert [json.loads(m)["key"] for _, m in sent[1:]] == [e2e.ANSWERS, e2e.ACCEPT, e2e.CONFIRM]
    assert json.loads(sent[2][1])["values"]["colleague-extension"] == "1580999"
    assert trace["e2e_unused_answers"] == ["decline_reason_cpa_block"]
    assert json.loads(trace["agentOutput"])["outcome"] == "not_upheld"
    assert trace["raw_events"] == [{"id": "e1"}]


def test_stops_before_answering_when_a_question_has_no_answer(monkeypatch):
    sent = []
    monkeypatch.setattr(e2e, "call_adk", lambda s, m: sent.append(m) or {"sessionId": "s1", "raw_events": []})
    monkeypatch.setattr(e2e, "get_session", lambda s, sid: {"state": {"resolution_request": {"questions": QUESTIONS}}})

    trace = e2e.run({"app_name": "cw"}, "NC1", {"answers": {"third_party_complaint": False}})

    assert trace["pipeline_error"].startswith("UNANSWERABLE_QUESTION")
    assert sent == ["NC1"]


def test_summary_shows_why_fulfilment_failed():
    state = {"fulfilment": {"stage": "failed", "frl": None,
                            "error_details": "Traceback ...\nValueError: name was not sent\n"}}
    result = e2e.summary(state)
    assert result["fulfilment_stage"] == "failed"
    assert result["fulfilment_error"] == "ValueError: name was not sent"
    assert result["letter_generated"] is False
