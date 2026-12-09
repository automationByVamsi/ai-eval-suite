"""Complaints Workflow end to end: answering like the UI, question drift, and reading the letter and email."""

import base64
import json
from email.message import EmailMessage

from agents.complaints_workflow import e2e, parser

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


def answerer(e2e_input, aliases=None, llm=None):
    return e2e.Answerer(e2e_input, aliases=aliases or {}, llm=llm)


def test_answers_only_shown_questions_in_ui_format():
    values, missing = e2e.answer_questions(QUESTIONS, answerer({"answers": ANSWERS}))
    assert missing == []
    assert values == {"third_party_complaint": "false", "debit_card_decline_code": 58,
                      "sufficient_funds_at_time_of_decline": "false", "pwal_amount": "25"}
    # Same text the UI sent in session 070ee6de.
    assert e2e.ui_message("resolution-answers", {"pwal_amount": "25"}) == \
        '{"key":"resolution-answers","values":{"pwal_amount":"25"}}'


def test_reports_required_question_without_answer():
    _, missing = e2e.answer_questions(QUESTIONS, answerer({"answers": {"third_party_complaint": False}}))
    assert missing == ["debit_card_decline_code"]


def test_renamed_question_is_answered_through_an_alias_and_flagged():
    renamed = [dict(QUESTIONS[0], key="raised_by_third_party")]
    a = answerer({"answers": {"third_party_complaint": False}},
                 aliases={"third_party_complaint": ["raised_by_third_party"]})
    values, missing = e2e.answer_questions(renamed, a)
    assert values == {"raised_by_third_party": "false"} and missing == []
    assert a.log[0]["answered_by"] == "alias of third_party_complaint"


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.reply


def test_new_question_is_answered_by_the_llm_from_the_facts_only_when_allowed():
    new = [{"key": "customer_retried", "label": "Did the customer retry?", "type": "selector",
            "values": YES_NO, "required": True}]
    llm = FakeLLM('{"answer": "No", "reason": "she made other arrangements"}')
    a = answerer({"answers": {}, "facts": "She made other arrangements.", "llm_fallback": True}, llm=llm)
    values, missing = e2e.answer_questions(new, a)
    assert values == {"customer_retried": "false"} and missing == []
    assert a.log[0]["answered_by"] == "llm"
    assert "She made other arrangements." in llm.prompts[0]

    off = answerer({"answers": {}, "facts": "She made other arrangements."}, llm=llm)
    assert e2e.answer_questions(new, off)[1] == ["customer_retried"]


def test_llm_answer_outside_the_options_is_rejected():
    question = {"key": "q", "label": "?", "type": "selector", "values": YES_NO}
    assert e2e.llm_answer(question, "facts", {}, FakeLLM('{"answer": "Maybe"}')) is None
    assert e2e.llm_answer(question, "facts", {}, FakeLLM("not json")) is None
    number = {"key": "code", "label": "Decline code?", "type": "number_input"}
    assert e2e.llm_answer(number, "code 58", {}, FakeLLM('{"answer": 58}')) == 58


def test_runs_every_step_on_one_session(monkeypatch):
    sent = []

    def fake_call(settings, message):
        sent.append((settings.get("session_id"), message))
        return {"sessionId": "s1", "latency_ms": 1.0, "raw_events": []}

    state = {"resolution_request": {"questions": QUESTIONS},
             "resolution_agent_result": {"route": "complete", "decision": {"outcome": "not_upheld"}},
             "fulfilment": {"stage": "completed", "frl": {"base64": "JVBER"}, "email": {"stage": "completed"}}}
    monkeypatch.setattr(e2e, "call_adk", fake_call)
    monkeypatch.setattr(e2e, "get_session", lambda settings, sid: {"state": state, "events": [{"id": "e1"}]})
    monkeypatch.setattr(e2e, "load_aliases", lambda: {})

    trace = e2e.run({"app_name": "cw"}, "NC1", {"answers": ANSWERS, "colleague_extension": "1580999"})

    assert "pipeline_error" not in trace
    assert sent[0] == (None, "NC1")
    assert [s for s, _ in sent[1:]] == ["s1", "s1", "s1"]
    assert [json.loads(m)["key"] for _, m in sent[1:]] == [e2e.ANSWERS, e2e.ACCEPT, e2e.CONFIRM]
    assert json.loads(sent[2][1])["values"]["colleague-extension"] == "1580999"
    assert trace["e2e_unknown_questions"] == []
    assert json.loads(trace["agentOutput"])["outcome"] == "not_upheld"
    assert trace["raw_events"] == [{"id": "e1"}]


def test_stops_before_answering_when_a_question_has_no_answer(monkeypatch):
    sent = []
    monkeypatch.setattr(e2e, "call_adk", lambda s, m: sent.append(m) or {"sessionId": "s1", "raw_events": []})
    monkeypatch.setattr(e2e, "get_session", lambda s, sid: {"state": {"resolution_request": {"questions": QUESTIONS}}})
    monkeypatch.setattr(e2e, "load_aliases", lambda: {})

    trace = e2e.run({"app_name": "cw"}, "NC1", {"answers": {"third_party_complaint": False}})

    assert trace["pipeline_error"].startswith("UNANSWERABLE_QUESTION")
    assert trace["e2e_unknown_questions"] == ["debit_card_decline_code"]
    assert sent == ["NC1"]


def test_summary_shows_why_fulfilment_failed():
    state = {"fulfilment": {"stage": "failed", "frl": None,
                            "error_details": "Traceback ...\nValueError: name was not sent\n"}}
    result = e2e.summary(state)
    assert result["fulfilment_stage"] == "failed"
    assert result["fulfilment_error"] == "ValueError: name was not sent"
    assert result["letter_generated"] is False


def test_parser_reads_the_email_and_builds_the_decision_text():
    mail = EmailMessage()
    mail["Subject"] = "Your Complaint - reference NC1"
    mail.set_content("<html><style>p{}</style><p>Hi Miss Fowler</p><p>We&rsquo;ve reviewed it</p></html>", subtype="html")
    state = {
        "fulfilment": {"email": {"base64": base64.b64encode(mail.as_bytes()).decode()}},
        "resolution_agent_result": {"decision": {"outcome_label": "Not upheld"}},
        "case_adjudication_model": {"path_evaluations": [
            {"path_id": "p1", "status": "ruled_out", "checks": [{"statement": "not this"}]},
            {"path_id": "p2", "status": "supported", "checks": [{"statement": "Insufficient funds"}]}]},
        "resolution_envelope": {"case_decision_info": {"rationale": "Declined correctly."}},
    }
    fields = parser.parse({"raw_events": [{"actions": {"stateDelta": state}}]}, {})
    assert fields["email_text"] == "Subject: Your Complaint - reference NC1\nHi Miss Fowler\nWe’ve reviewed it"
    assert fields["decision_explanation"] == ("Outcome: Not upheld\nRationale: Declined correctly.\n"
                                              "Rule path taken (p2):\n- Insufficient funds")
    assert fields["letter_text"] is None and fields["letter_read_error"] is None
