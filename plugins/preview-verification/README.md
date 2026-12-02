# Preview Verification Plugin

Automated verification of a deploy-repo feature-preview deployment: traces the PR to the upstream change, logs in as the seeded test member through real Keycloak, runs a positive smoke flow and a negative auth case, tests the actual feature in the browser, and posts a structured evidence comment with screenshots.

## Overview

Given a deploy-repo feature PR number, this plugin drives a headless browser
through the real Keycloak login flow as the **seeded preview-test member** and
captures evidence:

1. **Preflight** — `GET https://pr-<N>.<preview domain>` returns 200
   (preview is up; `/api/health` is not used — it 401s without auth).
2. **Positive login** — Keycloak username/password login at the Keycloak login
   URL (the app's own login page offers only GitHub, GitLab and Bitbucket), asserts the Canvas home screen loads, asserts
   the session survives a reload, and proves backend integration by hitting
   `/api/organizations/{org}/me` (200, `role=member`) and starting a
   conversation.
3. **Negative auth case** — a wrong-password login is rejected by Keycloak
   ("invalid username or password").
4. **Evidence** — screenshots + `run-log.json` (PR, URLs, timestamps, per-step
   pass/fail) written to `./evidence`, plus a concise pass/fail summary posted
   as the automation run's `status_detail`.

This is **only** the auth + UI exercise + evidence layer. It does not build
the surrounding verifier/fixer/failure-loop automation.

## Credentials

The seeded test identity is injected as environment variables and is **never**
printed, logged, or written to artifacts:

- `PREVIEW_TEST_EMAIL` (also the Keycloak username — `registrationEmailAsUsername=true`
  means the username **must** equal the email)
- `PREVIEW_TEST_USERNAME` (equals `PREVIEW_TEST_EMAIL`)
- `PREVIEW_TEST_PASSWORD`

An optional **instance-admin** identity lets verification
exercise admin-gated happy paths and org-bound-API-key rejection that the
member cannot. It is a separate seeded user, resolved the same way and subject
to the same never-echo rule; absent means not provisioned for the run:

- `PREVIEW_ADMIN_EMAIL` (also the Keycloak username)
- `PREVIEW_ADMIN_USERNAME` (equals `PREVIEW_ADMIN_EMAIL`)
- `PREVIEW_ADMIN_PASSWORD`

Before every screenshot, the email is masked in the DOM wherever it renders
(the Keycloak `#username` input, the settings sidebar footer, any text node
containing it).

## Deploying as an automation

Label a PR `verify-this` in a supported source repo to verify it on a feature
preview. Only users with write access or above (write, maintain, admin) on the
source repo can start a run: for anyone else the runner removes the label, says
so on the PR, and stops before building anything.

| Source repo | Image pinned / env set | Values key | Served at |
|---|---|---|---|
| `OpenHands/enterprise` | `ghcr.io/openhands/enterprise-server:sha-<full head sha>` | `openhands.image` | `/` |
| `OpenHands/OpenHands` | `ghcr.io/openhands/agent-canvas:sha-<7-char head sha>` | `openhands.agent-canvas.image` | `/canvas/` |
| `OpenHands/automation` | `ghcr.io/openhands/automation:sha-<full head sha>` | `openhands.automation.image` | `/api/automation` |
| `OpenHands/software-agent-sdk` | `ghcr.io/openhands/agent-server:<full head sha>-python` | `openhands.runtime.image` | conversation sandboxes |
| `OpenHands/extensions` | `EXTENSIONS_REF=OpenHands/extensions@<full head sha>` (env var, no image) | `global.agentServerEnv` | conversation sandboxes |

Most source repos are **image-pinned**: a per-PR image is published by the repo's CI,
the runner pins it in the deploy-repo values file, and the preview serves it.
`OpenHands/extensions` is **env-pinned** instead: its head reaches the preview as the
`EXTENSIONS_REF` environment variable, not an image. The OpenHands-Cloud chart serialises
`global.agentServerEnv` into the agent-server's `OH_AGENT_SERVER_ENV`, and the SDK reads
`os.environ.get("EXTENSIONS_REF", "main")` to decide which ref it loads public skills from.
An env pin ships no image, so it has **no build and no `build_workflow` to wait for**; the
runner sets the value from the PR head and the preview loads it in every conversation sandbox.
`deployment.TARGETS` entries with an `env` key are env pins; the rest are image pins.

Each run:

1. Works out which related PRs must be deployed with it. Candidates are open,
   non-fork PRs in the other supported repos (image-pinned **and** env-pinned,
   so an `OpenHands/extensions` PR is a valid candidate) that the PR's
   description links to or that mention it; when there are any, one LLM call
   picks the ones the change cannot be tested without (at most one per repo) and
   says why. The prompt marks each candidate as an image pin or an env pin so
   the model weighs both the same way.
   Waits up to 8 minutes, shared across them, for every pinned **image**, but
   stops early with the reason when one never will be: the PR comes from a fork
   (fork PRs can't push to GHCR), the repo's build workflow for that head failed
   or is waiting for approval, or no build has started after 2 minutes (GitHub
   skips `pull_request` workflows while a PR has merge conflicts). Env pins set
   an env var from the PR head, not an image, so there is no build to wait for
   and they are skipped in this step.
2. Closes any open deploy-repo PR left by an earlier run for the same source
   PR, points the branch `verify-<repo>-<N>` at `main`, pins every image and
   sets every env var in its app's staging `version.yaml`, and opens a new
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
`ALL_HANDS_BOT_GITHUB_TOKEN` (a personal access token with write access to the
source repos, for the screenshots), and `REPLICATED_API_TOKEN` if you use
`verify-this-on-vm`.
The account's GitHub connection must be able to read the source repos, this repo
and `OpenHands/OpenHands-Cloud`, push branches and open PRs on
the deploy repo, label and comment on source PRs, and run workflows on
the infra repo (the fleet VM). Then install from a checkout:

```bash
OPENHANDS_API_KEY=... python3 scripts/install_automation.py \
  --host https://app.all-hands.dev [--ref main]
# later, ship a new runner or source-repo list to the same automation:
OPENHANDS_API_KEY=... python3 scripts/install_automation.py --host ... --update <automation_id>
```

`scripts/deployment.py` names the repos, hosts and fleet a run works against. A public copy of this plugin
ships placeholder values there. Copy that file, put in your own values, keep your copy private, and pass it with
`--deployment PATH`; the installer then bundles your file instead of `scripts/deployment.py`.

The installer uploads `automation_main.py`, `preview_pr.py`, `vm_fleet.py`,
`channel_release.py` and `automation_setup.sh` (bundled as the `setup.sh` the
dispatcher runs) as a
custom-automation tarball with a 1800s timeout, the service maximum. The
trigger is `pull_request.labeled`, filtered to `verify-this` on the repos in
`deployment.PIN_TARGETS` (image- and env-pinned). On each run the runner clones this repo at `--ref` and
reads the prompt from there, so prompt and script changes on that ref apply
without reinstalling. It builds its own agent because the service's prompt and
plugin presets disable the browser tool. The plugin-spec endpoint cannot fetch
this private repo on Cloud/OHE, so the plugin ships no `automation` manifest.

Every name of a repo, host or fleet instance lives in `scripts/deployment.py`;
the other scripts hold none (a test enforces it). To support another source
repo, add an entry to `deployment.TARGETS`. For an image-pinned repo give the
image its CI publishes per PR head, its tag format, the values key that pins it,
and where the preview serves it. For an env-pinned repo (one whose head reaches
the preview as an environment variable, like `OpenHands/extensions`) give the
`env` var name, its `values_file`/`values_key` env map, a `value_format` (e.g.
`{repo}@{sha}`) and the `unset_value` the chart defaults to; it needs no image
or build. Then re-run the installer with `--update`. The repo also needs a
`verify-this` label, and the OpenHands GitHub App must receive its events.

`scripts/preview_verification.py` also runs on its own as the deterministic
smoke check. It reads `PREVIEW_TARGET`, `PREVIEW_APP_URL`, `PREVIEW_AUTH_URL`,
`PREVIEW_LOGIN_URL` and `PREVIEW_TEST_ORG_ID`, which the runner sets in the smoke
command it gives the agent.

## Constraints

- Never echoes `PREVIEW_TEST_PASSWORD` or `PREVIEW_TEST_EMAIL`.
- Does not modify, rotate, or delete the seeded identity or org.
- Does not touch production auth or bypass GitHub security.
- Calls the completion callback on every exit path (success and failure).

## Reference

- The deploy repo's preview seed job: how the identity and org are seeded (username=email rule, member
  role, test org) and its namespace guard.
- The deploy repo's preview application set: how the `pr-<N>` hosts are derived.
- `OpenHands/OpenHands-Cloud` → `e2e_tests/tests/preview-smoke.spec.ts` and
  `e2e_tests/utils/preview-auth.ts` (reference login flow this script mirrors)
