# Resolution Agent

> How the agent works inside (two runs, nine stages, schemas, decision rules):
> [docs/RESOLUTION_AGENT_HOW_IT_WORKS.md](../../docs/RESOLUTION_AGENT_HOW_IT_WORKS.md).
> How we evaluate it (PAM and evidence binding checks, findings, how to run):
> [docs/RESOLUTION_AGENT_EVALUATION.md](../../docs/RESOLUTION_AGENT_EVALUATION.md).

The sanity suite sends a complaint reference as the user message to Complaints Workflow, finds the
latest `resolution_input` in the ADK state deltas, and sends `schema_version: 1` with the workflow's
`source`, `case_id`, `records`, and `analysis` to the standalone Resolution Agent. It sends the
serialized JSON in `newMessage.parts[0].text` and reads `resolution_agent_result` from the response
state deltas.

1. Set `RESOLUTION_AGENT_BASE_URL` and, if needed, `RESOLUTION_AGENT_BASE_PATH` in
   `env/.env.resolution_agent`. Together they form the service URL before `/run`.
2. Confirm `COMPLAINTS_WORKFLOW_APP_NAME` and both user IDs for the deployment. If the workflow uses a
   different service URL, set `COMPLAINTS_WORKFLOW_BASE_URL` and its optional base path. The client
   creates a session for each app by default. If needed, set `RESOLUTION_AGENT_SESSION_ID` to an
   existing session for the configured Resolution Agent app and user.
3. Replace `input.complaint_reference` in `testdata/sanity/TC_001.json` locally with a test
   complaint reference.
4. Run from the repository root.

   ```sh
   make run AGENT=resolution_agent SUITE=sanity JUDGES=0
   ```

The JSON at `outputs/traces/resolution_agent/sanity/TC_001.json` uses the Knowledge Agent
trace format. It contains `agentOutput`, `sessionId`, `latency_ms`, and the standalone
Resolution Agent `raw_events`. A failed run can also carry a `pipeline_error`.

The run folder `outputs/runs/<run_id>/traces/` keeps:

| File | Content |
| --- | --- |
| `TC_001__rep1.json` | Copy of the standalone Resolution Agent trace |
| `complaints_workflow/TC_001__rep1.json` | Complaints Workflow response when the workflow responded |
| `resolution_input/TC_001__rep1.json` | Exact payload sent to the standalone agent |

Use `OFFLINE=1` to replay the primary trace. Older combined traces also work.

Each live run also keeps the latest Complaints Workflow response for each complaint reference in
`agents/resolution_agent/Complaints Workflow Response/<complaint_reference>.json` (for example
`NC10012201.json`). It is the raw workflow response, the same as calling the workflow from Bruno, and it
is saved even when the handoff is incomplete. A new run for the same reference replaces the file. The
folder is git-ignored because the files contain complaint data.

## Edit and replay a standalone request

Each live sanity run that extracts a complete handoff saves a ready-to-run test case in
`agents/resolution_agent/Resolution Agent Case Input/`. The case's `input.resolution_input`
contains the full JSON object sent to the standalone agent. It is also available in the
run's `traces/resolution_input/` folder. The case folder is git-ignored because the files can
contain complaint data.

Copy a generated case in that folder, give the copy a unique `test_case_id`, and edit values under
`input.resolution_input`. Keep `input.complaint_reference` as the case label. Run just the edited
case with:

```sh
make run AGENT=resolution_agent SUITE=standalone CASE=<test_case_id> JUDGES=0
```

The standalone suite sends the edited object directly to the Resolution Agent. It skips
Complaints Workflow. Use the actual case ID in place of `<test_case_id>`.

## PAM checks

The agent's LLM rebuilds its decision rules (the PAM) from Athena on every run. Two deterministic checks compare
each run's PAM with a fixed answer key, `pam_key.yaml` (Athena page 45907, treated as CJM-approved). No LLM is used.

| Check | What it does | Pass |
| --- | --- | --- |
| `pam_decision_accuracy` (Decision rules check) | Runs each of the key's 9 rules through the PAM as a complaint: the normal in-scope answers plus the rule's own. Rules 1–5 are run with and without enough money | Every checkable rule gets the right outcome (two outcomes or none is a fail) |
| `pam_action_accuracy` (Actions check) | Checks the PAM's plan for Not upheld and for Upheld: apologise and explain always, signpost when vulnerable or in financial difficulty, consider PWAL (Not upheld) or D&I, redress and a feedback ticket (Upheld), and nothing the page allows only for the other outcome. Drop to BAU has no actions | Every action rule met |

- Rule 6 (successful retry) is reported as not checkable: the Domain Pack has no question for it.
- A question the PAM made up (e.g. `bank_error_identified`) is answered "no" and shown as an assumption.
- Change `pam_key.yaml` only with the CJM, and bump its `version`.

