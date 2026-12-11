# Canvas Impact Analysis Plugin

Produce a deployment impact assessment for one pull request: trace what the
change really does, split the deployment surfaces by the variable that decides
breakage, validate every claim against real code and chart defaults, and post
one verdict-first matrix comment with rollout, revert, and unverified-claim
notes.

Unifies the private `ohe-impact-analysis` and `saas-impact-analysis` skills
into a single canvas skill: same method and comment contract, with an audience
selector — full fleet (default), OHE/self-hosted customer installs, or SaaS
environments.

## Overview

Given a PR (repo + number, optionally an audience), the agent:

1. **Pins the target** — repository, PR number, verified head SHA, base; reads
   the description, linked issues, and review history.
2. **Selects the audience** — full fleet, OHE, or SaaS, from the request.
3. **Establishes the behavior delta** — what each logical change *did* vs *does
   now*, which callers inherit it silently, and which configuration or
   persisted state decides which behavior a given install sees (the deciding
   variable).
4. **Validates before writing rows** — in order of preference: executes
   extracted real function bodies at head and merge-base against realistic
   per-surface inputs; renders/queries the real thing (`helm template`, live
   environments, the PR's own tests, base-branch failure for fixes); static
   `path:line` grounding for structure only. Anything unverified is labeled
   *not verified (no access)* — populations are never guessed.
5. **Assembles the matrix** — one row per unique surface × deciding-value
   combination, with earned result emojis (🟢 fixed/unchanged, 🟡 changed /
   needs follow-up, 🔴 broken) and behavior-level before → after cells.
6. **Posts one comment** on the PR: Verdict, optional `> [!WARNING]` for
   destructive/irreversible effects, matrix, Validation line, audience
   call-outs, Rollout (channels, ordering gates, revert symmetry), a
   `<details>` block of changed symbols and call sites, and the AI-agent
   disclosure footer.

Read-only: one PR comment is the only write. Never approves, merges, labels,
closes, or pushes.

## Layout

```
canvas-impact-analysis/
├── .plugin/plugin.json                     # manifest (symlinked as .claude-plugin/.codex-plugin)
├── README.md
├── commands/impact-analysis.md             # /impact-analysis <repo>#<PR> [audience]
├── skills/canvas-impact-analysis/
│   ├── SKILL.md                            # method + non-negotiables + anti-patterns
│   └── references/
│       ├── deployment-surfaces.md          # surfaces + rollout channels per repo
│       └── comment-template.md             # comment skeleton, worked example, calibration
└── tests/test_canvas_impact_analysis.py    # structural tests (run in repo CI)
```

## Usage

In an Agent Canvas conversation with the skill enabled:

```
Run an impact analysis on OpenHands/enterprise#425
/impact-analysis OpenHands/OpenHands-Cloud#1666 ohe
Assess the SaaS blast radius of OpenHands/automation#830
```

The comment lands on the PR under analysis, addressed to whoever asked.

## Deploying as an automation

The skill is prompt-only, so it can also run as an event-triggered automation
(for example on `pull_request` events for behavior-changing repos) or on a
schedule that sweeps open PRs. Follow the plugin-spec pattern in
`plugins/issue-triage/README.md`: the `.plugin/plugin.json` here intentionally
ships no `automation` block; add one (entrypoint, config schema, suggested
trigger) when wiring the automation, and keep the agent's write surface
limited to the single PR comment.

## Constraints

- One comment per head SHA; corrections are replies to the same comment.
- No approvals, merges, labels, closes, pushes, or PR edits.
- No credentials, tokens, cookies, or private hostnames in the comment — it may
  be posted on a public repo.
- Claims are executed-validated, statically grounded, or marked not verified;
  nothing in between.
