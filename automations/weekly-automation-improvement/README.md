# Automation improvement discovery

This standalone automation turns persisted Laminar Flow-1 findings into structured
GitHub issues. It runs weekly on Monday at 08:00 UTC or on demand.

1. Read compatible Signal versions and group findings by cluster or signature.
   Preserve original evidence and findings with uncertain conversation attribution.
2. Use the native OpenHands agent, Luna by default, to rank underlying mechanisms
   P0–P3 across automations and match existing issues and PRs.
3. Save the validated plan privately, then publish investigation issues and post
   recurrence comments. Verify the issue identity, evidence reference, and initial
   labels before marking findings handled. The weekly summary links confirmed work.
4. Refresh the persistent epic with open topics and visibility-safe related issues.

A new topic explains the problem, concrete example, proposed prevention, and
validation criteria, followed by its status and private evidence reference.
Topics start with `automation-improvement`, `improvement-topic`,
`improvement-ready`, and one priority label. Readiness means the topic is ready
for investigation. Recurrence preserves existing descriptions and labels while
updating the managed evidence reference on discovery-owned topics.

## Configure and run

Copy [weekly.example.json](weekly.example.json) outside Git. Set the project,
Signal, GitHub repository, and durable owner-only state. Use the supplied setup
script to install the worker's SDK dependencies. The GitHub identity needs access
to read existing work, create issues/comments, and set labels in the destination.
The `checkout` and optional `repositories` specify source inspection starting
points. When a checkout is unavailable the agent can read issue guidance from GitHub.

```sh
.venv/bin/python triage_workflow.py --config /private/config.json
.venv/bin/python triage_workflow.py --config /private/config.json --input /private/inventory.json
.venv/bin/python triage_workflow.py --config /private/config.json --dry-run
```

- `work_scope=customer_stack` restricts matching and recurring comments to the
  configured repositories. The default `any_authorized` allows other relevant
  GitHub work discoverable by the configured credential. Existing `repair_scope`
  settings are accepted for compatibility.
- `--limit 1..3` changes the representatives per topic. `since` and `until`
  bound live Signal collection in UTC. Upstream sampling is configured separately.
- `--dry-run` can spend triage inference. It leaves GitHub and canonical state
  untouched. For publication validation, set `isolated_validation=true` and use
  a fresh `state_dir` for a separate topic namespace and validation epic.

## Evidence and recovery

Retain `state_dir` and its original artifact paths across runs. Each invocation
writes a private `triage-report.json` with publication status and budget usage.
Raw Signals, traces, and catalogs stay on the authorized worker. Findings that
lack enough evidence stay pending. A newer Signal result can supersede a finding,
including after a replay of an older inventory.

The report's `signal_health` records the window and counts by Signal status. A
window with attempts and zero completions finishes as `collection_incomplete`,
including in dry runs. A mixed window is reported as degraded and verified
findings stay eligible for publication. A zero-attempt window reports `no_activity`.

After an interrupted publication, rerun the same configuration and state
directory. Discovery resumes the saved plan and reconciles issues and comments
without another ranking call. Create records in `github-create-*.json` track the
attempt and its GitHub ID. When a response is lost, the write stays pending until
the marker can be verified. The private report gives the destination, marker,
and attempt time. A confirmed rejection allows another attempt.

If GitHub omits a required label on a new issue,
restore the necessary repository permission or labels on that issue before
retrying. A failed epic refresh appears in the report and is retried on the next run.
