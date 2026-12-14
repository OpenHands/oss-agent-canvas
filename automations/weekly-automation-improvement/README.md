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
environment or the owner-only `credentials_file`. The worker needs `gh` on its
`PATH`. The automation setup installs the Python environment.

[signal.example.json](signal.example.json) provides a disabled Flow-1 Signal
definition. Set its Flow-1 profile ID and enable the Signal in Laminar when
ready to collect evidence. The optional `configure_signal.py --sample-rate`
command changes the sampling percentage on the configured Signal. Use
`--no-sampling` to analyze every matching trace.

A saved `triage_agent_profile` selects the native model configuration. With the
profile unset, `triage_model`, `llm_base_url`, and the model options under
`triage_agent` configure inference. The agent gets up to
`triage_agent.max_iterations` iterations and the smaller of
`triage_agent.max_run_seconds` or the time remaining under the top-level
`max_run_seconds`. `max_inference_cost_usd` sets the SDK inference budget.

For publication, supply a fresh GitHub App installation token as `GH_TOKEN`
or through the configured `github_token_secret`. Scope the token to the
configured repositories. To mint it on each scheduled run, configure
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
```

- `lookback_days` defaults to seven. Config or CLI `since` and `until` select
  an exact window of up to 30 days. `population_limit` bounds source collection.
- `finding_batch_size` caps the number of findings the agent reviews per run.
  `--limit 1..3` controls how many representative findings a topic cites.
- Frozen inventories run as previews. Use live collection for publication so
  the agent can check whether findings are still current. Previews use public
  read endpoints or the optional read-only `GH_READ_TOKEN` for private repos.
- `isolated_validation=true` and a dedicated `summary_namespace` give testing
  its own GitHub summary and match only test work marked for that scope. Use a
  test repository and a token scoped to it.
- `maintain_epic` controls the optional open-work index.

## Existing work and the weekly summary

The agent checks GitHub issues, PRs, and comments for work that already covers
each topic. It starts with compact search results and reads bodies and comments
for close matches. Automation-created issues and comments include opaque finding
IDs for exact matches. After an uncertain response, the agent checks recent
issues or comments directly and reports any outcome it still cannot verify.

The weekly GitHub summary reports what was filed, where evidence was added,
and what was deferred. Findings that were declined or deferred can be considered
again while they are inside the configured analysis window. Raw evidence stays
in Laminar. The run workspace and prepared finding file are temporary.

[Workflow design](HOW_IT_WORKS.md)
