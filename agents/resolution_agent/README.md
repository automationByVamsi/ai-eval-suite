# Resolution Agent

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

## End-to-end run (answering as the complaint manager)

The `e2e` suite runs one Complaints Workflow session from complaint reference to letter, sending
the same messages the UI sends:

1. the complaint reference (Fact Find, Analysis, Resolution Agent case run)
2. `resolution-answers`: answers to the questions the UI would show, taken from `input.e2e.answers`
   (yes/no as JSON `true`/`false`, numbers as numbers). Each question's `appears_when` rule decides
   whether it is shown.
3. `accept-suggested-decision`, with `input.e2e.colleague_extension`
4. `confirm-customer-communications` (letter and email)

Then it reads the whole session back (`GET /apps/{app}/users/{user}/sessions/{id}`), so the trace
holds every agent's state. A shown question with no answer stops the run with
`UNANSWERABLE_QUESTION`. Answers that weren't asked are listed in `e2e_unused_answers`.

```bash
make run AGENT=resolution_agent SUITE=e2e JUDGES=0
```

Sample case: `testdata/e2e/E2E_001_NC10012534.json`. The trace is saved under
`outputs/traces/resolution_agent/e2e/`. `agentOutput` shows the route, outcome, PWAL, fulfilment
status and whether a letter was made. Every request carries `custom_metadata.caseHandlerName`, as the UI's does (the letter step fails
without it): set `COMPLAINTS_WORKFLOW_CASE_HANDLER_NAME` (default `Eval Tester`).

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

## M01 — PAM Decision Logic Correctness

Run the metric against a saved sanity trace for the same test case ID.

```sh
make run AGENT=resolution_agent SUITE=pam CASE=TC_001 OFFLINE=1 JUDGES=0
make dashboard
```

The metric uses the standalone trace's `state.procedure_application_model`. The
`pam` and `pam_full` suites read the 6 release cases in `testdata/pam/` (each needs only
`input.complaint_reference`; the answer key is drafted automatically, see below) and replay
traces saved under `outputs/traces/resolution_agent/pam/` when run with `OFFLINE=1`.

Enter each rule under `expected.pam_scenarios` with a unique `id`, a boolean `critical`,
and `predicates` keyed by the corresponding PAM slot. An optional `predicate_mappings`
object can map a PAM slot ID to a reviewed scenario predicate key. Supported operators are
`equals`, `not_equals`, `in`, and `not_in`. Conditions in a path are evaluated together.
For partial inputs, M01 can check all completions of up to eight missing predicates
defined as Boolean in the Domain Pack. It scores the scenario when every completion
has an applicable path and produces the same outcome. The report records the
number of completions and possible path IDs. Unsupported or unresolved cases remain
non-evaluable.

The score is the proportion of evaluable scenarios with the expected outcome. Pass
requires a score of at least 95%, full scenario coverage, and zero critical failures.
The Streamlit case view shows the metric verdict and a scenario table with matched paths
and reasons. M01 runs locally and requires no judge model or credentials.

### Draft and reuse an Athena answer key

The PAM suite can prepare a missing draft as part of a normal run:

```sh
make run AGENT=resolution_agent SUITE=pam CASE=TC_001 OFFLINE=1 PAM_DRAFT=1
```

The `pam` and `pam_full` suites use the sanity test cases, so a case needs only
`input.complaint_reference`. Without `expected.pam_scope`, the key is named after the
anchor Athena page, for example `athena-45907`. Set `expected.pam_scope` to override it. You can also set
`expected.pam_issue` to a generalized issue description to send to CorteX in place
of the trace issue. Omit `OFFLINE=1` to call the agents and draft from the new trace
in the same run.

With `PAM_DRAFT=1` and LLM calls enabled, the suite derives a key only when no
matching key exists. It saves the key under `outputs/pam-keys/` and scores eligible scenarios in the same run. A separate CorteX request checks
relevance, grounding, material conditions, predicate semantics, and the expected
outcome. Both requests exclude the generated PAM and the actual case outcome.
The validator also checks citation sections, Domain Pack values, and condition
assignments in Python. Only scenarios that pass all checks are automatically
eligible. Rejected, ambiguous, and unmappable scenarios stay visible in the
coverage report. Full coverage remains required for a passing verdict.
Human review is optional, and can sample the generated key and judge reasons.

Cases with the same scope, Athena page snapshots, and Domain Pack reuse the cached
key. A different source snapshot or extraction prompt version requires regeneration.
`JUDGES=0` suppresses new CorteX calls while still allowing scoring with an existing key.

### Generate a draft explicitly

From the repository root, use the existing CorteX configuration to generate a draft
from a saved standalone trace. Supply a stable business scope shared by cases using
the same procedure. Use `--issue` to substitute a generalized issue statement when
the trace statement includes case-specific details. The request includes the selected
issue statement, Athena pages, and Domain Pack vocabulary. It excludes the generated
PAM, Procedure Judge feedback, and final complaint outcome.

