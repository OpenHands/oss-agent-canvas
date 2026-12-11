# Comment template

The posted comment follows this skeleton. Sections are fixed so readers can
scan across assessments; never drop Verdict, matrix, Validation, or Rollout.
Keep every claim either live/executed-validated, statically grounded in a
`path:line` you read, or marked *not verified*.

```markdown
## Impact assessment: Canvas

> [!WARNING]
> <only when a context needs a documented step or a named follow-up before it
> works: what's needed, which context it hits, what to do first>

**Verdict:** <1–4 plain sentences: does the change hold up in every context,
who changes, who doesn't, is there an opt-out. For a bug fix, lead with what
it fixes.>

| Result | Where Canvas runs | <key input> | Behavior (before → after) |
|---|---|---|---|
| 🟢 fixed | ... | ... | ... |
| 🟢 unchanged | ... | ... | ... |
| 🟡 changed | ... | ... | ... |
| 🟡 needs follow-up | ... | ... | ... |
| 🔴 broken | ... | ... | ... |

<sub>Validation: <what was validated and how — live browser session / executed
test / static read. Then: what is NOT verified and why (no live access, not
released yet).></sub>

**Canvas users:**
- <one-line bullet, mechanism first, without repeating the matrix>
- <if an opt-out exists, name it; if none, say there is no opt-out>

**Rollout:** <which `agent-canvas` release first carries the change; whether a
self-hosted VM install needs its own upgrade to reach it (merging a pin-bump
PR is not a customer upgrading).>

<details><summary>Changed symbols and call sites</summary>

- `<symbol>` (`path:line`): callers/consumers and the load-bearing note.

</details>

---
This analysis was produced by an AI agent (OpenHands) on behalf of @<user>.
```

## Worked example

From the real, merged [OpenHands/OpenHands#17866](https://github.com/OpenHands/OpenHands/pull/17866)
(block hidden Canvas settings pages when locked to a cloud host):

```markdown
## Impact assessment: Canvas

**Verdict:** Fixes a settings-parity bug: locked Canvas pages for LLM, Agent,
Condenser, and Secrets were only unlisted from the nav, not blocked, so direct
navigation still rendered them. They now hard-redirect to `/settings/app`.
Standalone and Electron canvases are unchanged; they key off the deployment
signal, not the backend kind.

| Result | Where Canvas runs | Key input | Behavior (before → after) |
|---|---|---|---|
| 🟢 fixed | Locked to a SaaS host | direct nav to `/settings/llm`, `/settings/agents`, etc. | page rendered → redirected to `/settings/app`; linked buttons into those pages also hidden |
| 🟢 fixed | Locked to a self-hosted / OHE VM host | same, once the install runs the `agent-canvas` release this PR ships in | page rendered → redirected to `/settings/app` |
| 🟢 unchanged | Standalone / Electron (no lock) | n/a | full settings nav, every page reachable, as before |
| 🟡 changed | Self-hosted / OHE VM host only | `/settings/meta-llm` (Model Router, added in #16147) | already unreachable when locked → still unreachable; OHE has no equivalent page yet, unrelated to this PR |

<sub>Validation: diff and call sites are static at `7e3cd75`. The PR's own
manual test mirrors the SaaS/OHE deployment
(`static-server.mjs --lock-to-cloud`) and the unlocked regression case. No
live session against a deployed SaaS or VM install.</sub>

**Canvas users:**
- Anyone with a locked Canvas (SaaS or self-hosted) can no longer reach the
  five pages the host's own settings shell is meant to own by typing the URL
  directly.
- Configuring the LLM on a locked install still works, just from the host's
  own settings (the sidebar gear on OHE, "All Cloud Settings" on SaaS), not
  from Canvas.

**Rollout:** Ships in the `agent-canvas` release built from this PR (image
`ghcr.io/openhands/agent-canvas:sha-7e3cd75` for this PR). SaaS gets it on its
next deploy of that release; a self-hosted VM install gets it only after its
own `agent-canvas` image pin is bumped to that release and the install is
upgraded — the bump PR merging in `enterprise` is not the same as a customer's
VM upgrading.

<details><summary>Changed symbols and call sites</summary>

- `SettingsScreen` (`src/routes/settings.tsx`): redirects every settings page
  except `/settings` and `/settings/app` to `/settings/app` when
  `getLockedCloudHost() !== null`.
- `useSettingsNavItems` (`src/hooks/use-settings-nav-items.ts`): lists only
  Application in locked mode; `LOCKED_CLOUD_SETTINGS_NAV_PATHS` removed.
- In-app links into the blocked pages (LLM-not-configured banner, chat LLM/
  agent/ACP profile menus, onboarding checklist items): hidden in locked mode.

</details>

---
This analysis was produced by an AI agent (OpenHands) on behalf of @<user>.
```

## Calibration notes

- **Result emojis are earned, not assigned.** 🟢 fixed requires a demonstrated
  before-failure and after-success (executed, live, or the PR's own
  reproduction evidence). 🟡 changed means the behavior differs with no
  functional break; 🔴 broken means a regression; 🟡 needs follow-up means a
  context ships broken unless another PR/rollout step lands first — name that
  dependency in the row.
- **A parity gap is not a regression.** A page one context can reach that
  another cannot, that predates this PR and that this PR did not create, is
  🟡 changed ("still unreachable, as before") or 🟢 unchanged — never 🔴
  broken. Say so explicitly, as in the worked example's Model Router row.
- **The Validation line is the honesty budget.** Separate *live* from
  *executed/statically grounded* from *not verified*. Don't guess a rollout
  date or a release name you haven't checked.
- **Reply, don't repost.** Corrections go as a reply to your own assessment
  comment; note what changed so the thread shows the correction, not a silent
  rewrite.
- **The comment may be public.** `OpenHands/OpenHands` and
  `OpenHands/enterprise` are both public repos. No credentials, tokens,
  cookies, or private hostnames. Don't quote `saas-deploy` or chart-repo
  values beyond what the PR itself exposes.
