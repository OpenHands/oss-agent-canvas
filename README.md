## OSS-agent-canvas

The repo contains the automations of the oss-agent-canvas.

See https://oss-agent-canvas.ngrok.dev

## Layout

- `plugins/` — plugin-backed automations. Each directory is a self-contained
  plugin package: a `.plugin/plugin.json` manifest whose `automation` block
  carries the entrypoint, agent profile requirements, config schema, and
  suggested trigger, plus the scripts the entrypoint runs. See
  [`plugins/issue-triage/README.md`](plugins/issue-triage/README.md).
- `factories/` — factory definitions that group related automation plugins. See
  [`factories/oss-pr-review/FACTORY.md`](factories/oss-pr-review/FACTORY.md).
