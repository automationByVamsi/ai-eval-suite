# Resolution Agent – how it works and how we evaluate it

> **Who this is for:** the SDET who owns the evaluation, and an AI coding assistant (GitHub Copilot in VS Code)
> working in this repo. Read it before changing anything under `agents/resolution_agent/`.
>
> **Source of truth:** the `hive-resolution-agent` code on `main` (tag `0.5.2`, commit `2599529`), read file by
> file in Nov–Dec 2026, plus real case-run traces (Dec 2026). There are no formal functional specs, so **the
> agent's code wins** whenever a document disagrees.
>
> **Markers:** `(observed)` = seen in traces, not read in code. `VERIFY` = check before relying on it.
> Written 11 Dec 2026.

## Contents

0. [Rules for working in this repo](#0-rules-for-working-in-this-repo)
1. [The Resolution Agent in plain English](#1-the-resolution-agent-in-plain-english)
2. [MVP scope](#2-mvp-scope)
3. [Architecture: two runs, nine stages, seven LLM calls](#3-architecture)
4. [Inputs](#4-inputs)
5. [Case intake: how the payload becomes evidence](#5-case-intake-how-the-payload-becomes-evidence)
6. [Session state and internal schemas](#6-session-state-and-internal-schemas)
7. [Deterministic decision logic](#7-deterministic-decision-logic)
8. [Outputs](#8-outputs)
9. [Domain pack](#9-domain-pack)
10. [Configuration and environment](#10-configuration-and-environment)
11. [How a trace looks (what our evaluation reads)](#11-how-a-trace-looks)
12. [Evaluation approach (principles)](#12-evaluation-approach)
13. [PAM evaluation](#13-pam-evaluation)
14. [Evidence binding evaluation](#14-evidence-binding-evaluation)
15. [Findings so far](#15-findings-so-far)
16. [Test data](#16-test-data)
17. [How to run](#17-how-to-run)
18. [Open questions and next steps](#18-open-questions-and-next-steps)
19. [Glossary](#19-glossary)

---

## 0. Rules for working in this repo

1. **Never change the Resolution Agent.** It lives in its own repo. We evaluate it as a black box plus its trace.
2. **Follow the existing patterns.** Look at `agents/resolution_agent/pam_check.py`, `binding_check.py`,
   `metric_library.yaml`, `agent.yaml`, `src/reporting/pam_report.py`, `binding_report.py` and
   `tests/test_pam_check.py` / `tests/test_binding_check.py`, and copy them. Don't build a parallel structure.
3. **Deterministic first, LLM judge second.** Most of the agent after its LLM steps is plain code, so most checks
   can be exact.
4. **Evaluate only what the agent records.** A field missing from the trace means `SKIP`, never a guess.
5. **Results are `PASS` / `FAIL` / `SKIP` / `ERROR`.** ERROR = the check couldn't run. It is never counted as a pass.
6. **Python 3.10 compatible** (work VM). No `datetime.UTC`, no `type X = …`, no 3.11+ only syntax.
7. **Judge model:** CorteX `vertex_ai/gemini-3.7-flash` only. It rejects `temperature`, so `judge_temperature:
   null` in `metric_library.yaml` sends none. Don't add a temperature anywhere.
8. **Reports are plain English** for SMEs and managers. Every failure states its reason and evidence.
9. **Complaint data stays out of git.** Traces, run outputs and complaint folders are git-ignored.
10. **Keep it simple.** Small files, clear names, no clever abstractions, no metrics for their own sake.

---

## 1. The Resolution Agent in plain English

The Resolution Agent (RA) takes a customer complaint that the upstream **Fact Find** and **Analysis** agents have
already enriched. It then:

1. finds the bank's procedure for that complaint in **Athena**, through the embedded **Knowledge Agent (KA)**;
2. turns the procedure into **decision rules**, the **PAM** (Procedure Application Model);
3. fills in what it can from the case data. This is **evidence binding**, written to the **CAM** (Case
   Adjudication Model);
4. **asks a complaint manager (the colleague)** for the rest;
5. after the colleague answers and approves, produces a **fulfilment plan**: the decision, the reasons and the
   ordered actions, for the downstream Fulfilment Agent.

Key ideas:

- **It runs twice per case.** The **case run** ends by asking questions. The **answers run** takes the answers,
  decides and builds the plan.
- **It is stateless between runs.** The case run returns a `context` object. The host sends it back unchanged with
  the answers.
- **Facts can settle a question; claims never can.** Facts are system records, Analysis cards and figures derived
  by code. Claims are anything the customer or a colleague said.
- **Only reliable values decide.** Those are colleague answers (`human_provided`) and fact-backed values
  (`confirmed`).
- **The PAM is case-independent.** The LLM builds it from the Athena pages **without seeing the case**, and
  rebuilds it on **every run**.
- **The RA never acts.** It sends no letters, makes no payments and doesn't contact the customer.

---

## 2. MVP scope

| In scope | Out of scope |
|---|---|
| Debit card payment **declined for insufficient funds** (decline code 58/59), personal current account, sole primary account holder | Vulnerable customers / support signposting (excluded from MVP testing) |
| Outcome **Not upheld**, with or without a goodwill payment (**PWAL**) | Upheld fulfilment (D&I, redress). It's only checked so such cases never become Not upheld |
| Every "don't follow this strategy" case → **Drop to BAU** | Letter and email content and sending (another team tests the Fulfilment Agent) |
| The fulfilment plan and decision details handed to Fulfilment | Fact Find, Analysis, Athena retrieval quality (covered by the KA evaluation) |

- Domain pack: `complaints` v0.1.3, "Complaints – Debit Card Insufficient Fund Decline".
- Athena business-area filter, fixed by the pack:
  `/Complaint_Managers/Hive_Test/PCA_-_Debit_Card_-_Declined_Debit_Card_Transaction_due_to_Insufficient_Funds`.
- Main Athena page: **45907** ("PCA – Debit Card – Declined Debit Card Transaction due to Insufficient Funds"),
  usually the anchor page. Often also retrieved: 7886, 7887, 7916 (and sometimes 11216). They add no outcome.
- MVP KPIs: end to end **≤ 300 s**; errors and timeouts **< 5%**; **≥ 95%** alignment with Athena guidance;
  **≥ 95%** consistent outputs.

---

## 3. Architecture

### 3.1 Two runs (Google ADK workflow graphs)

**Case run** (`resolution_agent_case_run`):

```
case_intake → retrieval_planning → procedure_retrieval → procedure_structuring
→ bind_evidence → evaluate → resolve(require_complete=False) → handoff
```

- With `auto_fulfil=false` (the default), `resolve` → `handoff` on every route.
- With `auto_fulfil=true`, `resolve` → `fulfilment` when the plan is `complete`, then `handoff`.

**Answers run** (`resolution_agent_answers_run`):

```
receive_answers → bind_answers → evaluate → resolve(require_complete=True) → fulfilment → handoff
```

**Failure rule:** every node except `handoff` is wrapped by `guarded(...)`. Any exception sets `state.failure` and
route `failed`, then jumps straight to `handoff`, which outputs route `error`. Handoff itself never raises; it has a
last-resort fallback error.

### 3.2 Stages

| # | Node | Kind | What it does | Writes to state |
|---|---|---|---|---|
| 1 | `case_intake` | LLM `issue_extractor` + code | Raw payload → `CaseEnvelope` → `AcceptedCase`. One neutral issue statement (`I1`). Code derives exact figures (payment, recurrence) | `accepted_case`, `domain_pack` |
| 2 | `retrieval_planning` | LLM `retrieval_planner` + code | 1–3 generic procedural sub-queries from the issue only (no personal data), joined into one KA query plus the pack filter | `knowledge_request` |
| 3 | `procedure_retrieval` | Knowledge Agent | Searches Athena; returns pages and KA confidence | `evidence_set`, `knowledge_agent_confidence`, `knowledge_agent_trace` |
| 4 | `procedure_structuring` | LLM `procedure_structurer` + LLM `procedure_judge` + code | Builds the **PAM**: slots, decision paths, plan branches. **Never sees case facts.** Rebuilt every run | `procedure_documents`, `procedure_application_model`, `procedure_judge_confidence`, `procedure_judge_trace` |
| 5 | `bind_evidence` | LLM `evidence_binder` + code | Proposes a value per slot from the case evidence, citing items. **Code** grades each: confirmed / inferred / gap | `case_adjudication_model` |
| 6 | `evaluate` | code | Path status and overall position | `case_adjudication_model` |
| 7 | `resolve` | code | Resolution plan: decision, branch colours, missing inputs, plan status | `resolution_plan` |
| 8 | `fulfilment` | LLM `justification_writer` + code | Justification and `FulfilmentPlan` (answers run, or case run with auto_fulfil) | `fulfilment_plan` |
| 9 | `handoff` | LLM `question_writer` + code | Builds the output: questions (`request_information`), `complete`, or `error` | `resolution_agent_result` |
| A1 | `receive_answers` | code | Validates context and answers; restores state | `resolution_answers`, `human_inputs`, restored keys |
| A2 | `bind_answers` | code | Answers → `human_provided` bindings | `human_inputs`, `case_adjudication_model` |

There are 7 LLM agents in total. The default model is `gemini-3.7-flash` via LiteLLM / CorteX v2. There are no tool
calls and no per-stage temperature. Each agent has `max_attempts: 2` and retries with validation feedback.

**Event authors in a trace** (observed): `issue_extractor_agent`, `retrieval_planner_agent`,
`procedure_structurer_agent`, `procedure_judge_agent`, `evidence_binder_agent`, `question_writer_agent`
(`justification_writer_agent` in the answers run). State changes are written by `resolution_agent_case_run` /
`resolution_agent_answers_run`.

### 3.3 Stage details

**1. Case intake.** The adapter validates the `complaints_agent` payload, reads the complaint, the Fact Find
sections, the customer claims, the transactions and the Analysis cards, then builds a `CaseEnvelope`. The
`issue_extractor` writes **one** third-person issue statement (`issue_mode: single`). Code then derives
`payment:N`, `reason:N` and `recurrence:N` items with exact figures (§5). Errors: `invalid_case`,
`issue_extraction_failed`. A session that already has a case is refused ("create a fresh session"), so use **one
session per case**.

**2. Retrieval planning.** The LLM sees only the issue statement and `max_sub_queries` (3). Code checks each
sub-query:
- it ends with `?`, is 12–300 characters long, and has no duplicate;
- it contains no email, amount, date, 5+ digit number, sort code, postcode, or case / customer / party id;
- it copies no run of 8 or more words from the verbatim.

The sub-queries are joined into one query with `response_type: "evidence"` plus the pack's `knowledge_input`.
Failure → `no_query`.

**3. Procedure retrieval.** The KA returns pages and a confidence (`context_relevance`, `context_applicability`,
`context_sufficiency`). Errors: `search_too_broad`, `no_procedure_found`, `knowledge_agent_failed`. **No code gate
on KA confidence**: a LOW confidence doesn't stop the run.

**4. Procedure structuring (the PAM).**
- **Input to the structurer:** the issue statement, the pack vocabulary (predicates, outcome classes, action types)
  and the retrieved pages (`procedure_documents`, "the only source of truth"). **No case facts.**
- **Prompt variants:** `proposed_predicates_enabled: true` lets the LLM **invent new slots** (proposed predicates);
  `false` restricts it to the pack vocabulary.
- **Deterministic validation:** ids are unique; outcomes and action types are in the pack; each `procedure_ref.doc_id`
  is a retrieved page; values are valid for the predicate type and never `"unknown"`; every slot used is known or
  proposed; every proposed predicate is used; a shared `step_id` establishes the same slots in every branch.
- **Not checked by code:** **mutual exclusivity and coverage of decision paths.** Only the judge scores those.
- **The judge** scores five metrics from 0.1 to 1.0: `procedure_grounding`, `path_exclusivity`, `path_coverage`,
  `plan_coverage` and `predicate_necessity`.
  - LOW if a score is < 0.6, or ≤ 0.4 for the two coverage metrics. HIGH if every score is ≥ 0.9. MEDIUM otherwise.
  - Only LOW sends feedback and retries once. On the final attempt the PAM is kept even when LOW.
  - **The judge can't fail a run.** If its output is unusable, the PAM is accepted unjudged (`judged=false`).
- Deterministic failure after all attempts → `procedure_not_structured`.

**5–6. Binding and evaluation.** See §5 (evidence kinds) and §7 (rules).

**7. Resolve.** Builds the resolution plan (§6.6, §7.5). In the answers run, `require_complete=True` turns an
incomplete plan into `information_required`.

**8. Fulfilment.**
- Builds a brief: findings `C1..` (decision checks plus step answers), evidence, policies `P1..` (P1 = the rule
  behind the decision, P2.. = each applicable branch), ruled-out paths, and actions.
- The `justification_writer` writes a summary and 2–6 points. Code repairs it (strips internal ids) and verifies
  it. Failure → `justification_writing_failed`.
- Approval comes from the colleague (answers run), or is `automatic` (case run with auto_fulfil).

**9. Handoff.**
- Builds the questions from the plan: tiers DECISION → BRANCH → STEP → ACTION, then pack outcome order.
- `appears_when` shows a question only while one of its uses is still possible.
- The `question_writer` writes the labels (wording only). There are at most 30 questions and labels of at most
  250 characters (`too_many_questions` / `question_too_long`).
- `form_submit` always comes last.
- **In the returned context every `inferred` binding is turned into a `gap`**, and the CAM is re-adjudicated.

---

## 4. Inputs

### 4.1 Case run input: `resolution_input` (the raw `complaints_agent` payload)

Contract: `ComplaintsInput` (extra fields allowed).

```jsonc
{
  "schema_version": 1,                   // sent by our client
  "source": "complaints_agent",          // REQUIRED, exactly this
  "case_id": "NC10012538",               // REQUIRED
  "records": { ... },                    // complaint + Fact Find sections
  "analysis": { ... },                   // customer claims, transactions, cards
  "summaries": { ... }                   // present in Complaints Workflow payloads (VERIFY use)
}
```

**`records`** (fields read by the code; the Fact Find key names "aren't pinned down", and several candidate keys are
accepted):

```jsonc
"records": {
  "complaint": {
    "item": { "listenText": "<verbatim>",        // REQUIRED; missing/blank → invalid_case
              "understandText": "<summary>",      // → presentation.summary
              "accountNumber": ... },
    "customers": [ { "partyId": "...", "customerPrimaryIndicator": true } ],  // customer_id only if exactly ONE primary
    "dateComplaintWasRaised": "07/12/2026"       // → presentation.raised_on
  },
  "customer_summaries": [ { "party": { "supportNeeds": [...] , ... }, "accounts": [...], "trustedParties": {...} } ],
      // support needs read for the primary customer only → record "Support needs" (FACT)
      // errors (accounts / trustedParties / summary) → gaps "code: message"
  "contact_notes": { ... },                       // ALWAYS a gap "not used"
  "transcripts": { "<partyId>": { "messageThreads": [...] } },   // each message → transcript record (CLAIM)
  "audit_events": { "<partyId>": { "value": { "totalAuditEvents": 0, "auditEventsType": "CARD_FREEZE" } } }
      // → record "Audit query" (FACT): "<n> CARD_FREEZE event(s) recorded."
}
```

**`analysis`:**

```jsonc
"analysis": {
  "customer_claims": [ "text", ... ],                // → claim:N (CLAIM)
  "complaint_related_transactions": [ { ... } ],     // customer-stated → CLAIM
  "all_cards": [ {
      "capability": "Declined Payment Reason",       // also: "Complaint transactions summary", baseline, …
      "sub_agent": "Unsuccessful", "triggered": true,
      "layer_1_insight_card": { "why_unusual": "...",
          "applies_to": { "rows": [ { "date": "07/09/2026", "time": "02:57", "amount": "£200.00",
                                      "payment_method": "DEB", "transaction_id": "...",
                                      "root_cause": "This decline may relate to insufficient funds or a blocked CPA." } ] } },
      "layer_2_evidence": {
          "summary_metrics": { "decline_reason_codes": "058", "past_declines_with_same_reason_in_90_days": 27 },
          "tables": [ { "rows": [ { "date": "07/09/2026", "amount": "£200.00",
                                    "balance_at_time_of_decline": "£36.48",     // THE figure for "insufficient funds"
                                    "decline_code": "058", "payment_method": "DEB",
                                    "reason": "This decline may relate to …",
                                    "complaint_related": "Yes" } ] } ] },     // only Yes rows are used
      "layer_3_method": { ... }, "layer_4_raw_data": "...",
      "guardrail_result": { "guardrail_status": "PASSED | NEEDS_REVIEW | FAILED | SKIPPED", ... }
  } ]
}
```

Text is normalised: HTML stripped, unescaped, NFC, whitespace collapsed. Accepted date formats: ISO,
`dd/mm/YYYY [HH:MM[:SS]]`, `d B Y`, `d b Y`.

**Intake errors** (route `error`, code `invalid_case` unless stated): blank `listenText`; payload unreadable; schema
failure; unknown source or domain; direct envelope while disabled; "This session already has a case"; issue
extraction failure → `issue_extraction_failed`.

### 4.2 Answers run input: `answers_input`

```jsonc
{
  "context": { ... },     // ResolutionContext from the case-run output, UNCHANGED
  "answers": {
    "schema_version": "resolution-answers/2.0",
    "request_id": "<from case-run output>", "run_id": "<from case-run output>", "case_id": "NC10012538",
    "reviewer": "Jane Doe",              // recorded as approver
    "approve": true,                     // default false = REJECT
    "approval_note": null,
    "answers": [
      { "question_id": "third_party_complaint", "value": false },
      { "question_id": "pwal_amount", "value": 25 }
    ]
  }
}
```

| Question type | Value must be |
|---|---|
| `selector` (boolean) | JSON `true` / `false`, **not** `"Yes"` or `"true"` |
| `selector` (enum) | the raw enum value, e.g. `"support_offered"` |
| `monetary_input` / `number_input` | a JSON number |
| `date_input` | `"YYYY-MM-DD"` |

- `question_id` = the question `key` = the PAM **slot id** (a pack predicate or an invented one).
- Give one answer per **shown** question. Answers to hidden questions are dropped. `form_submit` isn't answered.
- Visibility is worked out in question order, from the answers accepted so far.

**Checks in order (first failure wins):** payload unreadable → `invalid_answers`; context schema → `invalid_context`;
answers schema → `invalid_answers`; ids don't match → `invalid_answers`; `approve=false` → `rejected` (checked
**before** the answers are validated); blank reviewer → `invalid_answers`; per-answer problems (unknown id,
duplicate, missing required, wrong type) → `invalid_answers` with `missing` keys.

---

## 5. Case intake: how the payload becomes evidence

Every citable item gets an **id** and a **kind**. The kind decides trust.

| Item id | From | Kind | Can confirm a value? |
|---|---|---|---|
| `presentation` | the complaint verbatim (+ summary) | CLAIM | No |
| `claim:N` | `analysis.customer_claims` | CLAIM | No |
| `Fact Find Agent: Support needs` (observed id; older builds: `record:N`) | Fact Find support needs | FACT | Yes |
| `Fact Find Agent: Audit query` | Fact Find audit events | FACT | Yes |
| transcript / contact-note records | Fact Find | CLAIM | No |
| `transaction:N` | customer-stated transactions | CLAIM | No |
| `Analysis Agent: <capability>` (observed id; older builds: `analysis:<capability>`) | Analysis cards (the **whole card**) | FACT | Yes |
| `gap:N` | missing or unreadable data | GAP | Forces `gap` |
| `payment:N` (derived) | declined-payment card rows (+ Fact Find balance by transaction id) | FACT | Yes |
| `reason:N` (derived) | the card row's `reason` text | CLAIM | No (hedged wording) |
| `recurrence:N` (derived) | `past_declines_with_same_reason_in_90_days` | FACT | Yes |

**Derived `payment:N`:**
- The key is date + amount + beneficiary from the complaint-related decline rows.
- Time and transaction id come from a matching insight row.
- The balance is `balance_at_time_of_decline`, or else the Fact Find available balance linked by transaction id.
- **Figures:** Merchant, Amount, When, Decline code, Available balance, Shortfall (only when amount − balance > 0),
  Overdraft limit, Transaction. **Missing figures are left out, never estimated.**
- **Statement forms:**
  - balance < amount → "…the available balance was £B, £S short of the payment"
  - balance ≥ amount (equal included) → "…which was not lower than the payment"
  - no balance → "the balance at the time of the decline is not in the case file"

> **Test-data rule:** the balance at the time of the decline is what makes "insufficient funds" a FACT. Without it
> the agent must ask. A hedged reason ("may relate to insufficient funds or a blocked CPA") must **never** settle
> anything (evidence binder prompt, rule 7).

**Shape of `accepted_case`** (observed, 0.5.2):

```jsonc
{
  "envelope": {
    "kind": "case_envelope", "case_id": "NC10012538", "domain": "complaints",
    "presentation": { "text": "...", "summary": ".", "raised_on": "2026-12-07", "customer_id": "..." },
    "issues": [ { "id": "I1", "statement": "The customer states that …" } ],
    "claims": [ { "id": "claim:1", "text": "..." } ],
    "records": [ { "id": "Fact Find Agent: Support needs", "name": "Support needs", "type": "support_needs",
                   "party_id": "...", "at": null, "text": "Support needs recorded: …", "data": { ... } } ],
    "gaps": [ { "id": "gap:1", "source": "trusted_parties", "party_id": "...", "reason": "404: …" } ],
    "analysis": { "transactions": [ ... ],
                  "cards": [ { "id": "Analysis Agent: Declined Payment Reason", "name": "...", "capability": "...",
                               "sub_agent": "...", "triggered": true, "guardrail": {...},
                               "insight": {...}, "evidence": {...}, "method": {...}, "raw_data": "...", "other": {...} } ] }
  },
  "pack_ref": "complaints", "pack_version": "0.1.3",
  "derived": [ { "id": "payment:1", "source": "analysis", "kind": "fact", "party_id": null, "at": null,
                 "text": "A debit card payment to … was declined (decline code 058); the available balance was £36.48, £163.52 short of the payment.",
                 "figures": { "Merchant": "...", "Amount": "£200.00", "When": "02:57 on 7 September 2026",
                              "Decline code": "058", "Available balance": "£36.48", "Shortfall": "£163.52",
                              "Transaction": "..." },
                 "sources": [ { "origin": "Analysis Agent", "name": "Declined payment reason", "refs": [ "..." ] } ] } ]
}
```

Only one issue is adjudicated. Any others are deferred with the warning "MVP adjudicates one issue per run". In
E05 the overdraft-fee complaint was merged into the same `I1` statement.

---

## 6. Session state and internal schemas

All schemas are Pydantic with `extra="forbid"`.

### 6.1 State keys (`constants.StateKeys`)

`resolution_input`, `answers_input`, `accepted_case`, `domain_pack`, `knowledge_request`, `evidence_set`,
`knowledge_agent_confidence`, `knowledge_agent_trace`, `procedure_documents`, `procedure_application_model`,
`procedure_judge_confidence`, `procedure_judge_trace`, `case_adjudication_model`, `resolution_answers`,
`human_inputs`, `resolution_plan`, `fulfilment_plan`, `failure`, `warnings`, `resolution_agent_result`.

In a trace these appear in `raw_events[i].actions.stateDelta`, sometimes as JSON strings.

### 6.2 `knowledge_request` and `procedure_documents`

- `knowledge_request`: one query (the sub-queries joined), `response_type: "evidence"`, plus the pack filter.
- `procedure_documents[]` (`ProcedureText`): `doc_id` (Athena page id), `title`, `content`, `url`, `is_anchor`.

### 6.3 The PAM: `procedure_application_model`

```jsonc
{
  "proposed_predicates": [ { "key": "bank_error_identified", "description": "...", "created_reason": "..." } ],
  "decision_paths": [                          // ≥1; meant to be mutually exclusive and complete (not checked by code)
    { "path_id": "not_upheld_insufficient_funds", "description": "...", "outcome": "not_upheld",
      "conditions": [                          // ALL must hold (AND)
        { "slot_id": "sufficient_funds_at_time_of_decline", "operator": "equals", "values": ["false"],
          "statement": "The customer did not have sufficient funds…" } ],
      "procedure_ref": { "doc_id": "45907", "section": "..." } } ],
  "plan_branches": [
    { "branch_id": "pwal_settlement", "title": "...", "policy_basis": "...", "procedure_ref": { ... },
      "applies_to_outcomes": ["not_upheld"],   // [] = any outcome
      "conditions": [ ... ],                   // extra AND (e.g. pwal_amount greater_than 0)
      "required_steps": [ { "step_id": "...", "instruction": "...", "establishes": ["slot"], "procedure_ref": {...} } ],
      "actions": [ { "action_id": "pay_pwal", "type": "pay_pwal", "label": "...", "parameters": ["pwal_amount"] } ] } ]
}
```

- Operators: `equals`, `not_equals`, `in`, `not_in`, `greater_than`, `less_than`.
- Values are strings; booleans are `"true"`/`"false"`; a value is never `"unknown"`.
- `slot_ids()` = every slot used by path conditions, branch conditions, step `establishes` and action parameters.
  These are the slots that get bound and can become questions.

A typical PAM for page 45907 (observed) has 8 paths:
- 6 Drop to BAU paths: third party; repeat complainer; not a debit card; other decline code; service complaint;
  enough funds + CPA block;
- 1 Not upheld path: all gates pass + not enough money;
- 1 Upheld path: enough money + no CPA block.

Its branches: mandatory communications (apologise, explain_outcome), vulnerability (signpost_vulnerable), PWAL
(pay_pwal), and the Upheld remedy (pay_distress, pay_redress, record_feedback).

### 6.4 The CAM: `case_adjudication_model`

```jsonc
{
  "case_id": "NC10012538", "issue_id": "I1",
  "bindings": [
    { "slot_id": "debit_card_decline_code", "value": "58", "status": "confirmed",
      "support": ["payment:1"], "warnings": [], "rationale": "Payment:1 records … decline code 058." },
    { "slot_id": "service_complaint", "value": "false", "status": "inferred",
      "support": ["presentation"], "warnings": ["cites only unverified claims; requires review"], "rationale": "..." },
    { "slot_id": "third_party_complaint", "value": "unknown", "status": "gap", "support": [], "warnings": [], "rationale": "..." }
  ],
  "path_evaluations": [
    { "path_id": "...", "description": "...", "outcome": "not_upheld",
      "status": "blocked",                    // supported | unresolved | blocked | ruled_out
      "checks": [ { "slot_id": "...", "statement": "… - rule: …", "operator": "equals", "expected": ["false"],
                    "actual": "unknown", "binding_status": "gap", "outcome": "unknown", "evidence": [] } ],
      "blocking_slots": [...], "unresolved_slots": [...], "procedure_ref": {...} } ],
  "position": "blocked_by_missing_information",
  "determined_path_id": null,
  "outstanding_slots": ["repeat_complainer", "service_complaint", "third_party_complaint"]
}
```

- Binding statuses: `human_provided`, `confirmed`, `inferred`, `gap`. Only `human_provided` and `confirmed` are
  reliable.
- Values are canonical strings: `"true"`/`"false"`; numbers at 2 dp or as plain integers (observed: `"58"`); ISO
  dates; enum values; `"unknown"`.
- In a case-run trace the `case_adjudication_model` is written twice: by `bind_evidence` (bindings only) and by
  `evaluate` (bindings unchanged, plus paths and position).

### 6.5 Evidence binder I/O (LLM #5)

- **Input:** one `SlotToBind` per PAM slot (`slot_id`, `value_type`, `enum_values`, `description`); `items` = every
  case item (envelope + derived); `presentation` (summary + verbatim).
- **Output** (`EvidenceBindingProposal`): `bindings: [{slot_id, value | "unknown", support: [ids], rationale}]`, one
  per slot. It is visible in the trace as the text of the `evidence_binder_agent` event.
- **Prompt rules:**
  - Facts are authoritative; claims aren't. Prefer facts.
  - Cite only the items relied on.
  - When a claim and a fact disagree, follow the fact.
  - Missing ≠ false → `"unknown"`.
  - A cited gap item means `"unknown"`.
  - **Rule 7:** a decline reason that hedges ("may", "might", "could", "either…or") settles none of the causes.
- **Validator** (retry with feedback): slots must be PAM slots; no duplicates; cited ids must exist; a value other
  than unknown must cite something; every slot needs a proposal.

### 6.6 `resolution_plan`

`case_id`, `status` (`complete` | `requires_information` | `no_plan`), `decision` (`DecisionView`: status
determined | pending | conflicting | no_applicable_path, outcome, outcome_label, path_id, checks, alternatives,
inputs_needed), `branches[]` (`BranchPlan`: colour green | amber | red | not_applicable, status_reason,
decision_dependency none | satisfied | excluded | pending, checks, inputs_needed, steps, actions with typed
`parameters` and `unbound_parameters`), `human_inputs`, `completed_steps`, `missing_inputs`, `blockers`.

`InputRequest`: `slot_id`, `label` (predicate description), `value_type`, `enum_values`, `suggested_source` (pack
`request_source`), `reasons`.

### 6.7 Context and output versions

Output `resolution-agent-output/3.2`; context `resolution-context/4.0`; answers `resolution-answers/2.0`;
fulfilment plan `fulfilment-plan/5.0`.

`ResolutionContext`: request_id, run_id, case_id, created_at, accepted_case, domain_pack,
procedure_application_model, case_adjudication_model (**inferred → gap**), procedure_documents, questions.

---

## 7. Deterministic decision logic

Everything here is plain code, so it can be checked exactly.

### 7.1 Binding grading (`adjudication/core/binding.py`)

Per PAM slot, after the LLM proposes a value with cited ids:

1. no proposal → `gap` ("No evidence-binding proposal.")
2. invalid ids are dropped; the value is normalised (an invalid value becomes `unknown`)
3. value `unknown`, OR a gap item is cited, OR nothing valid is cited → `gap`
4. ≥1 cited **FACT** → `confirmed` (**not asked**)
5. only CLAIMs cited → `inferred`, with the warning "cites only unverified claims; requires review"; it becomes a
   `gap` in the returned context, so it **is asked**

If the binder fails completely, **every slot becomes a `gap`**, with a warning (not an error). In the answers run
each answer becomes `human_provided`, with support `["human:<reviewer>"]`, and replaces the earlier value.

**Value normalisation** (`utils/values.py`):
- true set: {true, yes, y, 1}; false set: {false, no, n, 0}; unknown set: {"", unknown, none, null, n/a, na, tbc,
  not known};
- money and number: strip `£ $ € ,` → float;
- enum: slugged;
- date: ISO.

### 7.2 Condition check

If the binding is reliable and not unknown → TRUE/FALSE by comparison. Otherwise → UNKNOWN. A missing binding is
treated as a gap.

### 7.3 Path status (in order)

Any check FALSE → `ruled_out`; else any UNKNOWN on a gap → `blocked`; else any UNKNOWN on an inferred value →
`unresolved`; else `supported`.

### 7.4 Position (in order)

1. ≥1 supported path, and all supported paths share one outcome → `decision_determined` (the first supported path
   in PAM order)
2. supported paths disagree → `conflicting_paths`
3. any live path blocked → `blocked_by_missing_information`
4. any live path → `unresolved`
5. otherwise → `no_applicable_path`

> A decision is determined as soon as one outcome's path is fully supported, even while other live paths still
> have unknowns.

### 7.5 Resolution plan (`resolution/core/plan.py`)

- `conflicting_paths` or `no_applicable_path` → **converted to the decision `drop_to_bau`**.
- **Branch colour (in order):** a branch condition is FALSE → `not_applicable`; the decision excludes the branch →
  `not_applicable`; a step isn't done → `red`; inputs are needed → `amber`; otherwise `green`.
- **Blockers:** the decision isn't determined; each amber or red branch; and, when the outcome isn't Drop to BAU,
  "No branch of the plan is ready" if no branch is green.
- **Status:** no blockers → `complete`; no missing inputs → `no_plan`; otherwise `requires_information`.
- `not_upheld` is `complete` only with ≥1 **green** branch and no amber or red branch. Not upheld with every
  branch N/A → `no_plan` error.
- `drop_to_bau` with every branch N/A → `complete`.
- Answers run with an incomplete plan → `information_required` with the `missing` keys.

### 7.6 Question plan (`handoff/core/question_plan`)

- **Decision needs:** UNKNOWN checks on live paths → tier DECISION ("Decides the outcome.").
- **Branch needs:** branch-condition slots (BRANCH), unfinished-step slots (STEP), unbound action parameters
  (ACTION).
- **Order:** tier; then the earliest outcome in pack order (`drop_to_bau`, `not_upheld`, `upheld`); for DECISION,
  then the slot tested by more live paths, then the earlier check position, then the slot id.
- **`appears_when`:** a question is shown while ≥1 of its uses is still possible given earlier answers.
- **Question type** from the predicate: boolean → `selector` Yes/No; enum → `selector`; money → `monetary_input`;
  number → `number_input`; date → `date_input`.
- `where_to_check` = the predicate's `request_source`.

### 7.7 Justification checks (code, after the LLM)

- Strips bracketed or bare internal ids.
- Summary 40–900 characters; 2–6 points of 20–700 characters.
- No internal ids or snake_case.
- Every condition finding is cited; exactly one reason per action.
- The prompt forbids changing the decision, rounding figures, or claiming a balance that isn't known.

---

## 8. Outputs

### 8.1 Route `request_information` (case run)

```jsonc
{
  "schema_version": "resolution-agent-output/3.2", "route": "request_information",
  "request_id": "<uuid>", "run_id": "<session id>", "case_id": "NC10012538",
  "decision": { "status": "needs_input", "outcome": null, "outcome_label": null,
                "outcome_labels": { "drop_to_bau": "Drop to bau", "not_upheld": "Not upheld", "upheld": "Upheld" } },
  "questions": [
    { "key": "third_party_complaint", "label": "Was the complaint raised by a third party on behalf of the customer?",
      "required": true, "help": "Decides the outcome.", "where_to_check": "Nucleus", "step_id": null,
      "appears_when": null, "type": "selector", "values": { "Yes": true, "No": false } },
    { "key": "repeat_complainer", "...": "...",
      "appears_when": { "parent": "third_party_complaint", "operator": "equals", "value": false } },
    { "key": "pwal_amount", "type": "monetary_input", "currency": "GBP",
      "appears_when": { "all_of": [ { "parent": "...", "operator": "equals", "value": false }, ... ] } },
    { "key": "fulfilment_input", "label": "Submit", "type": "form_submit" }        // always last
  ],
  "steps": [], "confirmed": [], "warnings": [],
  "knowledge_agent_confidence": "...", "knowledge_agent_trace": {...},
  "procedure_judge_confidence": "...", "procedure_judge_trace": {...},
  "context": { ... }, "resolution_plan": null, "fulfilment_plan": null, "error": null
}
```

- `appears_when` JSON (observed): `{parent, operator, value}`, or `{all_of: [...]}` / `{any_of: [...]}`.
- With `auto_fulfil=false`, a case run whose plan is already `complete` still returns `request_information` with
  only `form_submit` ("Continue to fulfilment").
- An incomplete plan with no questions → `error` `no_plan`.
- `confirmed` came back `[]` in an E05 run that had three confirmed slots. **VERIFY** what it is meant to list.

### 8.2 Route `complete` (answers run)

`decision` (decided) + `resolution_plan` + `fulfilment_plan`:

```jsonc
{
  "schema_version": "fulfilment-plan/5.0", "plan_id": "<uuid>", "request_id": "...", "run_id": "...", "case_id": "...",
  "approval": { "mode": "colleague", "by": "Jane Doe", "at": "<ISO UTC>", "note": null },
  "decision": { "outcome": "not_upheld", "outcome_label": "Not upheld", "summary": "...",
                "reasons": [...], "justification": [ { "text": "...", "question_refs": [...], "evidence_refs": [...], "policy_refs": [...] } ],
                "evidence": [ { "id": "payment:1", "statement": "...", "figures": {...}, "sources": [...] } ],
                "policy": [ { "id": "P1", "doc_id": "45907", "title": "...", "section": "...", "url": "..." } ] },
  "actions": [ { "sequence": 1, "action_id": "mandatory_comms.apologise", "type": "apologise", "kind": "communication",
                 "label": "...", "parameters": {}, "depends_on": [], "justification": "...", "policy_refs": ["P2"] },
               { "sequence": 3, "action_id": "pwal_settlement.pay_pwal", "type": "pay_pwal", "kind": "operation",
                 "parameters": { "pwal_amount": 25.0 } } ],
  "answers": [ { "question_id": "pwal_amount", "value": 25.0, "answered_by": "Jane Doe", "answered_at": "...", "note": null } ]
}
```

Actions come only from branches that aren't `not_applicable`, in branch order. `kind` is `communication` for
`explain_outcome` and `apologise`, otherwise `operation`.

### 8.3 Route `error`

`{"route": "error", "error": {"stage", "code", "message", "missing", "detail"}}`.

**Error codes:** `invalid_case`, `issue_extraction_failed`, `no_query`, `knowledge_agent_failed`,
`no_procedure_found`, `search_too_broad`, `procedure_not_structured`, `no_plan`, `invalid_context`,
`invalid_answers`, `rejected`, `information_required`, `too_many_questions`, `question_too_long`,
`question_writing_failed`, `justification_writing_failed`, `service_timeout`, `service_unavailable`,
`unexpected_error`. The last three count toward the infrastructure error rate.

---

## 9. Domain pack (`complaints` v0.1.3)

**Outcome classes,** in pack order (which is also question priority): `drop_to_bau`, `not_upheld`, `upheld`. There
is no "partially upheld".

**Action types:** `explain_outcome`, `apologise`, `pay_distress` (D&I), `refund_amount`, `record_feedback`,
`pay_pwal`, `pay_redress`, `signpost_vulnerable`.

**Predicates** (17), the vocabulary for slots and question keys:

| Key | Type | request_source |
|---|---|---|
| customer_financial_difficulty | boolean | customer_contact |
| financial_support_outcome | enum [support_offered, support_declined, not_eligible] | financial_support_team |
| dni_compensation_amount | money | complaint_handler |
| customer_vulnerable | boolean ("Customer has a recorded vulnerability") | fact find / MCP |
| complaint_channel | enum [telephone, branch, online, letter, email, social_media] | complaints_system |
| debit_card_decline_code | number | Analysis / MCP |
| sufficient_funds_at_time_of_decline | boolean ("balance … greater than the transaction amount") | analysis / COBRA |
| service_complaint | boolean | Nucleus |
| repeat_complainer | boolean (≥5 valid complaints in 6 months, or any F&F team complaint in 12 months) | Nucleus |
| third_party_complaint | boolean | Nucleus |
| previous_similar_complaints | boolean | Nucleus; Resolve |
| debit_card_used | boolean | Analysis / MCP |
| informal_complaint_period | boolean | Nucleus; Resolve |
| account_with_collections | boolean | customer_notes |
| decline_reason_cpa_block | boolean | MCP |
| pwal_amount | money | complaint_handler |
| redress_amount | money | complaint_handler |

The pack **doesn't say which predicates lead to which outcome**: the LLM decides that in the PAM on every run. With
`proposed_predicates_enabled`, it may also invent slots (e.g. `bank_error_identified`), so **question keys can vary
between runs**.

---

## 10. Configuration and environment

`resolution_agent/config.yaml` (env overrides `RA_*`):

| Key | Value | Effect |
|---|---|---|
| `intake.issue_mode` | single | one issue per run |
| `intake.accept_direct_envelopes` | false | only `complaints_agent` payloads |
| `retrieval.max_sub_queries` | 3 | |
| `knowledge_agent.ATHENA_CHUNKS_LIMIT` | 10 | |
| `procedure_structuring.proposed_predicates_enabled` | true | LLM may invent slots |
| `procedure_structuring.judge_enabled` | true | **VERIFY the deployed value** |
| `judge_thresholds` | high 0.9, low 0.6, coverage_low 0.4 | LOW doesn't stop the run |
| `question_limits` | 30 questions, 250-character labels | |
| `auto_fulfil` | false | |
| `expose_error_detail` | false | |
| `communication_action_types` | [explain_outcome, apologise] | |

Agent env: `MODEL_NAME` (default gemini-3.7-flash), `CORTEX_V2_API_KEY`, `CORTEX_V2_URL`, `ATHENA_MCP_URL`,
`ATHENA_CLIENT_ID/SECRET`, `GCS_MD_BUCKET`, `SPANNER_*`, `CORTEX_ENV=int`, `LOCAL_CA_CERT_PATH`.

**Record per evaluation run:** agent version, model, `RA_JUDGE_ENABLED`, `RA_PROPOSED_PREDICATES_ENABLED`,
`RA_AUTO_FULFIL`, pack version.

---

## 11. How a trace looks

Our client (`agents/resolution_agent/client.py`):
1. sends the complaint reference to the **Complaints Workflow**;
2. takes the latest `resolution_input` from its state deltas;
3. sends that to the **standalone Resolution Agent** (ADK `/run`, JSON in `newMessage.parts[0].text`).

The saved trace has `agentOutput`, `sessionId`, `latency_ms` and `raw_events` (and `pipeline_error` on failure).

A case-run trace has about 15 events (observed):

| # | author | stateDelta keys |
|---|---|---|
| 0 | issue_extractor_agent | – (LLM text) |
| 1 | resolution_agent_case_run | `accepted_case`, `domain_pack` |
| 2 | retrieval_planner_agent | – |
| 3 | resolution_agent_case_run | `knowledge_request` |
| 4 | resolution_agent_case_run | `knowledge_agent_confidence`, `knowledge_agent_trace`, `evidence_set` |
| 5–6 | procedure_structurer_agent, procedure_judge_agent | – |
| 7 | resolution_agent_case_run | `procedure_judge_confidence`, `procedure_judge_trace`, `procedure_documents`, `procedure_application_model` |
| 8 | evidence_binder_agent | – (the binder's raw proposal, JSON text) |
| 9 | resolution_agent_case_run | `case_adjudication_model` (bind_evidence) |
| 10 | resolution_agent_case_run | `case_adjudication_model` (evaluate) |
| 11 | resolution_agent_case_run | `resolution_plan` |
| 13 | question_writer_agent | – |
| 14 | resolution_agent_case_run | `resolution_agent_result` |

`src/utils/adk_trace.state(trace, key)` returns the last value written for a key. The Complaints Workflow trace
holds the same RA events inside a much larger session, along with the Fact Find and Analysis events.

Our `fields.yaml` reads `state.resolution_agent_result`, `state.procedure_application_model`,
`state.domain_pack.predicates` and `state.procedure_documents`. `parser.py` adds `evidence_binding` and
`binding_facts`.

---

## 12. Evaluation approach

The principles behind both the PAM and binding checks:

1. **Test what can harm a customer, not everything that can be measured.** Each metric must map to a real failure
   (a wrong decision, a skipped question, a missing action).
2. **Deterministic first.** An LLM judge is used only where code can't read the meaning, and it's never trusted
   blind: quotes are checked by code, unusable replies are ERRORs, and a calibration set comes before trust.
3. **No answer key unless the source is fixed.** The PAM uses one fixed key because there is one Athena page (45907)
   for the MVP. Binding has **no key**: it is checked against the case file the agent itself had.
4. **No hand review of LLM-drafted keys.** Earlier LLM-drafted keys made fails ambiguous and left cases unscored, so
   they were dropped.
5. **Combinations that can't happen in a real case prove nothing.** The all-combinations PAM check was dropped.
6. **Consistency matters.** The LLM rebuilds the PAM and the bindings on every run, so each case runs with REPS=5,
   and the report tints what changes.
7. **Plain-English reports:** a verdict line, one table per case, "Fails" vs "Raise with SME", and a fault label
   where possible.

---

## 13. PAM evaluation

**Code:** `agents/resolution_agent/pam_check.py`; answer key `pam_key.yaml`; report `src/reporting/pam_report.py`,
`pam_consistency.py`; suite `pam`.

### 13.1 The answer key (`pam_key.yaml`, scope `athena-45907`, version 1)

This is the 9-rule decision table from page 45907, treated as CJM-approved, in Domain Pack names. Change it only
with the CJM, and bump `version` when you do.

| # | Situation | Expected |
|---|---|---|
| 1 | Third party complaint | Drop to BAU |
| 2 | Repeat complainer | Drop to BAU |
| 3 | Credit card, not debit card | Drop to BAU |
| 4 | Service complaint | Drop to BAU |
| 5 | Decline code not 58/59 | Drop to BAU |
| 6 | Retried and the payment succeeded | Drop to BAU, **not checkable** (no pack question) |
| 7 | Code 58/59 and balance < payment | **Not upheld** |
| 8 | Code 58/59, balance ≥ payment, CPA block | Drop to BAU |
| 9 | Code 58/59, balance ≥ payment, no CPA block | **Anything but Not upheld** (page silent; CJM to confirm Upheld or BAU) |

Actions per outcome:

| Outcome | Always | When | Consider | Never |
|---|---|---|---|---|
| Not upheld | apologise, explain_outcome | signpost_vulnerable when vulnerable OR financial difficulty | pay_pwal | pay_distress, pay_redress, refund_amount |
| Upheld | apologise, explain_outcome | signpost_vulnerable (same triggers) | pay_distress, pay_redress, record_feedback | pay_pwal |

### 13.2 The two checks (both deterministic, threshold 1.0)

| Metric | What it does | Pass |
|---|---|---|
| `pam_rules` (Decision rules check) | Each key rule is run through the PAM's decision paths as a complaint: the "normal" in-scope answers, changed only by the rule's own answer. Rules 1–5 run with and without enough money. A path fires when all its conditions hold | Every checkable rule gets the right outcome. Two outcomes or none = fail |
| `pam_actions` (Actions check) | For each outcome the PAM decides, it builds a complaint that reaches that outcome, collects the branches that apply, and checks always / when / consider / never | Every action rule met |

- A question the PAM made up (e.g. `bank_error_identified`) is answered "no" and shown as an assumption.
- **Consistency (REPS > 1):** a case is consistent when both checks pass in every run. The Consistency tab shows
  each rule's outcome and each action per run, tinted when it changes, plus the PAM itself per run.

### 13.3 What was tried and dropped, and why

- **All-combinations check** (every slot combination, e.g. 256 rows): it flagged combinations that can't happen in
  a real case, so it proved nothing. The real findings fall on table rows 4 and 9.
- **LLM-drafted answer and plan keys** (CorteX, `PAM_DRAFT`): unreviewed keys made fails ambiguous and left 5 of
  18 cases unscored.
- **The agent's own judge confidence as a metric:** it scored nearly every PAM 1.0 / HIGH, including PAMs with real
  faults (it missed issues in 31 of 34 PAMs in the 45-run study).
- **Later, for many Athena pages:** an LLM proposes only *differences* from the approved table, quoted, pending CJM
  approval, and unscored until approved.

### 13.4 Results (9 Dec run, 27 PAMs, replayed)

- **Rule 4 (service complaint) wrong in 10 of 27.** The PAM has no "service → BAU" path, so a service complaint can
  be closed as Not upheld. This is **parked to next quarter** after discussion with the agent's lead data
  scientist.
- **Rule 9 (enough money, no CPA) wrong in 4 of 27.** In those PAMs it gives Not upheld.
- **signpost_vulnerable isn't triggered by financial difficulty in 25 of 27.** It is planned only when the customer
  is vulnerable.
- **Other observations:** some PAMs drop the `pwal_amount > 0` condition, so `pay_pwal` is planned with £0 (seen in
  N02). Invented slots differ between runs.

---

## 14. Evidence binding evaluation

**Code:** `agents/resolution_agent/binding_check.py`, `binding_judge.md`, `binding_calibration.yaml`, `parser.py`
(builds the `evidence_binding` view); report `src/reporting/binding_report.py`; suite `binding`.

### 14.1 What can go wrong, and what matters

A **confirmed** value is **not asked**, so a wrong confirm skips a question and the decision rests on weak evidence.
That is the only way binding can harm a customer. A gap is always safe, because the colleague is asked. An
inferred value is asked anyway.

| Risk | Example | Harm |
|---|---|---|
| False confirm | "enough money" or "CPA block" confirmed from a hedged reason or a customer claim | A question is skipped; wrong decision |
| Wrong value from a fact | 058 read as 59; balance compared the wrong way | Wrong route or decision |
| Silence read as "no" | no record, so "repeat complainer = false" confirmed | A Drop to BAU check is skipped |
| Over-reading | "Translation Required" read as vulnerable | Out-of-scope actions added |
| Unstable | same case, different bindings across runs | Inconsistent questions and decisions |
| Missed confirm | balance in the data, but left as a gap | One extra question (low harm) |

### 14.2 Why there is no answer key

The facts, and how many there are, change with every case and every set of test data, so a per-case key doesn't
scale. Each binding only has to be **true to the evidence the agent had**. That can be checked from the trace alone,
using `accepted_case` (every item the binder saw), the domain pack (each fact's description, including made-up
facts) and the bindings. Whether the evidence itself is right belongs to the upstream agents' evaluation.

### 14.3 The three metrics

| # | Metric | How | Result |
|---|---|---|---|
| 1 | `binding_reliability`, **Evidence & status reliability** | **Code.** Every cited id exists in `accepted_case`. The status follows the agent's own rule from the kinds of the cited items: a fact → confirmed, claims only → inferred, unknown / a gap cited / nothing → gap. Colleague answers are skipped | **Gate** (threshold 1.0). Catches agent code regressions |
| 2 | `binding_confirmed`, **Confirmed value correctness** | Only for **confirmed** values. **Code for figures:** decline code (the "Decline code" figure or the card's complaint rows); funds (balance at the decline ≥ amount, equal = enough); debit card (DEB / "debit card"). **Otherwise a blind LLM judge** (CorteX) | **Gate** (0 wrong allowed) |
| 3 | **Binding consistency** | **Code.** Each fact's value and status across REPS; rows that change are tinted in the Consistency tab (`binding_facts` in `consistency.report`) | **Watch**, not gated |

### 14.4 How the judge is kept honest

1. **Blind:** it sees only the fact's pack description, its allowed values and the cited **fact** items. It never
   sees the agent's value, status or rationale.
2. It answers `{"basis": "stated" | "hedged" | "not_stated", "value", "item_id", "quote"}`. **Code** compares the
   value with the agent's: stated + same → SUPPORTED; hedged → HEDGED; not stated → NOT_SUPPORTED; a different value
   → CONTRADICTED. Anything but SUPPORTED fails.
3. **Quote check:** the quote must appear word for word in the named item. Otherwise it is retried, up to 3 times.
   After that → ERROR, never a pass.
4. **Cache:** accepted answers are kept in `outputs/lookups/binding_judge/`, so re-runs and OFFLINE=1 reuse them.
5. **Calibration first:** `make binding-calibrate` runs the judge on 12 fixed item/fact pairs with known answers.
   Examples: a hedged CPA reason → hedged; "Translation Required" → not vulnerable; an empty record → not "no".
   Trust the judge's verdicts only when it gets all 12 right.
6. **Judges off** (`JUDGES=0`): only the figure checks run; values that need the judge are SKIP.

### 14.5 Item kinds the evaluator assumes (observed in 0.5.2 traces)

Derived items carry their own `kind`. Fact Find records and Analysis cards are facts. `presentation` and `claim:N`
are claims. `gap:N` is a gap. **VERIFY against `case.py` once** if the agent changes.

### 14.6 What isn't scored, and why

| Not scored | Why |
|---|---|
| Gaps and inferred values | always asked (inferred → gap in the context) |
| Money amounts (PWAL, redress, D&I) | the colleague always enters them |
| Colleague answers | code just copies them |
| Coverage % / an overall "binding accuracy" % | coverage is 100% by design; an overall % hides the one harmful error |
| Missed confirms | they only cost an extra question; add later if question counts matter |

### 14.7 Fault labels

Each failure is labelled **Binder**, or **Intake** when the cited fact itself looks built wrongly. For example, two
payment facts sharing one transaction ID (E05 `payment:2`) appear as a "Case intake" note.

### 14.8 Report

- **Overview:** "X of Y runs bind every fact correctly", plus which facts are bound wrongly and how often.
- **Per case:** a verdict line, then one row per fact: fact | agent's value | status (Confirmed = not asked,
  Inferred / Gap = asked) | cited items | checked by (Rule / Python / LLM judge) | result. Then the "Case intake"
  notes and the "Raise with SME" points.
- **Consistency:** each run's verdict, then each fact's `value (status)` per run.

---

## 15. Findings so far

### 15.1 Evidence binding (manual runs and traces, Dec 2026)

| Case | Finding | Label |
|---|---|---|
| E04 NC10012537 | Funds confirmed from a balance of £41,812.18 against £50; code 058 confirmed; the hedged CPA reason stayed unknown and was asked | **PASS**, a good example |
| E02 NC10012535 | Debit card and code 058 confirmed from `payment:1`; funds a gap because the balance isn't in the INT data | PASS (data gap) |
| E05 NC10012538 | Standalone run: debit card, code and funds (£36.48 < £200) confirmed; CPA, third party, repeat and service asked | PASS |
| E05 NC10012538 | **Vulnerable flips:** confirmed **true** from "Translation Required" in the workflow run, **unknown** in the standalone run (same data) | Unstable + over-read |
| E05 NC10012538 | `payment:2` has the same time and transaction ID as `payment:1` (should be 01:34 / a different ID) | **Intake** defect |
| E05 NC10012538 | The overdraft-fee complaint is merged into the single issue `I1`; no fact covers it | Note (issue handling) |
| N02 NC10012528 | Third party left as a gap and asked, although a 3P mandate / attorney relationship is on file | Missed confirm (CJM: does it count as proof?) |
| NC10012212 | Vulnerable confirmed true from "Translation Required" | Over-read |
| NC10012206 (older build) | CPA block confirmed from the hedged reason | False confirm (older build) |
| Debit card used | Confirmed by citing a **whole Analysis card**; the value was right, but this shows a card counts as a fact, so a hedged line inside a card could confirm | Risk; covered by metric 2 |

### 15.2 Downstream and functional (outside binding, for context)

- PWAL £25 in the RA plan but `pwal_amount = null` handed to Fulfilment (NC10012212).
- Reviewer recorded as the SSO user id.
- Internal ids (`P1`, `payment:1`) shown in the UI.
- Complaint summary leaks model text, or is empty.
- The explanation says "decline code 58 or 59" instead of the actual code.
- The CPA question was sometimes asked when funds were short (NC10012534 run 1).
- The fulfilment planner failed repeatably on E03; N01 failed on a test-data address gap.

---

## 16. Test data

| Suite | Cases | Purpose |
|---|---|---|
| `pam` | `testdata/pam/TC_001–TC_006` (release cases from the Confluence test-data page) | PAM checks |
| `binding` | `testdata/binding/TC_E01–TC_E05` (NC10012534–NC10012538), `TC_N01` (NC10012525), `TC_N02` (NC10012528) | Evidence binding |
| `sanity` | `testdata/sanity/TC_001` | Connectivity |

What the binding cases exercise:
- balance present and short (E05);
- balance present and enough (E04);
- balance missing (E01–E03 until INT is updated);
- hedged reason (all);
- support need that isn't a vulnerability (E05);
- third-party wording only (N01) and a third-party mandate (N02).

**Still needed:** a case with the balance **equal** to the payment, and a case where the customer's claim
contradicts the data ("I had enough money" with a lower balance).

Test cases hold only a `complaint_reference`. The client fetches everything else live. Traces are git-ignored, so
run once live before `OFFLINE=1`.

---

## 17. How to run

```sh
make run AGENT=resolution_agent SUITE=pam JUDGES=0                 # PAM checks, live
make run AGENT=resolution_agent SUITE=pam REPS=5 JUDGES=0          # PAM consistency
make binding-calibrate                                             # the binding judge on known answers (CorteX)
make run AGENT=resolution_agent SUITE=binding JUDGES=1             # evidence binding, live
make run AGENT=resolution_agent SUITE=binding REPS=5 JUDGES=1      # binding consistency
make run AGENT=resolution_agent SUITE=binding OFFLINE=1            # replay saved traces
make report AGENT=resolution_agent SUITE=binding                   # self-contained HTML report
make dashboard                                                     # Streamlit dashboard
make test                                                          # pytest
```

Environment: `env/.env.resolution_agent` (`RESOLUTION_AGENT_BASE_URL`, `COMPLAINTS_WORKFLOW_*`) and the CorteX
settings for judges.

---

## 18. Open questions and next steps

**For the CJM / SME**
1. Service complaint + insufficient funds: Drop to BAU, or Not upheld with the service part handled separately?
2. Enough money + no CPA block (row 9): Upheld or Drop to BAU?
3. CPA block + insufficient funds: Drop to BAU or Not upheld?
4. Is "Translation Required" a vulnerability? (The evaluator assumes **no**.)
5. Equal balance: enough money? (The evaluator assumes **yes**; the pack says "greater than".)
6. Does a 3P mandate / attorney record prove a third-party complaint (N02)?

**For the agent team**
- Add a service-complaint path (parked to next quarter), financial-difficulty signposting, and a `pwal_amount > 0`
  condition on PWAL.
- Fix intake matching of two declines on the same day (E05 `payment:2`).
- Confirm what `resolution_agent_result.confirmed` should list.

**For this repo**
1. Run `make binding-calibrate`, then the `binding` suite with REPS=5, and review the report.
2. Add the equal-balance and claim-vs-fact cases.
3. Later: automate the answers run (auto-answer the questions from the test case) for outcome correctness and
   hand-off checks. Then the sub-query privacy check (code) and issue-statement faithfulness (LLM judge).

---

## 19. Glossary

| Term | Meaning |
|---|---|
| PAM | Procedure Application Model: decision rules (slots, paths, branches) the LLM builds from Athena pages |
| CAM | Case Adjudication Model: bindings + path evaluations + position for one case |
| Slot / predicate | A fact the rules need (e.g. `third_party_complaint`); also the question key |
| Binding | A slot's value for this case, with status confirmed / inferred / gap / human_provided |
| Fact / Claim / Gap | Evidence kinds; only facts (and colleague answers) can decide |
| Drop to BAU | Hand back to the colleague's usual process; no suggested decision |
| PWAL | Payment Without Admission of Liability: a goodwill payment possible with Not upheld |
| D&I | Distress and inconvenience payment (Upheld) |
| CPA | Continuous Payment Authority: a recurring card payment that can be blocked |
| Decline code 58/59 | Card-system codes that can mean insufficient funds (or a CPA block) |
| Case run / Answers run | First call (asks questions) / second call (decides, builds the plan) |
| Context | `ResolutionContext` returned by the case run; sent back unchanged |
| Fulfilment plan | The final RA output after approval, consumed by the Fulfilment Agent |
| KA | Knowledge Agent: embedded Athena search |
| CJM | The business owner who signs off the expected decision table |
