# Resolution Agent – how we evaluate it

> **What this is:** the evaluation principles, the PAM checks, the evidence binding checks, findings so far, test
> data, how to run and open questions. Read [RESOLUTION_AGENT_HOW_IT_WORKS.md](RESOLUTION_AGENT_HOW_IT_WORKS.md)
> first: it explains the agent's stages, schemas and rules that these checks rely on.
>
> **Who this is for:** the SDET who owns the evaluation, and an AI coding assistant (GitHub Copilot in VS Code)
> working in this repo. Written 11 Dec 2026.

## Contents

- [0. Rules for working in this repo](#0-rules-for-working-in-this-repo)
- [1. Evaluation approach](#1-evaluation-approach)
- [2. PAM evaluation](#2-pam-evaluation)
- [3. Evidence binding evaluation](#3-evidence-binding-evaluation)
- [4. Findings so far](#4-findings-so-far)
- [5. Test data](#5-test-data)
- [6. How to run](#6-how-to-run)
- [7. Open questions and next steps](#7-open-questions-and-next-steps)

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

## 1. Evaluation approach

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

## 2. PAM evaluation

**Code:** `agents/resolution_agent/pam_check.py`; answer key `pam_key.yaml`; report `src/reporting/pam_report.py`,
`pam_consistency.py`; suite `pam`.

### 2.1 The answer key (`pam_key.yaml`, scope `athena-45907`, version 1)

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

### 2.2 The two checks (both deterministic, threshold 1.0)

| Metric | What it does | Pass |
|---|---|---|
| `pam_decision_accuracy` (Decision rules check) | Each key rule is run through the PAM's decision paths as a complaint: the "normal" in-scope answers, changed only by the rule's own answer. Rules 1–5 run with and without enough money. A path fires when all its conditions hold | Every checkable rule gets the right outcome. Two outcomes or none = fail |
| `pam_action_accuracy` (Actions check) | For each outcome the PAM decides, it builds a complaint that reaches that outcome, collects the branches that apply, and checks always / when / consider / never | Every action rule met |

- A question the PAM made up (e.g. `bank_error_identified`) is answered "no" and shown as an assumption.
- **Consistency (REPS > 1):** a case is consistent when both checks pass in every run. The Consistency tab shows
  each rule's outcome and each action per run, tinted when it changes, plus the PAM itself per run.

### 2.3 What was tried and dropped, and why

- **All-combinations check** (every slot combination, e.g. 256 rows): it flagged combinations that can't happen in
  a real case, so it proved nothing. The real findings fall on table rows 4 and 9.
- **LLM-drafted answer and plan keys** (CorteX, `PAM_DRAFT`): unreviewed keys made fails ambiguous and left 5 of
  18 cases unscored.
- **The agent's own judge confidence as a metric:** it scored nearly every PAM 1.0 / HIGH, including PAMs with real
  faults (it missed issues in 31 of 34 PAMs in the 45-run study).
- **Later, for many Athena pages:** an LLM proposes only *differences* from the approved table, quoted, pending CJM
  approval, and unscored until approved.

### 2.4 Results (9 Dec run, 27 PAMs, replayed)

- **Rule 4 (service complaint) wrong in 10 of 27.** The PAM has no "service → BAU" path, so a service complaint can
  be closed as Not upheld. This is **parked to next quarter** after discussion with the agent's lead data
  scientist.
- **Rule 9 (enough money, no CPA) wrong in 4 of 27.** In those PAMs it gives Not upheld.
- **signpost_vulnerable isn't triggered by financial difficulty in 25 of 27.** It is planned only when the customer
  is vulnerable.
- **Other observations:** some PAMs drop the `pwal_amount > 0` condition, so `pay_pwal` is planned with £0 (seen in
  N02). Invented slots differ between runs.

---

## 3. Evidence binding evaluation

**Code:** `agents/resolution_agent/binding_check.py`, `binding_judge.md`, `binding_calibration.yaml`, `parser.py`
(builds the `evidence_binding` view); report `src/reporting/binding_report.py`; suite `binding`.

### 3.1 What can go wrong, and what matters

A **confirmed** value is **not asked**, so a wrong confirm skips a question and the decision rests on weak evidence.
That is the only way binding can harm a customer. A gap or an inferred value is safe: it is asked whenever it can
still change the outcome (a gap that can't, such as the CPA block when funds were short, is not asked). Two cheaper
faults are also gated, because colleagues see them: a fact the case file already settles left as a gap and asked,
a rationale that says more than its evidence, and a confirmed value asked again.

| Risk | Example | Harm |
|---|---|---|
| False confirm | "enough money" or "CPA block" confirmed from a hedged reason or a customer claim | A question is skipped; wrong decision |
| Wrong value from a fact | 058 read as 59; balance compared the wrong way | Wrong route or decision |
| Silence read as "no" | no record, so "repeat complainer = false" confirmed | A Drop to BAU check is skipped |
| Over-reading | "Translation Required" read as vulnerable | Out-of-scope actions added |
| Unstable | same case, different bindings across runs | Inconsistent questions and decisions |
| Missed confirm | balance in the data, but left as a gap | One extra question (low harm) |

### 3.2 Why there is no answer key

The facts, and how many there are, change with every case and every set of test data, so a per-case key doesn't
scale. Each binding only has to be **true to the evidence the agent had**. That can be checked from the trace alone,
using `accepted_case` (every item the binder saw), the domain pack (each fact's description, including made-up
facts) and the bindings. Whether the evidence itself is right belongs to the upstream agents' evaluation.

### 3.3 The three metrics

| # | Metric | How | Result |
|---|---|---|---|
| 1 | `binding_reliability`, **Evidence & status reliability** | **Code.** Every cited id exists in `accepted_case`. The status follows the agent's own rule from the kinds of the cited items: a fact → confirmed, claims only → inferred, unknown / a gap cited / nothing → gap. Colleague answers are skipped | **Gate** (threshold 1.0). Catches agent code regressions |
| 2 | `binding_confirmed`, **Confirmed value correctness** | Only for **confirmed** values. **Code for figures:** decline code (the "Decline code" figure or the card's complaint rows); funds (balance at the decline ≥ amount, equal = enough); debit card (DEB / "debit card"). **Otherwise a blind LLM judge** (CorteX) | **Gate** (0 wrong allowed) |
| 3 | `binding_missed_evidence`, **Missed evidence** | A gap or inferred fact must not be settled by the case file already. **Code for figures** (decline code, payment method, balance vs amount; skipped when the figure is missing, e.g. no balance history); **otherwise a blind LLM judge** reads every fact (e.g. a third-party mandate in support needs, N02). Amounts the colleague sets are skipped | **Gate** (threshold 1.0) |
| 4 | `binding_rationale`, **Rationale faithfulness** | **LLM judge.** The rationale the colleague sees for a confirmed or inferred value says only what its cited items say: no invented figures, no overstatement ("may relate to" written as "was caused by"). The judge must quote the unsupported words from the rationale | **Gate** (threshold 1.0) |
| 5 | `binding_questions`, **Confirmed values not asked again** | **Code.** No confirmed slot appears in the questionnaire (`resolution_agent_result.questions`). The reverse isn't checked: a gap is asked only when it can still change the outcome | **Gate** (threshold 1.0) |
| 6 | **Binding consistency** | **Code.** Each fact's value and status across REPS; rows that change are tinted in the Consistency tab (`binding_facts` in `consistency.report`) | **Watch**, not gated |

### 3.4 How the judge is kept honest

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

### 3.5 Item kinds the evaluator assumes (observed in 0.5.2 traces)

Derived items carry their own `kind`. Fact Find records and Analysis cards are facts. `presentation` and `claim:N`
are claims. `gap:N` is a gap. **VERIFY against `case.py` once** if the agent changes.

### 3.6 What isn't scored, and why

| Not scored | Why |
|---|---|
| Gaps and inferred values | always asked (inferred → gap in the context) |
| Money amounts (PWAL, redress, D&I) | the colleague always enters them |
| Colleague answers | code just copies them |
| Coverage % / an overall "binding accuracy" % | coverage is 100% by design; an overall % hides the one harmful error |

### 3.7 Fault labels

Each failure is labelled **Binder**, or **Intake** when the cited fact itself looks built wrongly. For example, two
payment facts sharing one transaction ID (E05 `payment:2`) appear as a "Case intake" note.

### 3.8 Report

- **Overview:** "X of Y runs bind every fact correctly", plus which facts are bound wrongly and how often.
- **Per case:** a verdict line, then one row per fact: fact | agent's value | status (Confirmed = not asked,
  Inferred / Gap = asked) | cited items | checked by (Rule / Python / LLM judge) | result. Then the "Case intake"
  notes and the "Raise with SME" points.
- **Consistency:** each run's verdict, then each fact's `value (status)` per run.

---

## 4. Findings so far

### 4.1 Evidence binding (manual runs and traces, Dec 2026)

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

### 4.2 Downstream and functional (outside binding, for context)

- PWAL £25 in the RA plan but `pwal_amount = null` handed to Fulfilment (NC10012212).
- Reviewer recorded as the SSO user id.
- Internal ids (`P1`, `payment:1`) shown in the UI.
- Complaint summary leaks model text, or is empty.
- The explanation says "decline code 58 or 59" instead of the actual code.
- The CPA question was sometimes asked when funds were short (NC10012534 run 1).
- The fulfilment planner failed repeatably on E03; N01 failed on a test-data address gap.

---

## 5. Test data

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

## 6. How to run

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

## 7. Open questions and next steps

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

