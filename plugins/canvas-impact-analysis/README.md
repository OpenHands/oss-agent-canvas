# Canvas Impact Analysis Plugin

Produce a **Canvas impact assessment** for one pull request that touches Agent
Canvas: trace what the change does to the Canvas UI, grade it across
standalone, SaaS-locked, and self-hosted/OHE VM-locked Canvas, validate every
claim against real code and the released `agent-canvas` image, and post one
verdict-first matrix comment with a rollout note that tracks the right pin.

This is deliberately narrower than the private `ohe-impact-analysis` and
`saas-impact-analysis` skills it sits next to. Those grade the deployment
surface underneath Canvas (pods, chart values, env vars) for any PR; this
skill grades the **Canvas frontend experience itself** across standalone,
SaaS, and self-hosted VM contexts, and gets the self-hosted rollout date right
by distinguishing the released `agent-canvas` image pin (what a VM install
actually runs) from `AGENT_CANVAS_REF` (a local-dev-only bake that the
`enterprise` Dockerfile explicitly says production doesn't use). If a PR is
distribution-only (a version bump, a Dockerfile/compose/chart change with no
Canvas-visible effect), this skill says so and points the requester at the
private skills instead of grading it here.

## Overview

Given a PR (repo + number), the agent:

1. **Pins the target** — repository, PR number, verified head SHA, base; reads
   the description, linked issues, and review history.
2. **Classifies the change** — UI-only, lock-gated (depends on
   `getLockedCloudHost()`), backend-capability-dependent, App/Sidecar-dependent,
   or distribution-only (not this skill's job).
3. **Resolves which released `agent-canvas` image carries the fix** — the pin
   that answers whether a self-hosted VM install has the PR, as opposed to the
   local-dev-only `AGENT_CANVAS_REF` bake.
4. **Establishes the behavior delta per context** — standalone, locked-to-SaaS,
   locked-to-self-hosted-VM — including whether a lock-gated change keys off
   the deployment signal (not `backend.kind`), what a self-hosted backend
   lacks that SaaS has (and vice versa), and whether a reachability gap is a
   pre-existing parity gap rather than something this PR broke.
5. **Validates before writing rows** — in order of preference: a live browser
   session (SaaS/feature-preview or self-hosted VM fleet), the PR's own
   executed tests, or static `path:line` grounding. Anything unverified is
   labeled *not verified* — never guessed.
6. **Assembles the matrix** — one row per unique Canvas context, merging
   contexts with identical behavior, with earned result emojis (🟢
   fixed/unchanged, 🟡 changed / needs follow-up, 🔴 broken) and behavior-level
   before → after cells.
7. **Posts one comment** on the PR: Verdict, optional `> [!WARNING]` when a
   context needs a documented step or follow-up, matrix, Validation line,
   Canvas users call-outs, Rollout (which `agent-canvas` release, and that a
   VM install needs its own upgrade to reach it), a `<details>` block of
   changed symbols and call sites, and the AI-agent disclosure footer.

Read-only: one PR comment is the only write. Never approves, merges, labels,
closes, or pushes.

## Layout

```
canvas-impact-analysis/
├── .plugin/plugin.json                     # manifest (symlinked as .claude-plugin/.codex-plugin)
├── README.md
├── commands/impact-analysis.md             # /impact-analysis <repo>#<PR>
├── skills/canvas-impact-analysis/
│   ├── SKILL.md                            # method + non-negotiables + anti-patterns
│   └── references/
│       ├── canvas-contexts.md              # the three contexts, the two pins, lock mechanism, capability diffs
│       └── comment-template.md             # comment skeleton, worked example (OpenHands/OpenHands#17866), calibration
└── tests/test_canvas_impact_analysis.py    # structural tests (run in repo CI)
```

## Usage

In an Agent Canvas conversation with the skill enabled:

```
Run an impact analysis on OpenHands/OpenHands#17866
/impact-analysis OpenHands/enterprise#1150
Does this PR affect the Canvas UI on a self-hosted VM install?
```

The comment lands on the PR under analysis, addressed to whoever asked.

## Deploying as an automation

The skill is prompt-only, so it can also run as an event-triggered automation
(for example on `pull_request` events for Canvas-touching repos) or on a
schedule that sweeps open PRs. Follow the plugin-spec pattern in
`plugins/issue-triage/README.md`: the `.plugin/plugin.json` here intentionally
ships no `automation` block; add one (entrypoint, config schema, suggested
trigger) when wiring the automation, and keep the agent's write surface
limited to the single PR comment.

## Constraints

- One comment per head SHA; corrections are replies to the same comment.
- No approvals, merges, labels, closes, pushes, or PR edits.
- No credentials, tokens, cookies, or private hostnames in the comment — it may
  be posted on a public repo (`OpenHands/OpenHands` and `OpenHands/enterprise`
  are both public).
- Claims are live/executed-validated, statically grounded, or marked not
  verified; nothing in between.
