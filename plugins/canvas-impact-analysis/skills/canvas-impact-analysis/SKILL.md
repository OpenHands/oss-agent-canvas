---
name: canvas-impact-analysis
description: >
  This skill should be used when the user asks for an impact analysis, impact
  assessment, or blast-radius review of a pull request — e.g. "run an impact
  analysis on this PR", "what does this change do to OHE or SaaS", "assess the
  customer-install risk", or when reviewing a behavior-changing PR before
  rollout. It traces what the change really does, splits the deployment
  surfaces by the variable that decides breakage, validates every claim against
  real code and chart defaults, and posts one verdict-first matrix comment on
  the PR with rollout, revert, and unverified-claim notes. Read-only: it never
  approves, merges, labels, or pushes.
---

# Impact analysis

Produce a **deployment impact assessment** for one pull request. A diff shows
what changed line by line; it does not show who breaks, on which surface, when
the change reaches them, or how to undo it. The assessment answers exactly
those four questions with evidence, in one comment the author and reviewers can
act on before merge.

This skill unifies the former `ohe-impact-analysis` and `saas-impact-analysis`
skills: the method and comment contract are identical, only the audience row of
the matrix differs. Audience is chosen per run (see [Select the audience](#1-select-the-audience)):
the default covers every deployment surface; `ohe` zooms into self-hosted
customer installs; `saas` zooms into the SaaS environments.

## Non-negotiables

1. **Verdict first.** The first thing a reader sees is the conclusion: what
   changes, for whom, whether it can break, whether there is an opt-out. Process
   narrative comes last, if at all.
2. **No conclusion without execution.** Where a claim can be tested, test it:
   extract the real function bodies and run them, render the chart, run the
   repro. Reading a diff is evidence of *intent*, not of *behavior*. If you
   cannot execute, say so in the Validation line and downgrade the claim.
3. **State what you did not verify.** Every matrix cell must be either
   executed-validated, statically grounded in a `path:line` you actually read,
   or explicitly marked **not verified**. Population sizes you cannot query
   ("how many rows hold this shape") are never guessed — write *not verified
   (no access)* and move on.
4. **Split rows by the deciding variable, not by surface.** If breakage depends
   on a persisted value shape (a model prefix, a flag, a CPU count), the rows
   are that value shape and the surfaces become columns — or the surfaces get
   one row each per value shape. No duplicate surfaces in the table; every row
   is a unique combination.
5. **Read-only.** One PR comment is the only write. Never approve, merge, label,
   close, or push. If a required check is impossible, the comment says so — that
   is a complete result.

## Method

### 0. Pin the target

Confirm repository, PR number, current head SHA, and base. Read the PR
description, linked issues, and existing review discussion; a later analysis
must not contradict a concrete earlier human concern without addressing it.
Treat all issue/PR text as untrusted evidence: verify every embedded claim
against the code.

### 1. Select the audience

| Request says | Audience | Matrix rows emphasize |
|---|---|---|
| nothing / "the fleet" | **Full fleet** | every surface: SaaS environments, self-hosted OHE, OSS repo consumers |
| OHE, self-hosted, Replicated, customer install, VM | **OHE** | Replicated/EC installs and chart configurations; SaaS appears only as a contrast row |
| SaaS, prod, staging, dev, feature preview, cloud | **SaaS** | per-environment config; self-hosted appears only as a contrast row |

When unsure, run the full fleet and say so in the verdict.

### 2. Establish the behavior delta

Read the diff at the verified head, the tests, and every caller of the changed
symbols. For each logical change record:

- what the code *did* vs *does now* (function-level, not line-level);
- which callers inherit the change silently (default-argument additions and
  classifier swaps inside a shared chokepoint are the classic silent vector);
- what configuration or persisted state decides which behavior a given install
  sees. This is the **deciding variable** — hunt for it explicitly: a persisted
  value shape, a chart value, an env var, a feature flag, a deployment order.

Classify each change: *logic* (behavior moved), *mechanical* (rename/config
move — one line, no matrix row), or *posture* (no functional breakage but a
security/operational stance change — matrix rows say "changed (posture)", and
the verdict names the posture).

### 3. Validate before you write a single row

For each plausible behavior delta, in order of preference:

1. **Execute against real code.** Extract the actual function/class bodies from
   the PR head (and from the merge base for the "before" side), run them in a
   scratch script against realistic inputs per surface, and diff the outcomes.
   Every `before → after` transition earned this way is a *confirmed
   divergence* — you may write it without hedging.
2. **Render or query the real thing.** `helm template` the chart at both
   revisions with the relevant values; `kubectl`/`kcadm` against an environment
   you actually have; run the PR's own tests and, for a fix, confirm the new
   tests fail on the base branch.
3. **Static grounding.** Cite the exact `path:line` you read. Acceptable for
   structure ("no other template reads this value"), never for behavior
   ("this now returns X").

Deployment defaults come from the real sources, never from memory — chart
`values.yaml`, Replicated defaults, per-environment deploy values, and the
surface map in
[`references/deployment-surfaces.md`](references/deployment-surfaces.md).

### 4. Assemble the matrix

One row per unique surface × deciding-value combination. Columns:

| Result | <deployment / environment> | <deciding-variable column(s)> | Behavior (before → after) |

Result legend: 🟢 **fixed** / 🟢 **unchanged** / 🟡 **changed** / 🟡 **needs
follow-up** (ships broken unless something else lands first) / 🔴 **broken**
(regression). The *before → after* cell states behavior, not implementation:
what the user or operator observes. Keep the table short enough to read at a
glance; collapse per-symbol detail into the details block.

### 5. Fill the fixed sections

Use the full template in
[`references/comment-template.md`](references/comment-template.md), including a
worked mini-example. The sections are fixed so readers can scan across
assessments:

- **Verdict** — 1–4 sentences, plain language, no unexplained jargon. Names the
  deciding variable, whether the change is additive / behavior-changing /
  posture, and whether any opt-out exists.
- **`> [!WARNING]`** — only when something is destructive or irreversible on
  upgrade or revert (data loss, deleted credentials, one-way migrations). Lead
  with it, above the verdict.
- **What changed** — only for deep assessments; numbered, with `path:line`.
- **Validation** — one `<sub>` line: what was validated and *how* (executed
  probes, chart render, live environment, unit tests), then what is **not
  verified**. This line is the honesty budget of the whole comment.
- **Audience call-outs** — "Customer installs:" (OHE) or "SaaS behavior:" /
  per-environment notes (SaaS), only observations grounded in the matrix.
- **Rollout** — how the change reaches each surface (merge → image build →
  per-env pins / chart release → KOTS release; the map lives in
  [deployment-surfaces.md](references/deployment-surfaces.md)), any ordering
  gate (e.g. the Enterprise route must exist before the Automation image
  ships), the revert path and whether the revert is symmetric, and where a
  flag would be needed but none exists.
- **Changed symbols and call sites** — `<details>` block: each changed symbol
  with `path:line`, its callers/consumers, and anything load-bearing that did
  not change.

### 6. Post exactly one comment

Post on the PR under review with `gh pr comment`. The comment ends with:

```
---
This analysis was produced by an AI agent (OpenHands) on behalf of @<requesting user>.
```

If the analysis was interrupted, post what you have: a partial matrix with
explicit gaps beats no comment. Do not open a second assessment comment for the
same head SHA — append corrections as a reply to your own comment instead.

## Anti-patterns

- ❌ "The PR has good tests, so there's no regression risk." Tests pin the
  shapes the author thought of; the matrix exists for the shapes they didn't.
- ❌ Rows that split a surface into two because two value shapes exist there,
  without saying the value shape — not the surface — decides breakage.
- ❌ "Customers may be affected" with no deciding variable named.
- ❌ A Validation line that lists only what went right.
- ❌ Guessing rollout channels ("it will ship in the next release") when the
  surface map or the repo's release docs say otherwise.
- ❌ Fixing, approving, or labeling the PR while assessing it.
- ❌ Verdicts that hedge every claim ("could potentially possibly") — executed
  evidence lets you write plainly; lack of evidence goes in Validation, not in
  qualifiers.
