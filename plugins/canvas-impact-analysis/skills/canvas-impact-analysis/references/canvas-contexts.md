# Canvas contexts, the two pins, and backend capability

Where Canvas runs, what carries a given PR to each place, and what differs
once it's there. Verify against the live repos each run — pins and defaults
move. Sources checked 2026-12 against the real, public `OpenHands/OpenHands`
and `OpenHands/enterprise` repos (both `gh repo view <repo> --json visibility`
→ not private).

## The three contexts

- **Standalone / unlocked** — local dev, a self-managed backend, or an
  Electron canvas that only adds a Cloud backend. Full settings nav, no host
  lock.
- **Locked to a SaaS host** — `app.all-hands.dev` and preview/staging/dev
  hosts. Cloud backend: billing/budget limits, org management, cloud license
  checks.
- **Locked to a self-hosted / OHE VM host** — a Docker Compose install's
  `canvas-server` container, or the chart's `agent-canvas` component on
  Replicated / Embedded Cluster. Self-hosted backend: Keycloak login, no
  billing, telemetry off by default, and the host's own settings shell
  instead of SaaS's.

## The two pins — don't conflate them

- **The released image, `ghcr.io/openhands/agent-canvas:X.Y.Z`.**
  `OpenHands/OpenHands`'s `bump-chart.yml` publishes it to GHCR on every Agent
  Canvas release and fires a `bump-agent-canvas` dispatch. **Both SaaS and a
  self-hosted VM install run this same image as its own service behind a
  reverse proxy at `/canvas`** — `enterprise/docker-compose.yml`'s
  `canvas-server` service pins it via `AGENT_CANVAS_IMAGE`, and the chart's
  `agent-canvas` component does the equivalent for Replicated / Embedded
  Cluster. **This is the pin that answers "does a VM install have this PR".**
- **`AGENT_CANVAS_REF` in `enterprise/frontend/scripts/build-agent-canvas.sh`.**
  This clones `OpenHands/OpenHands` and bakes a build into the *legacy*
  `openhands-frontend` app's own `/canvas`, gated behind
  `containers/app/Dockerfile`'s opt-in `AGENT_CANVAS=1` build arg. The
  Dockerfile says outright: "cloud doesn't need it... docker-compose.yml does
  not [use it]: it runs the released agent-canvas image as its own service
  behind the proxy." It is local-dev scaffolding, fail-soft on a failed clone,
  and goes away when the legacy frontend is retired. **Don't use it to answer
  whether a customer VM has a PR.**

`.github/workflows/bump-agent-canvas.yml` bumps both pins together within
minutes of a release, so they're normally in lockstep — but a bump is a PR,
not an auto-merge, and merging it is not a customer's VM upgrading. Track the
**image pin**, and separately track whether the install you're grading has
actually upgraded.

## The lock mechanism

`getLockedCloudHost()`, keyed off a deployment signal baked in at build time
from `--lock-to-cloud <origin>` (`VITE_LOCK_TO_CLOUD`), is what SaaS and
self-hosted VM installs share. Locking:

- skips first-run onboarding and switches Canvas to cookie auth instead of
  session API keys;
- hands Agent, LLM, Condenser, Verification, and Secrets settings to the
  host's own settings shell (SaaS's "All Cloud Settings", OHE's own shell);
  Canvas keeps only its own pages (Application, and any page the host has
  explicitly adopted).

A real, merged example: [OpenHands/OpenHands#17866](https://github.com/OpenHands/OpenHands/pull/17866)
fixed those locked-mode settings pages being only unlisted from the nav, not
blocked — direct navigation to `/canvas/settings/llm` etc. still rendered
them. The fix redirects when `getLockedCloudHost() !== null`, using the
deployment signal rather than `backend.kind === "cloud"` so standalone and
Electron canvases (which add a Cloud backend without locking) stay unchanged.
Its own "Notes" section also flags a real, pre-existing parity gap this PR did
not create: "When locked to Cloud, SaaS and OHE no longer reach the Canvas
Model Router page (`/settings/meta-llm`)... OHE has no equivalent page yet."

Standalone and Electron builds are not locked just because they can add a
Cloud backend — a check that reads `backend.kind === "cloud"` instead of the
deployment signal breaks them too.

## Backend capability differences once locked

- **SaaS has, self-hosted usually doesn't:** billing/budget limits
  (`use-budget-limit-error.ts`), cloud license checks
  (`use-cloud-license-status.ts`), org management, GitHub/GitLab/Bitbucket
  OAuth login.
- **Self-hosted has, SaaS doesn't:** Keycloak-backed login, telemetry off by
  default (`enterprise/docker-compose.yml`'s `canvas-server` runs
  `--disable-telemetry`), the host's own settings shell for several pages
  Canvas no longer serves when locked.
- When a PR depends on one of these, state what the UI does on the context
  that lacks the capability: a hidden control, a disabled control, or an
  unhandled error. Don't assume it degrades gracefully without checking.

## App / Sidecar network assumptions

A Canvas App or Sidecar registration may assume outbound network access (a
Blob import from a URL, an external registry or CDN). An airgapped Embedded
Cluster VM install may not allow that. Confirm it from the actual loading
code; don't assume it either way.

## What this skill does not grade

- Chart plumbing, pod restarts, or env-var wiring with no Canvas-visible
  effect — that's `ohe-impact-analysis` / `saas-impact-analysis` (private
  skills; point the requester at them rather than re-deriving their method
  here).
- The standing, multi-PR inventory of every Canvas feature OHE is missing —
  that's a separate workflow (`ohe-oss-gap-discovery`); this skill produces a
  single PR's impact comment, reusing only the question "does this need more
  than a pin bump" from that workflow's bump-only test, not its full
  inventory.
- Canvas App/Sidecar build mechanics in general — assume the requester, or a
  Canvas-extension-authoring reference, already covers how Apps and Sidecars
  are built; this skill only asks whether a given change to one assumes
  network access a VM install may not have.
