---
name: preview-verification
description: "Verify a deploy-repo feature-preview deployment by logging in as the seeded test member through real Keycloak, running a positive smoke flow (home screen, backend /me check, reload survival, start a conversation) and a negative auth case (wrong password rejected), then capturing screenshots and a structured pass/fail run log. Use when asked to \"smoke test a feature preview\", \"verify preview login\", \"check pr-N staging\", or to exercise the seeded preview-test identity end to end. Bounded to the sanctioned test identity; never touches production auth."
---

# Preview Smoke

Automated auth + UI smoke verification for a deploy-repo feature-preview
deployment. This is the auth + UI exercise + evidence layer.
It does **not** build the surrounding
verifier/fixer/failure-loop automation.

## When to Use

Use this plugin when:
- A deploy-repo feature PR (labelled `feature`) has a live preview at
  `https://pr-<N>.<preview domain>` and you need to verify a human/agent
  can log in and use it.
- You need evidence (screenshots + structured log) that the preview's
  Keycloak login, home screen, backend integration, and reload survival work.
- You need a negative auth check (wrong password rejected).

Do **not** use for:
- Deploying the feature preview (that's the deploy repo's job).
- Seeding the test identity (that's the deploy repo's seed job).
- Production auth or GitHub-security bypass — this uses the sanctioned
  non-production test identity only.

## How It Works

1. **Input** — the target from env vars the runner sets: `PREVIEW_TARGET`,
   `PREVIEW_APP_URL` (`APP_URL`), `PREVIEW_AUTH_URL` (`AUTH_URL`),
   `PREVIEW_LOGIN_URL` and `PREVIEW_TEST_ORG_ID`.
2. **Preflight** — `GET $APP_URL` must return 200. Does **not** use
   `/api/health` (it 401s without auth). Fails with "preview not reachable /
   not yet deployed" otherwise.
3. **Browser login** — Playwright drives a headless browser to the Keycloak login
   URL (`$LOGIN_URL`; the app's own login page offers only GitHub, GitLab and
   Bitbucket), completes the real Keycloak login with the seeded creds, and asserts the
   post-login home screen loads. The flow mirrors
   `OpenHands/OpenHands-Cloud`'s `e2e_tests/utils/preview-auth.ts`:
   - A route guard aborts any navigation that leaves the two approved preview
     origins; on the auth host only `/realms/` and `/resources/` are allowed.
   - Fills `#username` (email) + `#password`, clicks `#kc-login`, races
     leaving-`/realms/` (success) vs. "invalid username or password" (reject).
4. **Positive smoke** — asserts `[data-testid=home-screen]` +
   `[data-testid=home-chat-launcher]` visible; `GET /api/organizations/{org}/me`
   → 200 with `email` match and `role=member`; reload → home still visible
   start a conversation (type into
   `[data-testid=chat-input]`, click `[data-testid=submit-button]`, wait for
   `/conversations/{id}`) to prove the backend write path. Screenshots each step.
5. **Negative case** — fresh page, same email, wrong password; asserts
   Keycloak rejects with "invalid username or password". Screenshot captured.
6. **Evidence** — `evidence/*.png` + `evidence/run-log.json` (PR, app/auth
   URLs, org ID, timestamps, per-step pass/fail). The deterministic org is
   `deployment.TEST_ORG_ID`, derived from the seed organization name.
7. **Report** — prints a human-readable pass/fail summary and posts the full
   run log as the automation run's `status_detail`. The completion callback
   fires on every exit path (success and failure).

## Credentials

The seeded test identity is injected as environment variables and is **never**
printed, logged, or written to artifacts:

| Variable | Notes |
|---|---|
| `PREVIEW_TEST_EMAIL` | Also the Keycloak username (`registrationEmailAsUsername=true`). |
| `PREVIEW_TEST_USERNAME` | Must equal `PREVIEW_TEST_EMAIL`; the script enforces this. |
| `PREVIEW_TEST_PASSWORD` | Never echoed. |

An optional **instance-admin** identity lets a run exercise
admin-gated happy paths and org-bound-API-key rejection the member cannot. It
is a separate seeded user resolved the same way and subject to the same
never-echo rule; absent means not provisioned for the run:

| Variable | Notes |
|---|---|
| `PREVIEW_ADMIN_EMAIL` | Also the Keycloak username. |
| `PREVIEW_ADMIN_USERNAME` | Must equal `PREVIEW_ADMIN_EMAIL`; the script enforces this. |
| `PREVIEW_ADMIN_PASSWORD` | Never echoed. |

