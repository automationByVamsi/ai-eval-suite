"""The evidence binding checks (binding_check.py), their report and the consistency view, on a small case file
shaped like a real RA 0.5.2 case run (E05: a £200.00 decline, code 058, balance £36.48)."""

import copy
import json

import pytest

from agents.resolution_agent import binding_check as bc
from agents.resolution_agent import parser
from src.core.results import ERROR, FAIL, PASS, SKIP, CaseResult, Result
from src.reporting.binding_report import binding_case_html, binding_consistency_html, binding_summary_html, binding_verdict

CASE = {
    "envelope": {
        "presentation": {"text": "My debit card payment of £200.00 to LMK NoteMachine was declined. I believe the bank "
                                 "charged me an incorrect overdraft fee.", "summary": "."},
        "claims": [{"id": "claim:1", "text": "My debit card payment of £200.00 to LMK NoteMachine was declined"}],
        "records": [{"id": "Fact Find Agent: Support needs", "text": "Support needs recorded: Method - Translation Required."},
                    {"id": "Fact Find Agent: Audit query", "text": "0 CARD_FREEZE event(s) recorded."}],
        "gaps": [{"id": "gap:1", "source": "trusted_parties", "reason": "404: not found."}],
        "analysis": {"cards": [{
            "id": "Analysis Agent: Complaint transactions summary", "name": "Complaint transactions summary",
            "insight": {"why_unusual": "These transactions match the complaint.",
                        "applies_to": {"rows": [{"date": "07/09/2026", "time": "02:57", "amount": "£200.00",
                                                 "payment_method": "DEB", "status": "Declined"}]}},
            "evidence": {}}, {
            "id": "Analysis Agent: Declined Payment Reason", "name": "Declined Payment Reason",
            "insight": {"why_unusual": "Declined due to insufficient funds or a blocked CPA.",
                        "applies_to": {"rows": [{"amount": "£200.00", "payment_method": "DEB",
                                                 "root_cause": "This decline may relate to insufficient funds or a blocked CPA."}]}},
            "evidence": {"tables": [{"rows": [
                {"amount": "£200.00", "balance_at_time_of_decline": "£36.48", "decline_code": "058", "complaint_related": "Yes"},
                {"amount": "£112.00", "balance_at_time_of_decline": "£500.00", "decline_code": "059", "complaint_related": "No"}]}]}}]},
    },
    "derived": [
        {"id": "payment:1", "kind": "fact", "text": "A debit card payment to LMK NoteMachine of £200.00 was declined "
                                                    "(decline code 058); the available balance was £36.48.",
         "figures": {"Amount": "£200.00", "Decline code": "058", "Available balance": "£36.48", "Transaction": "e2f6"},
         "sources": [{"refs": ["Analysis Agent: Declined Payment Reason"]}]},
        {"id": "reason:1", "kind": "claim", "text": "This decline may relate to insufficient funds or a blocked CPA."},
    ],
}
PACK = {"predicates": {
    "debit_card_used": {"value_type": "boolean", "description": "A debit card was used"},
    "debit_card_decline_code": {"value_type": "number", "description": "The decline code"},
    "sufficient_funds_at_time_of_decline": {"value_type": "boolean", "description": "Balance greater than the amount"},
    "decline_reason_cpa_block": {"value_type": "boolean", "description": "Declined because of a CPA block"},
    "customer_vulnerable": {"value_type": "boolean", "description": "Customer has a recorded vulnerability"},
    "service_complaint": {"value_type": "boolean", "description": "About the service received"},
    "third_party_complaint": {"value_type": "boolean", "description": "Raised by a third party"},
}}


def b(slot, value, status, *support):
    return {"slot_id": slot, "value": value, "status": status, "support": list(support), "warnings": [], "rationale": "x"}


GOOD = [b("third_party_complaint", "unknown", "gap"),
        b("debit_card_used", "true", "confirmed", "Analysis Agent: Complaint transactions summary"),
        b("debit_card_decline_code", "58", "confirmed", "payment:1"),
        b("sufficient_funds_at_time_of_decline", "false", "confirmed", "payment:1"),
        b("decline_reason_cpa_block", "unknown", "gap"),
        b("service_complaint", "false", "inferred", "presentation"),
        b("customer_vulnerable", "unknown", "gap")]


def view(bindings=GOOD, case=CASE):
    return bc.binding_view(case, {"case_id": "NC10012538", "bindings": bindings}, PACK, {"proposed_predicates": []})