```sh
uv run --frozen python -m src pam-draft \
  --trace outputs/traces/resolution_agent/sanity/TC_001.json \
  --scope debit-card-insufficient-funds \
  --issue "Treatment of an escalated debit card decline involving insufficient funds" \
  --out outputs/pam-keys/debit-card-insufficient-funds-v1.draft.json
```

To select a key prepared by the explicit command, replace inline
`expected.pam_scenarios` with the following. Paths are relative to the repository
root or absolute.

```json
{
  "expected": {
    "pam_scope": "debit-card-insufficient-funds",
    "pam_answer_key": "outputs/pam-keys/debit-card-insufficient-funds-v1.draft.json"
  }
}
```

Run the same offline `pam` suite. It records the chosen key and version in case details
and uses the validated scenarios without a CorteX call. Another case can select the same
key if its procedure scope, retrieved page set and content, and Domain Pack match. A
changed page set or pack requires a new extraction. Keep keys containing internal
page text in your approved workspace. The example `outputs/pam-keys/` is git-ignored.

## M02 — PAM agreement with Athena on every input combination

M01 tests a few scenarios. M02 tests every combination of inputs. The answer key
(prompt version 6) writes each Athena rule as code: `outcome`, `when` conditions in
the PAM's own format, and `unexpressed` conditions that no Domain Pack predicate can
represent. The key judge checks each rule's logic, and only rules that pass are used.

M02 then runs the PAM and the Athena rules on every combination of the predicates
they use: both Boolean values, every enum value, and numbers on and around each
boundary (for decline codes 58 and 59, that is 57, 58, 59 and 60). Each combination
lands in one bucket:

| Bucket | Meaning |
| --- | --- |
| `agree` | Same outcome |
| `disagree` | Different outcome: agent defect |
| `pam_missing` | Athena decides, no PAM path applies: coverage defect |
| `pam_conflict` | Two PAM paths give different outcomes: exclusivity defect |
| `pam_only` | The PAM decides where Athena is silent: check the source |
| `reference_conflict` | The Athena rules overlap: not scored |

The score is `agree` over all scored combinations. Pass requires 100%. The Athena rules must
decide, or explicitly leave undecided, at least 95% of the combinations. Otherwise M02
reports an error, because the key is incomplete.

Before a drafted key is saved, Python checks that every combination of its predicates
has a rule. If not, CorteX redrafts with the missing combinations, up to three attempts.
A key that stays incomplete is not saved, and the case reports why. The check reads
only the key and the Domain Pack, never the PAM. The report
also lists, per Athena rule, the predicates missing from or extra in the closest PAM
path, the Athena conditions with no predicate, and the PAM paths no rule confirmed.
M02 runs locally with no model calls.

Run M01 and M02 together with the `pam_full` suite. The `pam` suite is unchanged.

```sh
make run AGENT=resolution_agent SUITE=pam_full CASE=TC_001 OFFLINE=1 PAM_DRAFT=1
```

Keys drafted before prompt version 6 are regenerated automatically. Set
`PAM_JUDGE_MODEL` to use a different CorteX model for the key judge than for
drafting. Use `REPS` and more cases in the same `pam_scope` to measure consistency:
every PAM is scored against the same cached key.

### Consistency and the SME review sheet

Run each case several times live. Each run generates a new PAM, and M01 and M02 score it
against the cached key for that run's Athena pages.

```sh
make run AGENT=resolution_agent SUITE=pam_full REPS=5 PAM_DRAFT=1
make dashboard
make review-sheet AGENT=resolution_agent SUITE=pam_full
```

Do not use `OFFLINE=1` here: every run would replay the same saved trace. A case is
consistent when M01 and M02 pass in every run. The Consistency tab also reports how much
the retrieved Athena pages overlap between runs. The review sheet has one row per run,
with the pages and the PAM decision paths in plain English, for SMEs to mark.

### How M01 and M02 read special cases

Both metrics are plain Python. An LLM is used only to draft and check the answer key.

| Situation | M01 | M02 |
| --- | --- | --- |
| Athena leaves a case undecided (key rule or scenario with outcome null) | Not a test, listed as "undecided by Athena" | Counts as covered; a PAM decision there shows as "PAM decides, Athena silent" |
| An Athena condition has no Domain Pack predicate (`unexpressed`) | Scored, assuming the condition holds; the reason says so | Same |
| The PAM adds its own question (`proposed_predicates`) for such a condition | "Depends on PAM's own question", with the outcome for each answer; not scored | "Depends on a question the PAM added" when some answer gives Athena's outcome; not a defect |
| The PAM adds its own question anywhere else, and the outcome changes with it | Fail | Different outcome, missing path or conflicting paths |

The key judge's view of an undecided case is kept as a note and never blocks scoring. A cached
key made by an older version of the checks is renamed `*.stale-<time>.json` and redrafted when
`PAM_DRAFT=1`; without it the case reports that the key is out of date.
