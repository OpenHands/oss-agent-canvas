# Automation improvement discovery

The standard OpenHands agent turns persisted Laminar Flow-1 findings into
GitHub investigation issues or comments on existing work. It runs Monday at
08:00 UTC and on demand. The agent groups findings by mechanism, matches
existing work, and prioritizes genuinely new topics. New issues follow the
destination's own issue templates and conventions.

## Configure and run

Copy [weekly.example.json](weekly.example.json) outside Git. Set the project,
Signal, and destination `repository`. List any additional eligible repositories
in `repositories`. Supply model and Laminar credentials through the worker
environment or the owner-only `credentials_file`.

A saved `triage_agent_profile` selects the native model configuration. With the
profile unset, the runner uses `triage_model` and `llm_base_url`. The
`triage_agent` options configure iterations, latency and model response bounds.
The top-level `max_run_seconds` and `max_inference_cost_usd` bound the run.

For publication, supply a fresh GitHub App installation token as `GH_TOKEN`
or through the configured `github_token_secret`. GitHub enforces repository
access. For a schedule that needs to mint its token each run, configure
`github_app` with `id`, `installation_id` and `private_key_secret`. That
secret stores the App's signing key in the native agent server. The runner
requests a token for the configured repositories under that installation.
Grant the App issue write, pull-request read, and contents read access. The
agent terminal receives the installation token. The launcher loads the
Laminar and model credentials for evidence and inference separately.

```sh
.venv/bin/python triage_workflow.py --config /private/config.json
.venv/bin/python triage_workflow.py --config /private/config.json --since 2026-12-01T00:00:00Z --until 2026-12-08T00:00:00Z
.venv/bin/python triage_workflow.py --config /private/config.json --dry-run --limit 2
.venv/bin/python triage_workflow.py --config /private/config.json --input /private/inventory.json
.venv/bin/python triage_workflow.py --config /private/config.json --retry-decision OPERATION_ID
```

- `lookback_days` defaults to seven. Config or CLI `since` and `until` select
  an exact window of up to 30 days. `population_limit` bounds source collection.
- `finding_batch_size` caps the number of unhandled findings to review.
  `--limit 1..3` controls how many representative findings a topic cites.
- Frozen inventories run as previews. Use live collection for publication so
  the agent can check whether findings are still current. Previews use public
  read endpoints or the optional read-only `GH_READ_TOKEN` for private repos.
- `isolated_validation=true` and a dedicated `ledger_namespace` give testing
  its own GitHub history. Use a test repository and a token scoped to it.
- `publication_attempts` and `ledger_history_days` control recovery and the
  ledger lookback. `maintain_epic` controls the optional open-work index.

## Durable state and recovery

The weekly GitHub summary is the ledger. It records planned operations,
confirmed receipts, and dispositions for findings that have no issue of their
own. Topics and recurrence comments carry stable markers. The agent checks
those markers after an uncertain write before deciding how to proceed. It can
recover from a fresh workspace using GitHub and Laminar. Raw evidence stays in
Laminar. The run workspace and prepared finding file are temporary.

Schedule one publisher per ledger scope. For an older installation, reconcile
its pending plans first and keep the original private state available if you
need its history. Existing GitHub work and finding markers remain available
to the new agent when it checks for previous work.

[Workflow design](HOW_IT_WORKS.md)
