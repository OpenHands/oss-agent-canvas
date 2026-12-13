# Automation improvement discovery

This standalone automation ranks persisted Laminar Flow-1 findings and publishes
structured GitHub investigations. It runs Monday at 08:00 UTC and on demand.
New topics carry `automation-improvement`, `improvement-topic`, `improvement-ready`
and a P0–P3 label. Recurrences add a verified comment to selected open work. On
managed topics, they also refresh the private evidence reference and preserve the
issue brief and maintainer labels.

## Configure and run

Copy [weekly.example.json](weekly.example.json) outside Git. Set the project,
Signal, destination repository, model, and durable owner-only state directory.
Use the worker setup script to install the supported OpenHands SDK. Give the
GitHub identity issue and comment permissions and permission to apply the
destination labels. Credentials are read from the owner-only file or the
worker environment. The GitHub token also supports the configured native secret.

```sh
.venv/bin/python triage_workflow.py --config /private/config.json
.venv/bin/python triage_workflow.py --config /private/config.json --input /private/inventory.json
.venv/bin/python triage_workflow.py --config /private/config.json --dry-run --limit 2
```

- `work_scope` defaults to `customer_stack`. The destination and entries in
  `repositories` form the repository allowlist. Recurrence targets must come from
  that run's catalog and still be open and unlocked when written.
- `--limit 1..3` caps evidence examples per topic. `finding_batch_size` controls
  how many findings one ranking call considers. Topic membership can exceed the
  example limit. Optional `since` and `until` bound live Signal collection.
- Dry runs can spend inference and produce private reports. Use
  `isolated_validation=true` with a fresh `state_dir` for publication testing in a
  designated GitHub test repository. That run only matches its own managed topics.
- A saved `triage_agent_profile` supplies the model configuration. Discovery
  constructs its own read-only tool set and validates the structured result
  before publishing.

## Evidence and recovery

Keep the state directory and its evidence paths together. The SQLite database
records dispositions, pending decisions and confirmed receipts. The latest
Signal observation continues to supersede older findings on replay.
Reviewed findings are assigned to a publication, declined, or deferred. A
deferred finding can get one scheduled reconsideration after seven days or wait
for new evidence in its group. Unassigned and deferred payloads expire after 45
days. Compact dispositions prevent unchanged replays. Published evidence stays
at its referenced, content-addressed path.

Each run writes a private `triage-report.json`. `source_health` records the
collection window and Signal health. A window with attempts and zero completions
reports `collection_incomplete`. Mixed windows can publish findings with
verified evidence. An all-declined batch reports `no_action`.

Publication retries per decision with backoff. Fresh findings stay eligible
during retries. After the configured attempts or a permanent target error, the
decision moves to `needs_attention`. Inspect the report and the matching
`github-create-*.json` journal. An uncertain create is reconciled by its
recorded ID or a time-bounded exact marker lookup. Restore missing labels or
permissions before retrying the affected decision.

```sh
.venv/bin/python triage_workflow.py --config /private/config.json --retry-decision DECISION_ID
```

Keep the old state and create journals when upgrading. Reconcile any pending
publication with the version that created it first. On the first new run, the
workflow imports settled finding IDs and compatible backlog entries from the
old state. Replace any previous `any_authorized` or `repair_scope` setting with
the explicit allowlist.

[Workflow design](HOW_IT_WORKS.md)
