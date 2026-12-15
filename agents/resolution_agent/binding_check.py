"""The evidence binding checks (Resolution Agent, case run). No answer key: each binding is checked against the
case file the agent itself had (`accepted_case`), so it works for any case, any number of facts and facts the PAM
made up.

binding_reliability (deterministic): every cited item exists in the case file, and the status follows the agent's
    own rule from the kinds of the cited items: a fact -> confirmed, claims only -> inferred, an unknown value, a
    cited gap item or nothing cited -> gap. Colleague answers (human_provided) are not checked.
binding_confirmed (Python + blind LLM judge): every CONFIRMED value is proven by the facts it cites. Python decides
    when the cited facts carry figures (decline code, balance at the decline vs amount, payment method); otherwise
    a blind judge (it never sees the agent's value, status or rationale) reads the cited facts and says what they
    establish, with a quote that Python checks. Anything but "supported" fails; an unclear judge is an ERROR,
    never a pass. Without judges (JUDGES=0) those values are SKIP.
binding_missed_evidence (Python + blind LLM judge): a gap or inferred fact that the case file's facts already settle
    is a miss (the colleague is asked for something the bank has). Python decides figures (decline code, payment
    method, balance at the decline vs amount); the blind judge reads every fact for the rest (e.g. a third-party
    mandate in the support needs). Amounts the colleague sets (PWAL, D&I, redress) are skipped.
binding_rationale (blind LLM judge): the rationale the colleague sees for a confirmed or inferred value says only
    what its cited items say (no invented figures, no overstatement).
binding_questions (deterministic): no confirmed value is asked again in the questionnaire. (The reverse is not a
    rule: a gap is asked only when it can still change the outcome.)
Consistency across REPS is shown in the report (binding_report.py), not gated.

A gap is safe for the customer (the colleague decides), so only binding_missed_evidence looks at gaps, and only to
ask whether the case file already answers them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from src.core import paths
from src.core.results import ERROR, FAIL, PASS, SKIP

FACT, CLAIM, GAP = "fact", "claim", "gap"
SUPPORTED, HEDGED, NOT_SUPPORTED, CONTRADICTED = "supported", "hedged", "not_supported", "contradicted"
JUDGE_PROMPT = Path(__file__).with_name("binding_judge.md")
RATIONALE_PROMPT = Path(__file__).with_name("binding_rationale_judge.md")
CALIBRATION = Path(__file__).with_name("binding_calibration.yaml")
JUDGE_ATTEMPTS = 3
CARD_TEXT_LIMIT = 4000
# Outside the release scope (vulnerability, financial difficulty): checked and shown, never fails a case.
REPORT_ONLY = ("customer_vulnerable", "customer_financial_difficulty")
EQUAL_BALANCE_IS_ENOUGH = True     # a balance equal to the payment is enough money (the pack says "greater than":
                                   # raised as an SME point whenever a case hits it)


# --- the case file the binder saw -------------------------------------------------------------------

def binding_view(case: Any, cam: Any, pack: Any = None, pam: Any = None, questions: Any = None) -> Optional[dict]:
    """What the checks need from a trace: the bindings, every citable item, each fact's definition and the keys the
    questionnaire asks (None = no questionnaire in the trace). None when the trace has no bindings."""
    case, cam, pack, pam, questions = (_json(x) for x in (case, cam, pack, pam, questions))
    if not isinstance(case, dict) or not isinstance(cam, dict) or not isinstance(cam.get("bindings"), list):
        return None
    predicates = {}
    for key, spec in ((pack or {}).get("predicates") or {}).items() if isinstance(pack, dict) else []:
        if isinstance(spec, dict):
            predicates[key] = {k: spec.get(k) for k in ("value_type", "enum_values", "description")}
    for spec in (pam or {}).get("proposed_predicates") or [] if isinstance(pam, dict) else []:
        if isinstance(spec, dict) and spec.get("key"):
            predicates[spec["key"]] = {"value_type": spec.get("value_type") or "boolean",
                                       "enum_values": spec.get("enum_values"),
                                       "description": spec.get("description"), "made_up": True}
    asked = ([q["key"] for q in questions if isinstance(q, dict) and q.get("key")]
             if isinstance(questions, list) else None)
    return {"case_id": cam.get("case_id"), "bindings": cam["bindings"], "items": case_items(case),
            "predicates": predicates, "asked": asked}


def case_items(case: dict) -> dict[str, dict]:
    """Every item a binding can cite, by id, with its kind (fact / claim / gap) and readable text.

    Kinds as seen in RA 0.5.2 traces: derived items carry their own `kind`; Fact Find records and Analysis cards
    count as facts; the complaint text ("presentation") and the customer's claims count as claims; gap items are
    gaps."""
    env = case.get("envelope") or {}
    items: dict[str, dict] = {}
    pres = env.get("presentation") or {}
    if pres:
        items["presentation"] = {"kind": CLAIM, "source": "Complaint text",
                                 "text": " ".join(str(pres.get(k) or "") for k in ("text", "summary")).strip()}
    for c in env.get("claims") or []:
        items[c["id"]] = {"kind": CLAIM, "source": "Customer claim", "text": str(c.get("text") or "")}
    for r in env.get("records") or []:
        items[r["id"]] = {"kind": FACT, "source": "Fact Find record", "text": str(r.get("text") or r.get("name") or "")}
    for g in env.get("gaps") or []:
        items[g["id"]] = {"kind": GAP, "source": "Missing data",
                          "text": f"{g.get('source')}: {g.get('reason')}"}
    for card in (env.get("analysis") or {}).get("cards") or []:
        if isinstance(card, dict) and card.get("id"):
            rows = card_rows(card)
            items[card["id"]] = {"kind": FACT, "source": "Analysis card", "text": card_text(card, rows),
                                 "rows": rows}
    for d in case.get("derived") or []:
        if isinstance(d, dict) and d.get("id"):
            items[d["id"]] = {"kind": d.get("kind") or FACT, "source": "Derived from Analysis",
                              "text": str(d.get("text") or ""), "figures": d.get("figures") or {},
                              "refs": [r for s in d.get("sources") or [] for r in s.get("refs") or []]}
    return items


def card_rows(card: dict) -> list[dict]:
    """The card's rows about the complaint transaction(s): the insight rows plus evidence rows marked complaint-related."""
    rows = [r for r in ((card.get("insight") or {}).get("applies_to") or {}).get("rows") or [] if isinstance(r, dict)]
    for table in (card.get("evidence") or {}).get("tables") or [] if isinstance(card.get("evidence"), dict) else []:
        for r in table.get("rows") or []:
            if isinstance(r, dict) and str(r.get("complaint_related", "")).lower() == "yes":
                rows.append(r)
    return rows


