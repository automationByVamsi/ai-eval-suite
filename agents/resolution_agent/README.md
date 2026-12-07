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

The JSON at `outputs/traces/resolution_agent/sanity/TC_001.json` contains the complete CW event
array under `complaints_workflow.raw_events` and the complete standalone RA event array under
`raw_events`. The runner keeps a copy in `outputs/runs/<run_id>/traces/TC_001__rep1.json`.
If the workflow responds and the Resolution Agent call fails, the trace retains the workflow
response and records the failure. Use `OFFLINE=1` to replay a saved trace.

## Edit and replay a standalone request

Each live sanity run that extracts a complete handoff saves a ready-to-run test case in
`agents/resolution_agent/Resolution Agent Case Input/`. The case's `input.resolution_input`
contains the full JSON object sent to the standalone agent. It is also available as
`resolution_input` in the saved trace. The case folder is git-ignored because the files can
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
`pam` suite reads the answer key in `testdata/pam/` and reuses the saved `sanity` traces.
The bundled TC_001 scenario is illustrative and reports incomplete until an independent
reviewer approves the Athena rule, fills in its document ID and section, and verifies
the predicate assignments and expected outcome. Set `validation_status` to `approved` in the JSON case after review.

Enter each rule under `expected.pam_scenarios` with a unique `id`, a boolean `critical`,
and `predicates` keyed by the corresponding PAM slot. An optional `predicate_mappings`
object can map a PAM slot ID to a reviewed scenario predicate key. Supported operators are
`equals`, `not_equals`, `in`, and `not_in`. Conditions in a path are evaluated together.
Unknown values or operators on potentially applicable paths make the scenario non-evaluable.

The score is the proportion of evaluable scenarios with the expected outcome. Pass
requires a score of at least 95%, full scenario coverage, and zero critical failures.
The Streamlit case view shows the metric verdict and a scenario table with matched paths
and reasons. M01 runs locally and requires no judge model or credentials.

### Draft and reuse an Athena answer key

The PAM suite can prepare a missing draft as part of a normal run:

```sh
make run AGENT=resolution_agent SUITE=pam CASE=TC_001 OFFLINE=1 PAM_DRAFT=1
```

Set `expected.pam_scope` in each PAM case to the procedure scope. You can also set
`expected.pam_issue` to a generalized issue description to send to CorteX in place
of the trace issue. Omit `OFFLINE=1` to call the agents and draft from the new trace
in the same run.

With `PAM_DRAFT=1` and LLM calls enabled, the suite drafts only when no matching
reviewed key or pending draft exists. It writes the draft under `outputs/pam-keys/`
and reports **Awaiting rule review** with both the draft path and the reviewed-key
destination. Review the rules and scenarios as described below, then save a copy
at the reported `.reviewed.json` path. Replay the same trace:

```sh
make run AGENT=resolution_agent SUITE=pam CASE=TC_001 OFFLINE=1 JUDGES=0
```

The run automatically picks up the reviewed key. Cases with the same scope, Athena
page snapshots, and Domain Pack share a draft and reviewed key. A different source
snapshot produces a different key. `JUDGES=0` suppresses automatic CorteX drafting,
even with `PAM_DRAFT=1`, while still allowing reviewed-key scoring.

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

1. Copy the draft to an answer-key file. Review each selected rule against its cited Athena
   page and section. Resolve any mapping gaps before approval. Give each scenario accurate
   hypothetical predicates, outcome, and criticality. Remove unselected candidates from the
   reviewed key, and leave unresolved candidates in the draft.
2. Set `reviewed_by` on the key and `validation_status: "approved"` on every selected scenario.
   Increment `key_version` for revisions. Preserve the generated `manifest` so the scorer can
   check that the key still applies. If a dynamically named PAM slot needs a reviewed mapping,
   add `predicate_mappings` to the approved scenario as an object mapping that slot to one of
   the scenario's assigned predicate names.
3. In the PAM test case, replace inline `expected.pam_scenarios` with the key selection below.
   Paths are relative to the repository root or absolute.

```json
{
  "expected": {
    "pam_scope": "debit-card-insufficient-funds",
    "pam_answer_key": "outputs/pam-keys/debit-card-insufficient-funds-v1.reviewed.json"
  }
}
```

Run the same offline `pam` suite. It records the chosen key and version in case details
and uses the reviewed scenarios without a CorteX call. Another case can select the same
key if its procedure scope, retrieved page set and content, and Domain Pack match. A
changed page set or pack requires a new draft and review. Keep keys containing internal
page text in your approved workspace. The example `outputs/pam-keys/` is git-ignored.