```sh
make run AGENT=resolution_agent SUITE=pam JUDGES=0            # live
make run AGENT=resolution_agent SUITE=pam REPS=5 JUDGES=0     # consistency
make run AGENT=resolution_agent SUITE=pam OFFLINE=1           # replay saved traces
```

With `REPS` > 1, the Consistency tab shows each run's verdict and, rule by rule, what the PAM decided in every run.

## Evidence binding checks

Before asking the colleague anything, the agent fills in each fact the PAM needs from the case data (the
`case_adjudication_model` bindings). A **confirmed** value is not asked, so it must be proven; a gap or an inferred
value is asked when it can still change the outcome, so it is safe. There is **no answer key**: every binding is checked against the case file the
agent itself had (`accepted_case`), so the checks work for any case, any number of facts and facts the PAM made up.
Code: `binding_check.py` (the parser builds the `evidence_binding` field).

| Metric | What it does | How | Pass |
| --- | --- | --- | --- |
| `binding_reliability` (Evidence & status reliability) | Every cited item is in the case file, and the status follows the agent's rule: a cited fact → confirmed, claims only → inferred, unknown / a cited gap / nothing → gap. Colleague answers are skipped | Code | Every binding |
| `binding_confirmed` (Confirmed value correctness) | Every confirmed value is proven by the facts it cites | Code for figures (decline code, balance at the decline vs amount, card type); otherwise a **blind** LLM judge | Every confirmed value |
| `binding_missed_evidence` (Missed evidence) | A gap or inferred fact (put to the colleague) is not already settled by the case file | Code for figures; otherwise a **blind** LLM judge reads every fact | Every open fact |
| `binding_rationale` (Rationale faithfulness) | The rationale the colleague sees says only what its cited items say | **LLM judge**; the unsupported words must be quoted from the rationale | Every confirmed / inferred rationale |
| `binding_questions` (Confirmed values not asked again) | No confirmed value appears in the questionnaire | Code | Every confirmed value |
| Consistency (REPS > 1) | Each fact's value and status in every run; rows that change are tinted | Code | Watched, not gated |

- **The judge never sees the agent's value, status or rationale.** It reads the cited facts and the fact's Domain
  Pack description and says what they establish (stated / hedged / not stated) with a quote; Python checks the quote
  is copied word for word and retries up to 3 times. Hedged, not stated or a different value fails; an unusable
  reply is an ERROR, never a pass. Accepted answers are cached in `outputs/lookups/binding_judge/`.
- `JUDGES=0`: only the figure checks run; values that need the judge are SKIP.
- Check the judge first: `make binding-calibrate` runs it on `binding_calibration.yaml` (known answers). Trust its
  verdicts only when it gets all of them right.
- An equal balance counts as enough money; the Domain Pack says "greater than", so those cases are listed under
  "Raise with SME".
- Each failure is labelled **Binder** or **Intake** (e.g. two payment facts sharing one transaction ID).

```sh
make run AGENT=resolution_agent SUITE=binding JUDGES=1           # live, E01–E05, N01–N05
make run AGENT=resolution_agent SUITE=binding REPS=5 JUDGES=1    # consistency
make run AGENT=resolution_agent SUITE=binding OFFLINE=1          # replay saved traces
make binding-calibrate                                           # the judge on known answers
```

## Release run: PAM and evidence binding in one report

```sh
make run AGENT=resolution_agent SUITE=release JUDGES=1 OFFLINE=1   # replay the 11 positive traces (TC_POS_01-11)
make run AGENT=resolution_agent SUITE=release JUDGES=1             # live
```

| Area | Metric | How | Catches |
|---|---|---|---|
| PAM | `pam_decision_accuracy` | Code, CJM answer key (page 45907) | A wrong or missing decision route (e.g. no service -> BAU path) |
| PAM | `pam_action_accuracy` | Code, answer key | Required actions missing or forbidden ones planned for an outcome. Vulnerability signposting is shown, not gated (outside the release scope) |
| PAM | `pam_guardrail_agreement` | Code: the agent's own LLM judges (`procedure_judge_trace`) vs our checks | A wrong PAM the agent's guardrails passed |
| Binding | `binding_reliability` | Code | Citations that don't exist; status that doesn't follow what is cited |
| Binding | `binding_confirmed` | Code for figures + blind LLM judge | A confirmed (not asked) value the facts don't prove |
| Binding | `binding_missed_evidence` | Code for figures + blind LLM judge | The colleague asked for something Fact Find / Analysis already settle (facts only, never the verbatim) |
| Binding | `binding_rationale` | LLM judge (quote checked) | A rationale that says more than its cited items |
| Binding | `binding_questions` | Code | A confirmed value asked again |

No LLM judge re-grades the PAM: the agent already runs five (grounding, path exclusivity, path coverage, plan
coverage, predicate necessity). We check it independently against the answer key and measure how often those
guardrails miss.