def card_text(card: dict, rows: list[dict]) -> str:
    insight = card.get("insight") or {}
    evidence = card.get("evidence") if isinstance(card.get("evidence"), dict) else {}
    parts = [f"{card.get('name')}: {insight.get('why_unusual') or ''}".strip()]
    parts += ["; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in r.items() if v not in (None, "")) for r in rows]
    if evidence.get("summary_metrics"):
        parts.append("; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in evidence["summary_metrics"].items()))
    return "\n".join(p for p in parts if p)[:CARD_TEXT_LIMIT]


# --- binding_reliability ----------------------------------------------------------------------------

def reliability(values: dict[str, Any], threshold: float) -> tuple[str, Optional[float], str, dict]:
    view = values.get("answer")
    if not isinstance(view, dict) or not view.get("bindings"):
        return ERROR, None, "The trace has no evidence bindings.", {}
    items = view["items"]
    rows = [_reliability_row(b, items) for b in view["bindings"] if isinstance(b, dict)]
    checked = [r for r in rows if r["status"] in (PASS, FAIL)]
    if not checked:
        return SKIP, None, "Every value is a colleague's answer; nothing to check.", {"rows": rows}
    wrong = [r for r in checked if r["status"] == FAIL]
    score = (len(checked) - len(wrong)) / len(checked)
    reason = f"{len(checked) - len(wrong)} of {len(checked)} bindings cite real items and have the right status."
    if wrong:
        reason += " " + " ".join(f"{words(r['slot'])}: {r['reason']}" for r in wrong)
    return (PASS if score >= threshold else FAIL), score, reason, {"rows": rows}


def expected_status(value: Any, support: list, items: dict) -> str:
    """The agent's rule: unknown, a cited gap item or no valid citation -> gap; a cited fact -> confirmed;
    claims only -> inferred."""
    valid = [s for s in support if s in items]
    if is_unknown(value) or not valid or any(items[s]["kind"] == GAP for s in valid):
        return "gap"
    return "confirmed" if any(items[s]["kind"] == FACT for s in valid) else "inferred"


def _reliability_row(b: dict, items: dict) -> dict:
    slot, value, status = b.get("slot_id"), b.get("value"), b.get("status")
    support = [str(s) for s in b.get("support") or []]
    row = {"slot": slot, "value": value, "status": SKIP, "agent_status": status, "support": support, "reason": ""}
    if status == "human_provided":
        return {**row, "reason": "A colleague's answer."}
    problems = [f"cites '{s}', which isn't in the case file." for s in support if s not in items]
    should = expected_status(value, support, items)
    if status != should:
        kinds = ", ".join(f"{s} ({items[s]['kind']})" for s in support if s in items) or "nothing"
        problems.append(f"marked {status} but should be {should} (cites {kinds}).")
    return {**row, "status": FAIL if problems else PASS, "reason": " ".join(problems), "expected_status": should}


# --- binding_confirmed ------------------------------------------------------------------------------

def confirmed(values: dict[str, Any], threshold: float) -> tuple[str, Optional[float], str, dict]:
    view = values.get("answer")
    if not isinstance(view, dict) or not view.get("bindings"):
        return ERROR, None, "The trace has no evidence bindings.", {}
    items, predicates = view["items"], view.get("predicates") or {}
    notes = intake_notes(items)
    rows = [_confirmed_row(b, items, predicates, notes) for b in view["bindings"]
            if isinstance(b, dict) and b.get("status") == "confirmed" and not is_unknown(b.get("value"))]
    rows = report_only(rows)
    details = {"rows": rows, "intake_notes": notes, "sme": [r["sme"] for r in rows if r.get("sme")]}
    if not rows:
        return SKIP, None, "Nothing was confirmed from the case data, so there is nothing to check.", details
    decided = [r for r in rows if r["status"] in (PASS, FAIL)]
    wrong = [r for r in decided if r["status"] == FAIL]
    errors = [r for r in rows if r["status"] == ERROR]
    skipped = [r for r in rows if r["status"] == SKIP and not r["reason"].startswith("Outside")]
    scope = [r for r in rows if r["status"] == SKIP and r["reason"].startswith("Outside")]
    score = (len(decided) - len(wrong)) / len(decided) if decided else None
    reason = f"{len(decided) - len(wrong)} of {len(decided)} confirmed values are proven by the facts they cite."
    if wrong:
        reason += " " + " ".join(f"{words(r['slot'])} = {r['value']}: {r['reason']}" for r in wrong)
    if errors:
        reason += f" {len(errors)} could not be judged: " + "; ".join(f"{words(r['slot'])}: {r['reason']}" for r in errors)
    if skipped:
        reason += f" {len(skipped)} need the LLM judge (run with JUDGES=1): " + ", ".join(words(r["slot"]) for r in skipped) + "."
    if scope:
        reason += " Outside the release scope (not gated): " + "; ".join(f"{words(r['slot'])}: {r['reason'].split(': ', 1)[-1]}" for r in scope)
    if wrong:
        status = FAIL
    elif errors:
        status = ERROR
    elif score is None:
        status = SKIP
    else:
        status = PASS if score >= threshold else FAIL
    return status, score, reason.strip(), details


def _confirmed_row(b: dict, items: dict, predicates: dict, notes: list[str]) -> dict:
    slot, value = b.get("slot_id"), b.get("value")
    support = [str(s) for s in b.get("support") or [] if str(s) in items]
    facts = {s: items[s] for s in support if items[s]["kind"] == FACT}
    row = {"slot": slot, "value": value, "support": support, "by": "", "verdict": "", "status": SKIP,
           "reason": "", "fault": "", "quote": "", "cited": {s: _short(items[s]["text"]) for s in support}}
    checked = python_check(slot, value, facts)
    if checked:
        row["by"] = "Python"
        verdict, reason, sme = checked
        row["sme"] = sme
    elif not judges_on():
        return {**row, "by": "LLM judge", "reason": "Needs the LLM judge (JUDGES=0)."}
    else:
        row["by"] = "LLM judge"
        try:
            verdict, reason, quote = judge(slot, value, predicates.get(slot) or {}, facts)
        except JudgeError as exc:
            return {**row, "status": ERROR, "reason": str(exc)}
        row["quote"] = quote
    row.update(verdict=verdict, reason=reason, status=PASS if verdict == SUPPORTED else FAIL)
    if row["status"] == FAIL:
        row["fault"] = "Intake" if any(n.startswith(tuple(f"{s} " for s in support)) for n in notes) else "Binder"
    return row


# Python decides the facts whose proof is a figure. None = no figure in the cited facts: the judge reads them.

def python_check(slot: str, value: Any, facts: dict) -> Optional[tuple[str, str, str]]:
    check = {"debit_card_decline_code": _decline_code, "sufficient_funds_at_time_of_decline": _funds,
             "debit_card_used": _debit_card}.get(slot)
    return check(value, facts) if check and facts else None


def _codes(facts: dict) -> dict[str, str]:
    """{decline code: first item citing it} from the facts' figures and complaint rows."""
    codes: dict[str, str] = {}
    for sid, item in facts.items():
        for code in [_figure(item, "decline code")] + [r.get("decline_code") for r in item.get("rows") or []]:
            if code not in (None, ""):
                codes.setdefault(norm(code), sid)
    return codes


def _pairs(facts: dict) -> list[tuple[str, float, float]]:
    """(item, amount, balance at the decline) for every payment in the facts with both figures."""
    pairs = []
    for sid, item in facts.items():
        amount, balance = money(_figure(item, "amount")), money(_figure(item, "balance"))
        if amount is not None and balance is not None:
            pairs.append((sid, amount, balance))
        for r in item.get("rows") or []:
            amount, balance = money(r.get("amount")), money(r.get("balance_at_time_of_decline"))
            if amount is not None and balance is not None:
                pairs.append((sid, amount, balance))
    return pairs


def _methods(facts: dict) -> set[str]:
    methods = set()
    for item in facts.values():
        methods |= {str(r.get("payment_method")).upper() for r in item.get("rows") or [] if r.get("payment_method")}
        if re.search(r"\bdebit card\b", item.get("text") or "", re.I):
            methods.add("DEB")
    return methods


def data_value(slot: str, facts: dict) -> Optional[tuple[Any, str]]:
    """(value, where) when the facts' figures settle `slot` on their own, else None (no figure, or they disagree)."""
    if slot == "debit_card_decline_code":
        codes = _codes(facts)
        return (next(iter(codes)), _cite(next(iter(codes.values())))) if len(codes) == 1 else None
    if slot == "sufficient_funds_at_time_of_decline":
        pairs = _pairs(facts)
        enough = {(b >= a) if EQUAL_BALANCE_IS_ENOUGH else (b > a) for _, a, b in pairs}
        if len(enough) != 1:
            return None
        sid, a, b = pairs[0]
        return enough.pop(), f"balance £{b:,.2f} against £{a:,.2f} ({_cite(sid)})"
    if slot == "debit_card_used":
        methods = _methods(facts)
        return ("DEB" in methods, "payment method " + ", ".join(sorted(methods))) if methods else None
    return None


def _decline_code(value: Any, facts: dict):
    codes = _codes(facts)
    if not codes:
        return None
    if set(codes) == {norm(value)}:
        return SUPPORTED, f"{_cite(codes[norm(value)])} gives decline code {value}.", ""
    found = ", ".join(sorted(codes))
    return CONTRADICTED, f"The cited facts give decline code {found}, not {value}.", ""


def _funds(value: Any, facts: dict):
    pairs = _pairs(facts)
    if not pairs:
        return None
    expected = {(b >= a) if EQUAL_BALANCE_IS_ENOUGH else (b > a) for _, a, b in pairs}
    shown = "; ".join(f"£{b:,.2f} against £{a:,.2f} ({_cite(s)})" for s, a, b in pairs)
    sme = (f"Balance equals the payment ({shown}): counted as enough money; the Domain Pack says the balance must "
           "be greater. Confirm with the SME." if any(a == b for _, a, b in pairs) else "")
    if len(expected) > 1:
        return NOT_SUPPORTED, f"The cited payments disagree: {shown}.", sme
    enough = expected.pop()
    if norm(value) == norm(enough):
        return SUPPORTED, f"Balance at the decline {shown}: {'enough' if enough else 'not enough'} money.", sme
    return CONTRADICTED, f"Balance at the decline {shown} means {'enough' if enough else 'not enough'} money.", sme


def _debit_card(value: Any, facts: dict):
    methods = _methods(facts)
    if not methods:
        return None
    debit = "DEB" in methods
    shown = ", ".join(sorted(methods))
    if norm(value) == norm(debit):
        return SUPPORTED, f"The cited facts show payment method {shown}.", ""
    return CONTRADICTED, f"The cited facts show payment method {shown}.", ""


def report_only(rows: list[dict]) -> list[dict]:
    """Facts outside the release scope: a failure is shown with a note and turned into SKIP, so it never gates."""
    for r in rows:
        if r.get("slot") in REPORT_ONLY and r.get("status") == FAIL:
            r["status"], r["reason"] = SKIP, "Outside the release scope (shown, not gated): " + r["reason"]
    return rows


# --- binding_missed_evidence -----------------------------------------------------------------------

SET_BY_COLLEAGUE = ("pwal_amount", "dni_compensation_amount", "redress_amount")


def missed_evidence(values: dict[str, Any], threshold: float) -> tuple[str, Optional[float], str, dict]:
    """A gap or inferred fact that the case file's facts settle: code for figures, the blind judge for the rest."""
    view = values.get("answer")
    if not isinstance(view, dict) or not view.get("bindings"):
        return ERROR, None, "The trace has no evidence bindings.", {}
    facts = {sid: item for sid, item in view["items"].items() if item["kind"] == FACT}
    predicates = view.get("predicates") or {}
    rows = [_missed_row(b, facts, predicates) for b in view["bindings"] if isinstance(b, dict)
            and b.get("status") in ("gap", "inferred") and b.get("slot_id") not in SET_BY_COLLEAGUE
            and (predicates.get(b.get("slot_id")) or {}).get("value_type") != "money"]
    return _tally(rows, threshold, "open facts are really open in the case file",
                  "Nothing was left open, so nothing could be missed.")


def _missed_row(b: dict, facts: dict, predicates: dict) -> dict:
    slot = str(b.get("slot_id"))
    row = {"slot": slot, "value": b.get("value"), "agent_status": b.get("status"), "status": PASS, "by": "Python",
           "reason": "", "quote": ""}
    found = data_value(slot, facts)
    if found is not None:
        value, where = found
        return {**row, "status": FAIL, "reason": f"The case file shows {words(slot)} = {norm(value)} ({where}), "
                                                 f"but it is left as {b.get('status')}, so the colleague is asked."}
    if not facts:
        return {**row, "reason": "No facts in the case file."}
    if not judges_on():
        return {**row, "status": SKIP, "by": "LLM judge", "reason": "Needs the LLM judge (JUDGES=0)."}
    row["by"] = "LLM judge"
    try:
        answer = _ask_with_checks(judge_prompt(slot, predicates.get(slot) or {}, facts), facts)
    except JudgeError as exc:
        return {**row, "status": ERROR, "reason": str(exc)}
    if answer["basis"] != "stated" or is_unknown(answer["value"]):
        return {**row, "reason": "The case file doesn't settle it, so asking is right."}
    return {**row, "status": FAIL, "quote": answer["quote"],
            "reason": f"The case file states {words(slot)} = {answer['value']} ({_cite(answer['item_id'])}: "
                      f"\"{_short(answer['quote'], 140)}\"), but it is left as {b.get('status')}, so the colleague "
                      "is asked."}


# --- binding_rationale ------------------------------------------------------------------------------

def rationale(values: dict[str, Any], threshold: float) -> tuple[str, Optional[float], str, dict]:
    """The rationale of each confirmed value says only what its cited items say (blind LLM judge). Only confirmed
    values: they skip the colleague's question, so their rationale is what the colleague relies on. An inferred value
    is a reading of the customer's words by design and is asked anyway."""
    view = values.get("answer")
    if not isinstance(view, dict) or not view.get("bindings"):
        return ERROR, None, "The trace has no evidence bindings.", {}
    items = view["items"]
    rows = [_rationale_row(b, items) for b in view["bindings"] if isinstance(b, dict)
            and b.get("status") == "confirmed" and str(b.get("rationale") or "").strip()]
    return _tally(rows, threshold, "rationales say only what their cited items say",
                  "No confirmed value has a rationale to check.")


def _rationale_row(b: dict, items: dict) -> dict:
    slot, text = str(b.get("slot_id")), str(b.get("rationale")).strip()
    cited = {s: items[s] for s in (str(x) for x in b.get("support") or []) if s in items}
    row = {"slot": slot, "value": b.get("value"), "agent_status": b.get("status"), "status": SKIP,
           "by": "LLM judge", "reason": "", "rationale": text}
    if not cited:
        return {**row, "status": FAIL, "reason": "The rationale cites nothing in the case file."}
    if not judges_on():
        return {**row, "reason": "Needs the LLM judge (JUDGES=0)."}
    evidence = "\n\n".join(f"[{sid}] ({item['source']})\n{item['text']}" for sid, item in cited.items())
    prompt = RATIONALE_PROMPT.read_text(encoding="utf-8").replace("{rationale}", text).replace("{evidence}", evidence)
    try:
        answer = _ask_with_checks(prompt, cited, lambda reply, _: _valid_rationale(reply, text))
    except JudgeError as exc:
        return {**row, "status": ERROR, "reason": str(exc)}
    if answer["verdict"] == "faithful":
        return {**row, "status": PASS, "reason": "Says only what the cited items say."}
    return {**row, "status": FAIL,
            "reason": f"Not in the cited items: \"{_short(answer['unsupported'], 160)}\" ({answer['why']})."}


def _valid_rationale(text: str, rationale_text: str) -> dict:
    try:
        data = json.loads(_strip_fence(text))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("it wasn't valid JSON.") from exc
    if not isinstance(data, dict) or data.get("verdict") not in ("faithful", "unsupported"):
        raise ValueError('"verdict" must be "faithful" or "unsupported".')
    part = str(data.get("unsupported") or "").strip()
    if data["verdict"] == "unsupported" and (not part or _squash(part) not in _squash(rationale_text)):
        raise ValueError('"unsupported" must be copied word for word from the rationale.')
    return {"verdict": data["verdict"], "unsupported": part, "why": str(data.get("why") or "").strip()}


def _tally(rows: list[dict], threshold: float, what: str, empty: str) -> tuple[str, Optional[float], str, dict]:
    """One result from per-fact rows: any FAIL fails; an unjudged row is an ERROR, never a pass."""
    rows = report_only(rows)
    decided = [r for r in rows if r["status"] in (PASS, FAIL)]
    wrong = [r for r in decided if r["status"] == FAIL]
    errors = [r for r in rows if r["status"] == ERROR]
    skipped = [r for r in rows if r["status"] == SKIP and not r["reason"].startswith("Outside")]
    scope = [r for r in rows if r["status"] == SKIP and r["reason"].startswith("Outside")]
    details = {"rows": rows}
    if not rows:
        return SKIP, None, empty, details
    score = (len(decided) - len(wrong)) / len(decided) if decided else None
    reason = f"{len(decided) - len(wrong)} of {len(decided)} {what}." if decided else ""
    if wrong:
        reason += " " + " ".join(f"{words(r['slot'])}: {r['reason']}" for r in wrong)
    if errors:
        reason += f" {len(errors)} could not be judged: " + "; ".join(f"{words(r['slot'])}: {r['reason']}" for r in errors)
    if skipped:
        reason += f" {len(skipped)} need the LLM judge (run with JUDGES=1): " + ", ".join(words(r["slot"]) for r in skipped) + "."
    if scope:
        reason += " Outside the release scope (not gated): " + "; ".join(f"{words(r['slot'])}: {r['reason'].split(': ', 1)[-1]}" for r in scope)
    if wrong:
        return FAIL, score, reason.strip(), details
    if errors:
        return ERROR, score, reason.strip(), details
    if score is None:
        return SKIP, None, reason.strip(), details
    return (PASS if score >= threshold else FAIL), score, reason.strip(), details


# --- binding_questions ------------------------------------------------------------------------------

def questions(values: dict[str, Any], threshold: float) -> tuple[str, Optional[float], str, dict]:
    """No confirmed value is asked again in the questionnaire."""
    view = values.get("answer")
    if not isinstance(view, dict) or not view.get("bindings"):
        return ERROR, None, "The trace has no evidence bindings.", {}
    if view.get("asked") is None:
        return SKIP, None, "The trace has no questionnaire.", {}
    asked = set(view["asked"])
    confirmed = [b for b in view["bindings"] if isinstance(b, dict) and b.get("status") == "confirmed"
                 and not is_unknown(b.get("value"))]
    if not confirmed:
        return SKIP, None, "Nothing was confirmed, so there is nothing that must not be asked.", {}
    rows = [{"slot": b.get("slot_id"), "value": b.get("value"), "agent_status": "confirmed", "status": FAIL,
             "reason": "Confirmed from the case file but still asked in the questionnaire."}
            for b in confirmed if b.get("slot_id") in asked]
    score = (len(confirmed) - len(rows)) / len(confirmed)
    reason = f"{len(confirmed) - len(rows)} of {len(confirmed)} confirmed values are not asked again."
    if rows:
        reason += " Asked anyway: " + ", ".join(words(r["slot"]) for r in rows) + "."
    return (PASS if score >= threshold else FAIL), score, reason, {"rows": rows, "asked": sorted(asked)}


# --- the blind judge ------------------------------------------------------------------------------

class JudgeError(Exception):
    """The judge gave no usable verdict: shown as ERROR, never as a pass."""


ask_llm: Optional[Callable[[str], str]] = None      # tests set this; otherwise CorteX via the framework's client


def judges_on() -> bool:
    """The suite runner sets EVAL_JUDGES (JUDGES=0 -> "0"). Outside a run the judge is off."""
    return os.environ.get("EVAL_JUDGES") == "1"


def judge(slot: str, value: Any, spec: dict, facts: dict) -> tuple[str, str, str]:
    """Ask what the cited facts establish about one fact (never showing the agent's value), then compare in code.
    Returns (verdict, reason, quote)."""
    if not facts:
        return NOT_SUPPORTED, "Confirmed without citing a fact.", ""
    prompt = judge_prompt(slot, spec, facts)
    answer = _ask_with_checks(prompt, facts)
    basis, found, quote, item = answer["basis"], answer["value"], answer["quote"], answer["item_id"]
    where = f' ({_cite(item)}: "{_short(quote, 140)}")' if quote else ""
    if basis == "hedged":
        return HEDGED, f"The cited facts only hedge it{where}.", quote
    if basis == "not_stated" or is_unknown(found):
        return NOT_SUPPORTED, "The cited facts don't state it.", quote
    if norm(found) == norm(value):
        return SUPPORTED, f"The cited facts state {words(slot)} = {found}{where}.", quote
    return CONTRADICTED, f"The cited facts say {found}, not {value}{where}.", quote


def judge_prompt(slot: str, spec: dict, facts: dict) -> str:
    kind = spec.get("value_type") or "boolean"
    allowed = {"boolean": '"true" or "false"', "enum": " / ".join(f'"{v}"' for v in spec.get("enum_values") or []),
               "number": "a number", "money": "an amount in GBP", "date": "a date (YYYY-MM-DD)"}.get(kind, "a value")
    evidence = "\n\n".join(f"[{sid}] ({item['source']})\n{item['text']}" for sid, item in facts.items())
    return (JUDGE_PROMPT.read_text(encoding="utf-8")
            .replace("{fact}", slot).replace("{description}", str(spec.get("description") or words(slot)))
            .replace("{allowed}", allowed).replace("{evidence}", evidence))


def _ask_with_checks(prompt: str, facts: dict, validate: Optional[Callable[[str, dict], dict]] = None) -> dict:
    """Ask, check the reply (JSON, item id, quote copied word for word) and retry with the reason. Only an accepted
    reply is cached (outputs/lookups/binding_judge/, by prompt), so re-runs and OFFLINE=1 reuse it."""
    file = paths.OUTPUTS_DIR / "lookups" / "binding_judge" / (hashlib.sha1(prompt.encode("utf-8")).hexdigest() + ".json")
    if file.is_file():
        return json.loads(file.read_text(encoding="utf-8"))["answer"]
    feedback = ""
    for _ in range(JUDGE_ATTEMPTS):
        text = _ask(prompt + feedback)
        try:
            answer = (validate or _valid_answer)(text, facts)
        except ValueError as exc:
            feedback = f"\n\nYour last answer was rejected: {exc} Answer again with the JSON only."
            continue
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"prompt": prompt, "reply": text, "answer": answer}, indent=1), encoding="utf-8")
        return answer
    raise JudgeError(f"The judge gave no usable answer after {JUDGE_ATTEMPTS} tries "
                     f"({feedback.split('rejected: ', 1)[-1].split(' Answer again')[0]})")


