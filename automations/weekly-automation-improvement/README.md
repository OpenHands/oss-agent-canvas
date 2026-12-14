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
```

- `lookback_days` defaults to seven. Config or CLI `since` and `until` select
  an exact window of up to 30 days. `population_limit` bounds source collection.
- `finding_batch_size` caps the number of unhandled findings to review.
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
each topic. Automation-created issues and comments include opaque finding IDs
for exact matches. After an uncertain response, the agent checks recent issues
or comments directly and reports any outcome it still cannot verify.

The weekly GitHub summary reports what was filed, where evidence was added,
and what was deferred. Raw evidence stays in Laminar. The run workspace and
prepared finding file are temporary.

[Workflow design](HOW_IT_WORKS.md)
