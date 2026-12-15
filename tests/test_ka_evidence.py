"""Knowledge Agent with response_type evidence (what the Resolution Agent asks for): the request is sent,
the pages are read from the final output, and the evidence checks pass on a good response."""

import copy
import json

from conftest import ROOT

from src.core.agent_config import load_agent
from src.core.results import FAIL, PASS, SKIP
from src.fields.checks import run_checks
from src.fields.extract import extract
from src.runners.suite_runner import _message

AGENT = load_agent("knowledge_agent")
CASE = json.loads((ROOT / "agents/knowledge_agent/testdata/evidence/KA_EVD_001.json").read_text())
WHAT = json.loads((ROOT / "tests/fixtures/ka_trace_what.json").read_text())

EVIDENCE = {
    "response_type": "evidence",
    "pages": [
        {"source": {"page_id": "45907", "uri_ui": "https://kb/45907",
                    "title": "PCA - Debit Card - Declined Debit Card Transaction due to Insufficient Funds"},
         "is_anchor": True, "content": "## Overview\n\nHow to investigate a declined debit card complaint."},
        {"source": {"page_id": "7916", "title": "Debit Card Decline / Refusal Codes", "uri_ui": "https://kb/7916"},
         "is_anchor": False, "content": "## Overview\n\nNumerical decline codes."},
    ],
    "validation": {"context_relevance": 0.5, "context_sufficiency": 0.5, "confidence": "MEDIUM"},
    "user_warnings": ["The third-party part is not covered."],
}


def _trace(final):
    trace = copy.deepcopy(WHAT)
    trace["raw_events"][-1]["output"] = final
    return trace


def _fields(final):
    values, missing = extract(_trace(final), AGENT.fields, offline=True, fetch=set())
    assert missing == []                      # `answer` is filled from the pages, so nothing required is missing
    return values


def _results(final, case=CASE):
    checks = {n: s for n, s in AGENT.checks.items() if s.get("group") == "evidence"}
    return {r.name: r.status for r in run_checks(checks, _fields(final), case)}


def test_response_type_is_sent():
    sent = json.loads(_message(AGENT, CASE))
    assert sent["response_type"] == "evidence" and sent["business_area"].endswith("Insufficient Funds")


def test_pages_are_read():
    values = _fields(EVIDENCE)
    assert values["response_type"] == "evidence"
    assert values["returned_page_ids"] == ["45907", "7916"]
    assert values["returned_anchor_ids"] == ["45907"] and values["anchor_count"] == 1
    assert values["confidence"] == "MEDIUM"                      # from validation
    assert values["answer"].startswith("## PCA - Debit Card")    # judges read the pages


def test_evidence_checks_pass_on_a_good_response():
    results = _results(EVIDENCE)
    assert results.pop("gap_not_high_confidence") == SKIP          # the case expects no gap
    assert set(results.values()) == {PASS}, results


def test_high_confidence_on_a_gap_case_fails():
    bad = copy.deepcopy(EVIDENCE)
    bad["validation"]["confidence"] = "HIGH"
    bad["pages"][0]["is_anchor"] = False                         # and no anchor
    gap_case = copy.deepcopy(CASE)
    gap_case["expected"]["expected_gap"] = True                    # a case where one ask is in no page
    results = _results(bad, gap_case)
    assert results["gap_not_high_confidence"] == FAIL and results["one_anchor"] == FAIL


def test_answer_cases_are_unchanged():
    values, missing = extract(WHAT, AGENT.fields, offline=True, fetch=set())   # a normal `what` answer
    assert missing == []
    assert values["answer"].startswith("- Minimum Standard Risk") and values["returned_page_ids"] in (None, [])