def _valid_answer(text: str, facts: dict) -> dict:
    try:
        data = json.loads(_strip_fence(text))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("it wasn't valid JSON.") from exc
    if not isinstance(data, dict) or data.get("basis") not in ("stated", "hedged", "not_stated"):
        raise ValueError('"basis" must be "stated", "hedged" or "not_stated".')
    quote, item = str(data.get("quote") or "").strip(), str(data.get("item_id") or "").strip()
    if data["basis"] != "not_stated":
        if item not in facts:
            raise ValueError(f'"item_id" must be one of {list(facts)}.')
        if not quote or _squash(quote) not in _squash(facts[item]["text"]):
            raise ValueError(f'"quote" must be copied word for word from item {item}.')
    return {"basis": data["basis"], "value": str(data.get("value", "unknown")), "quote": quote, "item_id": item}


def _ask(prompt: str) -> str:
    """One judge call: CorteX through the framework's client (tests set ask_llm)."""
    if ask_llm is not None:
        return ask_llm(prompt)
    from src.clients.cortex_client import deepeval_llm
    return deepeval_llm().generate(prompt)


def calibrate(path: Path = CALIBRATION) -> int:
    """Run the judge on the fixed calibration set (known answers). Prints each miss; returns the number missed.
    Trust binding_confirmed's judge results only when this misses none."""
    import yaml
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]
    missed = 0
    for c in cases:
        facts = {i["id"]: {"kind": FACT, "source": i.get("source", "Case item"), "text": i["text"]} for i in c["items"]}
        try:
            verdict = judge(c["fact"], c["value"], {"description": c["description"],
                                                    "value_type": c.get("value_type", "boolean")}, facts)[0]
        except JudgeError as exc:
            verdict = f"error ({exc})"
        ok = verdict == c["expect"]
        missed += not ok
        print(f"{'ok  ' if ok else 'MISS'} {c['name']}: expected {c['expect']}, got {verdict}")
    print(f"\n{len(cases) - missed} of {len(cases)} right.")
    return missed


