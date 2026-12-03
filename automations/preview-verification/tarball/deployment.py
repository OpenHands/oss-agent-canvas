"""Placeholder deployment values: the repos, hosts and fleet this automation works against.

The public copy of this plugin ships this file as deployment.py. Copy it, replace the `example` values with
your own, and install with `install_automation.py --deployment PATH`. Keep your copy out of any public repo.

Only the runner imports this. The scripts the agent runs (preview_verification.py, upload_screenshots.py)
get what they need from environment variables the runner sets.
"""

import uuid

# The repo whose PRs deploy a feature preview.
DEPLOY_REPO = "OpenHands/saas-deploy"

# The stored secret whose token the run uses for GitHub. The deploy repo is private and the
# default GITHUB_TOKEN cannot see it, so this deployment registers GITHUB_OPENHANDS_SOFTWARE_FACTORY
# (all-hands-bot with push+triage+pull on saas-deploy) and the run fetches that instead.
GITHUB_TOKEN_SECRET = "GITHUB_OPENHANDS_SOFTWARE_FACTORY"

# The automation-service webhook source a verify-this label arrives through. "github" is the
# built-in GitHub integration; deployments that register a custom webhook (e.g. "github-events"
# when the service listens behind a tunnel) override this in their private deployment.py.
GITHUB_EVENT_SOURCE = "github-events"

# The repo the runner clones at run time for the agent's prompt and scripts, at the ref the installer was given.
PLUGIN_REPO = "https://github.com/OpenHands/oss-agent-canvas"

# Source repo -> where its per-PR head is pinned in DEPLOY_REPO and where the preview serves it.
# An image entry pins a Docker image under `values_key`; an env entry (has `env`) sets a single
# env var, so its repo ships no image and needs no build wait.
# Adding a source repo: add an entry here and re-run install_automation.py --update.
TARGETS = {
    "OpenHands/enterprise": {
        "image": "ghcr.io/openhands/enterprise-server",
        "build_workflow": "ghcr-build.yml",
        "values_file": "app/openhands/environments/staging/version.yaml",
        "values_key": "openhands.image",
        "tag_format": "sha-{sha}",
    },
    "OpenHands/OpenHands": {
        "image": "ghcr.io/openhands/agent-canvas",
        "build_workflow": "docker.yml",
        "values_file": "app/openhands/environments/staging/version.yaml",
        "values_key": "openhands.agent-canvas.image",
        "tag_format": "sha-{sha:.7}",
        "served_at": "/canvas/",
    },
    "OpenHands/automation": {
        "image": "ghcr.io/openhands/automation",
        "build_workflow": "ghcr-build.yml",
        "values_file": "app/automation/environments/staging/version.yaml",
        "values_key": "openhands.automation.image",
        "tag_format": "sha-{sha}",
        "served_at": "/api/automation",
        "ready_path": "/api/automation/ready",
    },
    "OpenHands/software-agent-sdk": {
        "image": "ghcr.io/openhands/agent-server",
        "build_workflow": "server.yml",
        "values_file": "app/openhands/environments/staging/version.yaml",
        "values_key": "global.agentServerImage",
        "tag_format": "{sha}-python",
        "agent_note": (
            "This image is the agent-server inside every conversation sandbox the preview starts, "
            "so exercise the change by starting conversations there."
        ),
    },
    "OpenHands/extensions": {
        "env": "EXTENSIONS_REF",
        "label": "Extensions skills",
        "values_file": "app/openhands/environments/staging/version.yaml",
        "values_key": "global.agentServerEnv",
        "value_format": "{repo}@{sha}",
        "unset_value": "main",
        "agent_note": (
            "This change reaches the preview as the `EXTENSIONS_REF` env var, which the agent-server "
            "reads as the ref it loads public skills from, so exercise it by starting conversations "
            "that trigger the skill."
        ),
    },
}

# Repos whose PRs can be verified on a fleet VM.
VM_REPOS = ("OpenHands/enterprise",)

# Feature preview hosts, formatted with the DEPLOY_REPO PR number `pr`.
PREVIEW_APP_URL = "https://pr-{pr}.staging.all-hands.dev"
PREVIEW_AUTH_URL = "https://pr-{pr}.auth.staging.all-hands.dev"