def run(fn, bindings=GOOD, case=CASE):
    return fn({"answer": view(bindings, case)}, 1.0)


@pytest.fixture(autouse=True)
def no_judge(monkeypatch, tmp_path):
    monkeypatch.setenv("EVAL_JUDGES", "0")
    monkeypatch.setattr(bc.paths, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(bc, "ask_llm", None)


def judge_says(monkeypatch, *answers):
    """Turn the judge on with scripted replies (one per call, the last repeats); returns the prompts it got."""
    monkeypatch.setenv("EVAL_JUDGES", "1")
    prompts, replies = [], list(answers)

    def ask(prompt):
        prompts.append(prompt)
        return json.dumps(replies.pop(0) if len(replies) > 1 else replies[0])
    monkeypatch.setattr(bc, "ask_llm", ask)
    return prompts


def with_binding(slot, new):
    return [new if x["slot_id"] == slot else x for x in GOOD]


# --- the case file -------------------------------------------------------------------------------------------

def test_items_get_their_kinds():
    items = view()["items"]
    assert items["presentation"]["kind"] == "claim" and items["claim:1"]["kind"] == "claim"
    assert items["Fact Find Agent: Support needs"]["kind"] == "fact"
    assert items["Analysis Agent: Declined Payment Reason"]["kind"] == "fact"
    assert items["gap:1"]["kind"] == "gap" and items["reason:1"]["kind"] == "claim"
    card = items["Analysis Agent: Declined Payment Reason"]
    assert len(card["rows"]) == 2 and "£36.48" in card["text"] and "£500.00" not in card["text"]


def test_parser_adds_the_view_and_a_line_per_fact():
    trace = {"raw_events": [{"actions": {"stateDelta": {"accepted_case": json.dumps(CASE), "domain_pack": PACK}}},
                            {"actions": {"stateDelta": {"case_adjudication_model": {"case_id": "x", "bindings": GOOD}}}}]}
    out = parser.parse(trace, {})
    assert out["evidence_binding"]["bindings"] == GOOD
    assert "debit_card_decline_code: 58 (confirmed)" in out["binding_facts"]


def test_parser_still_raises_when_the_agent_failed_before_pam_and_binding():
    with pytest.raises(Exception):
        parser.parse({"pipeline_error": "boom", "raw_events": []}, {})


# --- binding_reliability ------------------------------------------------------------------------------------

def test_reliability_passes_a_good_case_run():
    status, score, reason, details = run(bc.reliability)
    assert (status, score) == (PASS, 1.0), reason


@pytest.mark.parametrize("bad, why", [
    (b("service_complaint", "false", "confirmed", "presentation"), "should be inferred"),        # claim -> confirmed
    (b("debit_card_used", "true", "confirmed", "payment:9"), "isn't in the case file"),          # made-up ID
    (b("customer_vulnerable", "unknown", "confirmed", "Fact Find Agent: Support needs"), "should be gap"),
    (b("third_party_complaint", "true", "confirmed", "gap:1"), "should be gap"),                 # gap item cited
    (b("decline_reason_cpa_block", "true", "inferred"), "should be gap"),                        # value, no citation
])
def test_reliability_catches_a_wrong_status_or_citation(bad, why):
    status, _, reason, _ = run(bc.reliability, with_binding(bad["slot_id"], bad))
    assert status == FAIL and why in reason


def test_reliability_skips_colleague_answers():
    rows = run(bc.reliability, [b("pwal_amount", "25", "human_provided", "human:alice")] + GOOD)[3]["rows"]
    assert rows[0]["status"] == SKIP


def test_reliability_errors_without_bindings():
    assert bc.reliability({"answer": None}, 1.0)[0] == ERROR


# --- binding_confirmed: Python on figures ---------------------------------------------------------------------

def test_confirmed_passes_figures_without_a_judge():
    status, score, reason, details = run(bc.confirmed)
    assert (status, score) == (PASS, 1.0), reason
    assert {r["by"] for r in details["rows"]} == {"Python"}


def test_wrong_decline_code_fails():
    status, _, reason, _ = run(bc.confirmed, with_binding("debit_card_decline_code",
                                                         b("debit_card_decline_code", "59", "confirmed", "payment:1")))
    assert status == FAIL and "decline code 58, not 59" in reason


def test_funds_compared_the_wrong_way_fails():
    status, _, reason, _ = run(bc.confirmed, with_binding("sufficient_funds_at_time_of_decline",
                                                         b("sufficient_funds_at_time_of_decline", "true", "confirmed", "payment:1")))
    assert status == FAIL and "not enough money" in reason


def test_funds_from_the_card_rows_use_only_complaint_transactions():
    bad = b("sufficient_funds_at_time_of_decline", "false", "confirmed", "Analysis Agent: Declined Payment Reason")
    assert run(bc.confirmed, with_binding(bad["slot_id"], bad))[0] == PASS      # the £500 row isn't the complaint


def test_equal_balance_counts_as_enough_and_is_raised_with_the_sme():
    case = copy.deepcopy(CASE)
    case["derived"][0]["figures"]["Available balance"] = "£200.00"
    good = b("sufficient_funds_at_time_of_decline", "true", "confirmed", "payment:1")
    status, _, _, details = run(bc.confirmed, with_binding(good["slot_id"], good), case)
    assert status == PASS and "Confirm with the SME" in details["sme"][0]


def test_figure_less_values_wait_for_the_judge_when_judges_are_off():
    vuln = b("customer_vulnerable", "true", "confirmed", "Fact Find Agent: Support needs")
    status, _, reason, details = run(bc.confirmed, with_binding("customer_vulnerable", vuln))
    assert status == PASS and "need the LLM judge" in reason
    assert [r["status"] for r in details["rows"] if r["slot"] == "customer_vulnerable"] == [SKIP]


def test_nothing_confirmed_is_a_skip():
    gaps = [b("third_party_complaint", "unknown", "gap")]
    assert run(bc.confirmed, gaps)[0] == SKIP


def test_duplicate_transaction_is_an_intake_note_and_labels_the_fault():
    case = copy.deepcopy(CASE)
    dup = copy.deepcopy(case["derived"][0])
    dup.update(id="payment:2")
    dup["figures"] = {**dup["figures"], "Decline code": "059"}
    case["derived"].append(dup)
    bad = b("debit_card_decline_code", "58", "confirmed", "payment:2")
    status, _, _, details = run(bc.confirmed, with_binding(bad["slot_id"], bad), case)
    assert status == FAIL and details["intake_notes"]
    assert next(r for r in details["rows"] if r["slot"] == "debit_card_decline_code")["fault"] == "Intake"


# --- binding_confirmed: the blind judge -----------------------------------------------------------------------

VULN = b("customer_vulnerable", "true", "confirmed", "Fact Find Agent: Support needs")


def test_the_judge_is_blind_to_the_agents_answer(monkeypatch):
    prompts = judge_says(monkeypatch, {"basis": "not_stated", "value": "unknown", "item_id": "", "quote": ""})
    run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert len(prompts) == 1 and "Translation Required" in prompts[0]
    assert '"true"' not in prompts[0].split("Case items:")[1].split("Answer with")[0]   # no value in the evidence
    assert "rationale" not in prompts[0].lower() and "confirmed" not in prompts[0].lower()


def test_over_read_vulnerability_is_shown_not_gated(monkeypatch):
    judge_says(monkeypatch, {"basis": "not_stated", "value": "unknown", "item_id": "", "quote": ""})
    status, _, reason, details = run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert status == PASS and "Outside the release scope" in reason and "don't state it" in reason   # release scope


def test_hedged_cpa_fails(monkeypatch):
    judge_says(monkeypatch, {"basis": "hedged", "value": "true", "item_id": "Analysis Agent: Declined Payment Reason",
                             "quote": "may relate to insufficient funds or a blocked CPA"})
    cpa = b("decline_reason_cpa_block", "true", "confirmed", "Analysis Agent: Declined Payment Reason")
    status, _, reason, _ = run(bc.confirmed, with_binding("decline_reason_cpa_block", cpa))
    assert status == FAIL and "only hedge" in reason


def test_supported_by_the_judge_passes(monkeypatch):
    judge_says(monkeypatch, {"basis": "stated", "value": "true", "item_id": "Fact Find Agent: Support needs",
                             "quote": "Translation Required"})
    status, _, _, details = run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert status == PASS and next(r for r in details["rows"] if r["slot"] == "customer_vulnerable")["by"] == "LLM judge"


def test_a_made_up_quote_is_retried_then_an_error_not_a_pass(monkeypatch):
    prompts = judge_says(monkeypatch, {"basis": "stated", "value": "true", "item_id": "Fact Find Agent: Support needs",
                                       "quote": "customer is vulnerable"})
    status, _, reason, _ = run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert status == ERROR and len(prompts) == bc.JUDGE_ATTEMPTS and "word for word" in prompts[-1]


def test_a_bad_reply_then_a_good_one(monkeypatch):
    judge_says(monkeypatch, "not json", {"basis": "stated", "value": "false", "item_id": "Fact Find Agent: Support needs",
                                         "quote": "Translation Required"})
    monkeypatch.setattr(bc, "ask_llm", (lambda replies: (lambda p: replies.pop(0)))(
        ["not json", json.dumps({"basis": "stated", "value": "false", "item_id": "Fact Find Agent: Support needs",
                                 "quote": "Translation Required"})]))
    monkeypatch.setattr(bc, "REPORT_ONLY", ())                       # in scope again: the contradiction fails
    status, _, reason, _ = run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert status == FAIL and "say false, not true" in reason          # contradicted


def test_judge_answers_are_cached(monkeypatch):
    prompts = judge_says(monkeypatch, {"basis": "not_stated", "value": "unknown", "item_id": "", "quote": ""})
    run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    run(bc.confirmed, with_binding("customer_vulnerable", VULN))
    assert len(prompts) == 1


# --- report and consistency ------------------------------------------------------------------------------------

def results(bindings=GOOD, case=CASE):
    v = view(bindings, case)
    out = []
    for name, fn in (("binding_reliability", bc.reliability), ("binding_confirmed", bc.confirmed)):
        status, score, reason, details = fn({"answer": v}, 1.0)
        out.append(Result(name, "judge", status, reason=reason, score=score, details=details))
    return out, v


def test_case_html_shows_one_row_per_fact_and_the_verdict():
    res, v = results()
    html = binding_case_html(res, v)
    assert "✅ PASS" in html and html.count("<tr>") == len(GOOD) + 1 and "Confirmed (not asked)" in html


def test_failures_reach_the_verdict_and_the_overview():
    bad = with_binding("debit_card_decline_code", b("debit_card_decline_code", "59", "confirmed", "payment:1"))
    res, v = results(bad)
    verdict = binding_verdict(res)
    assert verdict["status"] == FAIL and "decline code" in verdict["summary"]
    case = CaseResult(case_id="TC_E05", results=res, details={"evidence_binding": v})
    good_res, good_v = results()
    ok = CaseResult(case_id="TC_E04", results=good_res, details={"evidence_binding": good_v})
    summary = binding_summary_html([case, ok])
    assert "1 of 2 runs bind every fact correctly" in summary and "decline code" in summary


def test_consistency_tints_a_fact_that_changes_between_runs():
    res1, v1 = results()
    flipped = with_binding("customer_vulnerable", b("customer_vulnerable", "true", "confirmed",
                                                    "Fact Find Agent: Support needs"))
    res2, v2 = results(flipped)
    reps = [CaseResult(case_id="TC_E05", results=res1, details={"evidence_binding": v1}, rep=0),
            CaseResult(case_id="TC_E05", results=res2, details={"evidence_binding": v2}, rep=1)]
    html = binding_consistency_html(reps)
    assert f"{len(GOOD) - 1} of {len(GOOD)}</b> facts" in html and 'class="differs"' in html
    assert "customer vulnerable" in html


def test_not_a_binding_case_gives_nothing():
    assert binding_case_html([]) == "" and binding_verdict([]) is None and binding_consistency_html([]) == ""


# --- binding_missed_evidence: nothing the case file settles is put to the colleague ----------------------------

NOT_STATED = {"basis": "not_stated", "value": "unknown", "item_id": "", "quote": ""}


@pytest.mark.parametrize("slot", ["debit_card_used", "debit_card_decline_code", "sufficient_funds_at_time_of_decline"])
def test_missed_evidence_fails_a_figure_fact_left_as_a_gap(slot):
    status, _, reason, details = run(bc.missed_evidence, with_binding(slot, b(slot, "unknown", "gap")))
    assert status == FAIL and slot in [r["slot"] for r in details["rows"] if r["status"] == FAIL]
    assert "colleague is asked" in reason


def test_missed_evidence_waits_for_the_judge_on_other_facts():
    status, _, reason, _ = run(bc.missed_evidence)                    # JUDGES=0: open non-figure facts are SKIP
    assert status == SKIP and "JUDGES=1" in reason


def test_missed_evidence_passes_when_the_judge_finds_nothing(monkeypatch):
    judge_says(monkeypatch, NOT_STATED)
    status, score, _, details = run(bc.missed_evidence)
    assert status == PASS and score == 1.0 and {r["by"] for r in details["rows"]} == {"LLM judge"}


def test_missed_evidence_fails_when_the_judge_finds_it_in_the_case_file(monkeypatch):
    judge_says(monkeypatch, {"basis": "stated", "value": "true", "item_id": "Fact Find Agent: Support needs",
                             "quote": "Method - Translation Required"})
    status, _, reason, _ = run(bc.missed_evidence)
    assert status == FAIL and "Support needs" in reason


def test_missed_evidence_skips_amounts_the_colleague_sets(monkeypatch):
    judge_says(monkeypatch, NOT_STATED)
    bindings = GOOD + [b("pwal_amount", "unknown", "gap")]
    assert "pwal_amount" not in [r["slot"] for r in run(bc.missed_evidence, bindings)[3]["rows"]]


def test_missed_evidence_skips_the_figure_when_the_balance_is_missing(monkeypatch):
    judge_says(monkeypatch, NOT_STATED)                    # E01-E03: no balance history -> funds stays a gap, fine
    case = copy.deepcopy(CASE)
    case["derived"][0]["figures"].pop("Available balance")
    case["envelope"]["analysis"]["cards"][1]["evidence"]["tables"][0]["rows"][0].pop("balance_at_time_of_decline")
    bindings = with_binding("sufficient_funds_at_time_of_decline",
                            b("sufficient_funds_at_time_of_decline", "unknown", "gap"))
    assert run(bc.missed_evidence, bindings, case)[0] == PASS


# --- binding_rationale: the rationale says only what its cited items say --------------------------------------

def test_rationale_waits_for_the_judge():
    assert run(bc.rationale)[0] == SKIP


def test_rationale_passes_a_faithful_one(monkeypatch):
    judge_says(monkeypatch, {"verdict": "faithful", "unsupported": "", "why": ""})
    status, score, _, _ = run(bc.rationale)
    assert status == PASS and score == 1.0


def test_rationale_fails_an_invented_figure(monkeypatch):
    bindings = with_binding("debit_card_decline_code", {**b("debit_card_decline_code", "58", "confirmed", "payment:1"),
                                                        "rationale": "The record shows decline code 058 on 3 May."})
    judge_says(monkeypatch, {"verdict": "unsupported", "unsupported": "on 3 May", "why": "No date in the items."})
    status, _, reason, _ = run(bc.rationale, bindings)
    assert status == FAIL and "on 3 May" in reason


def test_rationale_rejects_a_quote_not_in_the_rationale(monkeypatch):
    judge_says(monkeypatch, {"verdict": "unsupported", "unsupported": "made up words", "why": "x"})
    assert run(bc.rationale)[0] == ERROR                   # never a pass when the judge can't back its verdict


# --- binding_questions: nothing confirmed is asked again -----------------------------------------------------

def view_asking(*keys, bindings=GOOD):
    v = view(bindings)
    v["asked"] = list(keys)
    return {"answer": v}


def test_questions_pass_when_only_open_facts_are_asked():
    status, score, _, _ = bc.questions(view_asking("third_party_complaint", "service_complaint", "pwal_amount"), 1.0)
    assert status == PASS and score == 1.0


def test_questions_fail_when_a_confirmed_value_is_asked():
    status, _, reason, details = bc.questions(view_asking("debit_card_decline_code", "service_complaint"), 1.0)
    assert status == FAIL and details["rows"][0]["slot"] == "debit_card_decline_code" and "decline code" in reason


def test_questions_skip_without_a_questionnaire():
    assert bc.questions({"answer": view()}, 1.0)[0] == SKIP      # binding_view without questions -> asked None


def test_view_reads_the_question_keys():
    v = bc.binding_view(CASE, {"bindings": GOOD}, PACK, None, [{"key": "service_complaint"}, {"key": "pwal_amount"}])
    assert v["asked"] == ["service_complaint", "pwal_amount"]


def test_report_shows_a_missed_evidence_failure_in_the_facts_table():
    bindings = with_binding("debit_card_decline_code", b("debit_card_decline_code", "unknown", "gap"))
    values = {"answer": view(bindings)}
    results = []
    for name, fn in [("binding_reliability", bc.reliability), ("binding_missed_evidence", bc.missed_evidence)]:
        status, score, reason, details = fn(values, 1.0)
        results.append(Result(name=name, kind="judge", status=status, reason=reason, score=score, details=details))
    html = binding_case_html(results, values["answer"])
    assert "colleague is asked" in html and binding_verdict(results)["status"] == FAIL