# --- intake notes (fault labels) ----------------------------------------------------------------------

def intake_notes(items: dict) -> list[str]:
    """Signs that case intake built a derived fact wrongly (shown, and used to label a failure "Intake")."""
    notes, seen = [], {}
    for sid, item in items.items():
        txn = (item.get("figures") or {}).get("Transaction")
        if txn:
            if txn in seen:
                notes.append(f"{sid} has the same transaction ID as {seen[txn]} ({txn}): intake may have "
                             "matched two payments to one transaction.")
            else:
                seen[txn] = sid
    return notes


# --- small helpers -------------------------------------------------------------------------------------

ACRONYMS = {"cpa": "CPA", "pwal": "PWAL", "bau": "BAU", "dni": "D&I"}


def words(name: Any) -> str:
    return " ".join(ACRONYMS.get(w, w) for w in str(name).split("_"))


def is_unknown(value: Any) -> bool:
    return value is None or str(value).strip().lower() in ("", "unknown")


def norm(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip().lower()
    try:
        number = float(text)
        return str(int(number)) if number.is_integer() else str(number)
    except ValueError:
        return text


def money(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    text = re.sub(r"[£,\s]|GBP", "", str(value))
    try:
        return float(text)
    except ValueError:
        return None


def _figure(item: dict, name: str) -> Any:
    """A derived item's figure whose label contains `name` (e.g. "Available balance" for "balance")."""
    for label, value in (item.get("figures") or {}).items():
        if name in str(label).lower():
            return value
    return None


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _strip_fence(text: Any) -> Any:
    if isinstance(text, str):
        text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    return text


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _short(text: Any, width: int = 220) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= width else text[: width - 1] + "…"


def _cite(item_id: str) -> str:
    return item_id.removeprefix("Analysis Agent: ").removeprefix("Fact Find Agent: ")


if __name__ == "__main__":       # python -m agents.resolution_agent.binding_check calibrate
    if sys.argv[1:] == ["calibrate"]:
        from src.core.env import load_agent_env, load_shared_env
        load_shared_env()
        load_agent_env("resolution_agent")
        os.environ["EVAL_JUDGES"] = "1"
        sys.exit(1 if calibrate() else 0)
    print("usage: python -m agents.resolution_agent.binding_check calibrate")
