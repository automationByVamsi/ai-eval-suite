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