Before every screenshot, `mask_secrets()` blanks `#password`, masks
`#username`, and replaces the email text anywhere it renders in the DOM
(Keycloak username field, settings sidebar footer).

## Deploying as an automation

Label a PR `verify-this` in a supported source repo to verify it on a feature
preview. Only users with write access or above (write, maintain, admin) on the
source repo can start a run: for anyone else the runner removes the label, says
so on the PR, and stops before building anything.

| Source repo | Image pinned | Values key | Served at |
|---|---|---|---|
| `OpenHands/enterprise` | `ghcr.io/openhands/enterprise-server:sha-<full head sha>` | `openhands.image` | `/` |
| `OpenHands/OpenHands` | `ghcr.io/openhands/agent-canvas:sha-<7-char head sha>` | `openhands.agent-canvas.image` | `/canvas/` |
| `OpenHands/automation` | `ghcr.io/openhands/automation:sha-<full head sha>` | `openhands.automation.image` | `/api/automation` |
| `OpenHands/software-agent-sdk` | `ghcr.io/openhands/agent-server:<full head sha>-python` | `openhands.runtime.image` | conversation sandboxes |

Each run:

1. Works out which related PRs must be deployed with it. Candidates are open,
   non-fork PRs in the other supported repos that the PR's description links
   to or that mention it; when there are any, one LLM call picks the ones the
   change cannot be tested without (at most one per repo) and says why.
   Waits up to 8 minutes, shared across them, for every pinned image, but stops
   early with the reason when one never will be: the PR comes from a fork (fork
   PRs can't push to GHCR), the repo's build workflow for that head failed or
   is waiting for approval, or no build has started after 2 minutes (GitHub
   skips `pull_request` workflows while a PR has merge conflicts).
2. Closes any open deploy-repo PR left by an earlier run for the same source
   PR, points the branch `verify-<repo>-<N>` at `main`, pins every image in
   its app's staging `version.yaml`, and opens a new
   `feature` PR, so every run gets a fresh preview.
3. Waits up to 12 minutes until the preview's server started after the pin,
   its Keycloak serves the preview realm, and the changed app answers.
4. Starts an agent conversation that follows `scripts/verification_prompt.md`:
   it reads the source PR, runs the smoke script, tests the feature, and posts
   the evidence comment on the source PR, the one that was labelled. Its
   screenshots are uploaded as GitHub attachments of that PR's repo, so
   nothing is committed to the PR. The upload uses the `all-hands-bot`
   personal access token, because the automation's GitHub App token gets a 404
   from the upload endpoint. The runner then turns any screenshot the comment
   only linked into an embedded image, and ends the comment with a
   `Components under test` section. That section lists the version of every
   component the run used: the image tag set for this run (the PR's pins) or
   else the tag the chart ships (`deployment.COMPONENTS` lists them), the chart
   version or commit, what the running app reports at `/server_info`, and this
   plugin's version and commit. The runner writes it, not the agent, so it
   does not depend on the agent. If a version cannot be read, the section
   says so in its row.
5. Closes the deploy-repo PR, deletes its branch, and removes `verify-this`. If
   the agent left no evidence comment, the source PR says so. If the run could
   not finish, the error goes on the deploy-repo PR and the source PR gets a
   link to it, because source PRs can be public. Re-add the label to run again.
   The result is PASS, FAIL (a check that ran failed), NEEDS CLARIFICATION, or
   COULD NOT RUN (the environment stopped the checks, so it says nothing about
   the change).

A `verify-this` label on a deploy-repo PR tests that PR's own
preview. The PR must target `main`. If it has no `feature` label the runner
adds it and waits for the new preview; if it already has one, the runner waits
until the head commit is 8 minutes old (a deploy-repo change may not restart
the app) and the preview answers. The agent posts the evidence on that PR, and
the runner only removes `verify-this`: it never closes someone's PR.

A `verify-this-on-vm` label on an `OpenHands/enterprise` PR tests the PR's code on the
fleet VM (`deployment.INSTANCE`) instead of a deploy-repo preview. The runner reads the
runs of the fleet workflow (`deployment.FLEET_WORKFLOW`) in the infra repo. If a run on that instance is still
going, or ended less than 30 minutes ago, someone may be using the VM: the runner
comments on the PR, removes the label and stops, and the label can be added again
later. Otherwise the runner:

1. waits for the PR's `enterprise-server` image;
2. builds the `OpenHands-Cloud` chart from its default branch with that image tag
   and releases it to the channel `verify/enterprise-<N>` (`channel_release.py`).
   It downloads pinned, checksummed copies of `helm`, `yq` and the `replicated`
   CLI, and refuses any channel that does not start with `verify/`;
3. runs the fleet workflow's clean install operation (`deployment.CLEAN_INSTALL`) on that instance with that channel,
   which wipes the VM and installs the release;
4. runs its seed-test-login operation (`deployment.SEED_TEST_IDENTITY`), because the clean install removed the test login;
5. waits until the app and its Keycloak answer, then starts the same agent loop.

The stages share the run's 30 minutes. Each gets what is left after the last 10
minutes, which stay for the agent, and a stage that cannot start in time ends
the run with "could not run". Releasing needs the `REPLICATED_API_TOKEN` secret;
the runner uses it and the agent conversation does not receive it. Conversations
use the install's built-in LLM. The seed creates the test org without a LiteLLM
team, so that LLM has a key only in the member's Personal Workspace; the smoke
script picks it in the sidebar's org switcher (step `positive:workspace`) before
its conversation steps, and the agent is told to do the same. The runner checks
that `REPLICATED_API_TOKEN` exists before it releases or wipes anything. The
agent signs in at the Keycloak URL because the app's login page offers only
GitHub and GitLab.

Store the `PREVIEW_TEST_*` secrets (and optionally `PREVIEW_ADMIN_*`) first,
and `ALL_HANDS_BOT_GITHUB_TOKEN`: a personal access token with write access to
the source repos, which uploads the screenshots.
The account's GitHub connection must be able to read the source repos and this
repo, push branches and open PRs on the deploy repo, label and comment
on source PRs, and run workflows on the infra repo (the fleet VM). Then
install from a checkout:

```bash
OPENHANDS_API_KEY=... python3 scripts/install_automation.py \
  --host https://app.all-hands.dev [--ref main]
# later, ship a new runner or source-repo list to the same automation:
OPENHANDS_API_KEY=... python3 scripts/install_automation.py --host ... --update <automation_id>
```

`scripts/deployment.py` names the repos, hosts and fleet a run works against. A public copy of this plugin
ships placeholder values there. Copy that file, put in your own values, keep your copy private, and pass it with
`--deployment PATH`; the installer then bundles your file instead of `scripts/deployment.py`.

The installer uploads `automation_main.py`, `preview_pr.py` and
`automation_setup.sh` (bundled as the `setup.sh` the dispatcher runs) as a
custom-automation tarball with a 1800s timeout, the service maximum. The
trigger is `pull_request.labeled`, filtered to `verify-this` on the repos in
`deployment.TARGETS`. On each run the runner clones this repo at `--ref` and
reads the prompt from there, so prompt and script changes on that ref apply
without reinstalling. It builds its own agent because the service's prompt and
plugin presets disable the browser tool. The plugin-spec endpoint cannot fetch
this private repo on Cloud/OHE, so the plugin ships no `automation` manifest.

Every name of a repo, host or fleet instance lives in `scripts/deployment.py`;
the other scripts hold none (a test enforces it). To support another source
repo, add an entry to `deployment.TARGETS` with the image its CI publishes per
PR head, its tag format, the values key that pins it, and where the preview
serves it. Then re-run the installer with `--update`. The repo also needs a `verify-this` label, and the OpenHands
GitHub App must receive its events.

`scripts/preview_verification.py` also runs on its own as the deterministic
smoke check. It reads `PREVIEW_TARGET`, `PREVIEW_APP_URL`, `PREVIEW_AUTH_URL`,
`PREVIEW_LOGIN_URL` and `PREVIEW_TEST_ORG_ID`, which the runner sets in the smoke
command it gives the agent.

## Constraints

- Never echoes `PREVIEW_TEST_PASSWORD` or `PREVIEW_TEST_EMAIL`.
- Does not modify, rotate, or delete the seeded identity or org.
- Does not touch production auth or bypass GitHub security.
- Bounded run — 30s per browser action; the automation run times out at 1800s.
- Calls the completion callback on every exit path (success and failure).

## Related Skills

- `validation-comment` — writing up the result as a PR validation comment.
- `canvas-impact-analysis` — Canvas UI impact assessment (standalone / SaaS /
  self-hosted-OHE VM) for the PR under test; narrower than, and complements,
  the private `ohe-impact-analysis` and `saas-impact-analysis` skills.
