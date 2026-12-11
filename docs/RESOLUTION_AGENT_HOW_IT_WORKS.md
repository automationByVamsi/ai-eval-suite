# Resolution Agent – how it works

> **What this is:** how the Resolution Agent works inside: its two runs, nine stages and seven LLM calls, the
> inputs, how intake turns a complaint into evidence, every state key and internal schema (PAM, bindings, plan,
> outputs), the coded decision rules, the domain pack, config and what a trace looks like.
>
> **Source of truth:** the `hive-resolution-agent` code on `main` (tag `0.5.2`, commit `2599529`), read file by
> file in Nov–Dec 2026, plus real case-run traces (Dec 2026). The agent's code wins whenever a document disagrees.
> **Markers:** `(observed)` = seen in traces, not read in code. `VERIFY` = check before relying on it. Written 11 Dec 2026.
>
> **How we evaluate it** (PAM and evidence binding checks, findings, how to run): [RESOLUTION_AGENT_EVALUATION.md](RESOLUTION_AGENT_EVALUATION.md).

## Contents

- [1. The Resolution Agent in plain English](#1-the-resolution-agent-in-plain-english)
- [2. MVP scope](#2-mvp-scope)
- [3. Architecture](#3-architecture)
- [4. Inputs](#4-inputs)
- [5. Case intake: how the payload becomes evidence](#5-case-intake-how-the-payload-becomes-evidence)
- [6. Session state and internal schemas](#6-session-state-and-internal-schemas)
- [7. Deterministic decision logic](#7-deterministic-decision-logic)
- [8. Outputs](#8-outputs)
- [9. Domain pack (`complaints` v0.1.3)](#9-domain-pack-complaints-v013)
- [10. Configuration and environment](#10-configuration-and-environment)
- [11. How a trace looks](#11-how-a-trace-looks)
- [12. Glossary](#12-glossary)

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

## 12. Glossary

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
