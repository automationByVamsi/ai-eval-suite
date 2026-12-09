# Complaints Workflow — end to end

One test case = one Complaints Workflow session, from complaint reference to customer letter.
The framework plays the complaint manager, then judges **every stage** from that one session trace.
No extra API calls: the trace holds every tool call, its response, and every agent's state.

```
complaint ref → Fact Find → Analysis → Resolution Agent → (answers) → decision → Fulfilment → letter + email
```

## Run it

```bash
make run    AGENT=complaints_workflow SUITE=e2e                  # live: run the journey, judge every stage
make report AGENT=complaints_workflow SUITE=e2e                  # the last run as one HTML file to share
make run    AGENT=complaints_workflow SUITE=e2e FLAGS=--offline  # judge the saved traces again, no agent call
make run    AGENT=complaints_workflow SUITE=smoke                # journey + outcome checks only, no judges
```

Settings (`env/.env` or `env/.env.complaints_workflow`):

| Variable | What |
|---|---|
| `COMPLAINTS_WORKFLOW_BASE_URL` | Complaints Workflow ADK server (required) |
| `COMPLAINTS_WORKFLOW_CASE_HANDLER_NAME` | sent as `custom_metadata.caseHandlerName`, as the UI does; the letter step fails without it (default `Eval Tester`) |
| `COMPLAINTS_WORKFLOW_USER_ID`, `_APP_NAME`, `_BASE_PATH` | optional |

The letter is a PDF: reading it needs `pypdf` (`uv add pypdf` once). Without it the `letter_readable`
check fails and the letter judges are skipped.

## Test case

`testdata/e2e/E2E_001_NC10012534.json`:

| Key | What |
|---|---|
| `input.complaint_reference` | the Nucleus complaint to run |
| `input.e2e.answers` | answers by question key. Yes/no as `true`/`false`, numbers as numbers |
| `input.e2e.facts` | the scenario in plain English, for questions the answers don't cover |
| `input.e2e.llm_fallback` | `true` = let an LLM answer unknown questions from `facts` (flagged in the trace) |
| `input.e2e.colleague_extension` | sent when accepting the decision |
| `expected.outcome`, `expected.pwal_amount` | checked by `outcome_correct`, `pwal_correct` |

## When the questions change

The Resolution Agent's questions come from the procedure it reads, so they can change. Each shown
question is answered from, in order:

1. `answers`, by its key
2. `question_aliases.yaml` — a known variant of an answer's key
3. the LLM, from `facts` (only with `llm_fallback: true`), choosing from the question's own options

Otherwise the run stops with `UNANSWERABLE_QUESTION`. Questions not answered by their own key are listed
in the trace (`e2e_questions`, `e2e_unknown_questions`) and counted by the `no_question_drift`
diagnostic. Seen a new key? Add it to `question_aliases.yaml`.

## What is measured

LLM judges (criteria in `metric_library.yaml`; inputs in `agent.yaml`):

| Stage | Judge | Engine | Question |
|---|---|---|---|
| Fact Find | `factfind_display_faithfulness` | DeepEval GEval | What the colleague sees matches what the systems returned |
| Fact Find | `complaint_summary_faithfulness` | DeepEval Summarization | Summary bullets are faithful to the complaint |
| Analysis | `complaint_claim_extraction` | DeepEval GEval | Claims and complained-about transactions extracted correctly |
| Analysis | `transaction_match_judgement` | DeepEval GEval | Right transaction chosen from the candidates, or correctly none |
| Analysis | `analysis_narrative_grounding` | Pegasus Hallucination | Insight cards supported by the analysis results |
| Resolution | `retrieval_relevance` | DeepEval Contextual Relevancy | Procedure pages retrieved fit the complaint |
| Resolution | `question_quality` | DeepEval GEval | Questions needed, clear, not already answered by the data |
| Resolution | `decision_soundness` | DeepEval GEval | Decision and rationale follow from the answers and the rules |
| Fulfilment | `letter_claim_grounding` | DeepEval GEval | Every claim in the letter is supported |
| Fulfilment | `letter_explains_decision` | DeepEval GEval | Letter gives the same outcome and reason, without contradictions |
| Fulfilment | `responds_to_customer_ask` | Pegasus Response Alignment | Letter answers what the customer asked |
| Fulfilment | `email_matches_letter` | DeepEval GEval | Email agrees with the letter |
| Journey | `e2e_story_consistency` | DeepEval GEval | Summary, analysis, decision and letter tell one story |

Deterministic checks (`checks.yaml`), only where there is one right answer:
`no_pipeline_error`, `e2e_run_completed`, `letter_readable`, `outcome_correct`, `pwal_correct`.
Diagnostics (shown, never fail): `no_question_drift`, `decision_backed_by_system_data`,
`analysis_within_60s`, `resolution_within_180s`. The PAM metrics stay in the Resolution Agent's suites.

Not yet: a transcript-summary judge (no trace with transcripts yet) and token/cost targets (the trace's
`cost_summary` covers one small LLM call only).

## Files

| File | What |
|---|---|
| `client.py`, `e2e.py` | plays the complaint manager over the ADK API, saves the whole session as the trace |
| `parser.py` | letter text (PDF), email text, and judge inputs that combine several values |
| `fields.yaml` | every value read from the trace, by stage |
| `checks.yaml` | deterministic checks |
| `question_aliases.yaml` | renamed question keys |
