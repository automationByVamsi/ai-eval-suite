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
| `pam_rules` (Decision rules check) | Runs each of the key's 9 rules through the PAM as a complaint: the normal in-scope answers plus the rule's own. Rules 1–5 are run with and without enough money | Every checkable rule gets the right outcome (two outcomes or none is a fail) |
| `pam_actions` (Actions check) | Checks the PAM's plan for Not upheld and for Upheld: apologise and explain always, signpost when vulnerable or in financial difficulty, consider PWAL (Not upheld) or D&I, redress and a feedback ticket (Upheld), and nothing the page allows only for the other outcome. Drop to BAU has no actions | Every action rule met |

- Rule 6 (successful retry) is reported as not checkable: the Domain Pack has no question for it.
- A question the PAM made up (e.g. `bank_error_identified`) is answered "no" and shown as an assumption.
- Change `pam_key.yaml` only with the CJM, and bump its `version`.

```sh
make run AGENT=resolution_agent SUITE=pam JUDGES=0            # live
make run AGENT=resolution_agent SUITE=pam REPS=5 JUDGES=0     # consistency
make run AGENT=resolution_agent SUITE=pam OFFLINE=1           # replay saved traces
```

With `REPS` > 1, the Consistency tab shows each run's verdict and, rule by rule, what the PAM decided in every run.