KEYCLOAK_REALM = "allhands"
KEYCLOAK_CLIENT_ID = "allhands"

# The preview seed job creates this organization for the seeded test login, with an id derived from this name.
# preview_seed.py (saas-deploy) creates the org with this exact uuid5 seed and shares the id with preview_verification.py.
TEST_ORG_SEED = "openhands-feature-preview-test-organization"
TEST_ORG_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, TEST_ORG_SEED))

# Fleet VM, driven by a workflow in INFRA. Hosts are formatted with the instance name `instance`.
INFRA = "example-org/infra-repo"
FLEET_WORKFLOW = "fleet.yaml"
# The workflow starts the title of each of its runs with this, formatted with the instance name.
FLEET_RUN_TITLE = "Fleet {instance} "
INSTANCE = "fleet-vm-1"
# A clean install wipes the cluster, so the seeded test login is created again afterwards.
CLEAN_INSTALL = "reinstall-cluster"
SEED_TEST_IDENTITY = "create-test-login"
VM_APP_URL = "https://app.{instance}.fleet.example.test"
VM_AUTH_URL = "https://auth.{instance}.fleet.example.test"

# The PR's image is released to a Replicated channel built from this repo's chart.
OPENHANDS_CLOUD = "OpenHands/OpenHands-Cloud"
CHART_DIR = "charts/openhands"
CHART_VALUES = f"{CHART_DIR}/values.yaml"
# A feature preview deploys the published chart. Its version is locked in each app's Chart.lock, and the
# chart's source is the OpenHands-Cloud tag formatted with that `version`.
CHART_NAME = "openhands"
CHART_TAG = "openhands/{version}"

# The components the evidence comment lists, as (label, image repository). A component's version is the image tag
# set for this run, or else the tag the chart ships for that image.
COMPONENTS = (
    ("Enterprise server", "ghcr.io/openhands/enterprise-server"),
    ("Agent server (Software Agent SDK)", "ghcr.io/openhands/agent-server"),
    ("Agent Canvas (OpenHands)", "ghcr.io/openhands/agent-canvas"),
    ("Automation service", "ghcr.io/openhands/automation"),
    ("Runtime API", "ghcr.io/openhands/runtime-api"),
    ("Integrations hub", "ghcr.io/openhands/integrations-hub"),
    ("Plugin directory server", "ghcr.io/openhands/plugin-directory-server"),
    ("Plugin directory client", "ghcr.io/openhands/plugin-directory-client"),
)

# The `/` marks a channel as disposable for the cloud repo's stale-channel cleanup. The prefix is also the
# only thing that keeps the release code away from Stable, Beta and Unstable, so `publish_release` checks it.
CHANNEL_PREFIX = "verify/"

# What the public copy of this plugin must not contain. Every constant above is in PRIVATE or PUBLIC, and the
# tests fail for one that is in neither. PRIVATE_TERMS are further words to keep out. This file is the
# placeholder, so none of them hold your real values here.
PRIVATE = (
    "DEPLOY_REPO", "PLUGIN_REPO", "PREVIEW_APP_URL", "PREVIEW_AUTH_URL", "KEYCLOAK_REALM", "KEYCLOAK_CLIENT_ID",
    "TEST_ORG_SEED", "TEST_ORG_ID", "INFRA", "FLEET_WORKFLOW", "FLEET_RUN_TITLE", "INSTANCE", "CLEAN_INSTALL",
    "SEED_TEST_IDENTITY", "VM_APP_URL", "VM_AUTH_URL",
)
PRIVATE_TARGET_FIELDS = ("values_file",)
PRIVATE_TERMS = ()
PUBLIC = (
    "TARGETS", "VM_REPOS", "OPENHANDS_CLOUD", "CHART_DIR", "CHART_VALUES", "CHART_NAME", "CHART_TAG", "COMPONENTS",
    "CHANNEL_PREFIX", "GITHUB_EVENT_SOURCE", "GITHUB_TOKEN_SECRET",
)
