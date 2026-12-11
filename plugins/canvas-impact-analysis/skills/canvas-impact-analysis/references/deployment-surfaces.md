# Deployment surfaces and rollout channels

Where a change lands, and how it gets there. Verify against the live repos each
run — pins, values, and defaults move. Sources checked 2026-12:

## Repos and what ships from them

| Repo | Ships | Reaches surfaces via |
|---|---|---|
| `OpenHands/enterprise` | `enterprise-server` image (`ghcr.io/openhands/enterprise-server:sha-<full head sha>` per PR head) | SaaS per-env image-pin bumps; OHE via the `OpenHands/OpenHands-Cloud` chart `image.tag` bump → next KOTS release |
| `OpenHands/OpenHands` | canvas frontend + app server; `agent-canvas` image `:sha-<7-char head sha>`; also carries `/enterprise` code on some branches | OSS canvas users on merge; SaaS/previews via `openhands.agent-canvas.image` pin |
| `OpenHands/software-agent-sdk` | `agent-server` image (`:sha-<full sha>-python`) | conversation sandboxes via `openhands.runtime.image` pin |
| `OpenHands/automation` | automation service image | SaaS per-env; dispatch behavior gated by Enterprise endpoints existing |
| `OpenHands/OpenHands-Cloud` | Helm chart (`charts/openhands/...`) + Replicated config | SaaS environments and OHE installs — chart values decide bundled components (MinIO, Keycloak, LiteLLM) |
| `OpenHands/extensions` | skills/automations catalogs, env-pin `EXTENSIONS_REF=<repo>@<sha>` | loaded into conversation sandboxes; no image, no build wait |

## SaaS environments

- **production** `app.all-hands.dev`, **staging**, **dev** — separate LLM proxies
  (`llm-proxy.<env>.all-hands.dev`), separate deploy values, separate image pins.
- **feature previews** `pr-<N>.<preview domain>` — per-PR pins; chart is built
  from the deploy repo's default branch; Keycloak serves a preview realm.

Environment-specific values live in the deploy repo (`saas-deploy`-managed
secrets/values are **not readable** — anything about their contents is *not
verified (no access)*).

## Self-hosted OHE (customer installs)

- Replicated embedded-cluster VM installs: app version = chart `image.tag`
  values → delivered by the next KOTS release. Customers control upgrade
  timing, so a behavior change has a natural staging window **only** here.
- Helm installs (AKS/GKE/EKS/local-kind docs in `OpenHands-Cloud`): same chart,
  customer-run upgrades.
- Chart defaults decide bundled state: e.g. `LITELLM_DEFAULT_MODEL` commented
  out → seeded org defaults use the `litellm_proxy/` model prefix;
  `minio.persistence.enabled` default decides upgrade data loss. Read
  `charts/openhands/values.yaml` and `templates/_env.yaml` at the pins in
  question; never from memory.
- Replicated config options are the customer's only opt-out surface; app-level
  behavior below the route layer has **no opt-out** unless a chart env var or
  config option gates it — say which when one exists.

## OSS canvas / SDK / automation consumers

- OSS agent-canvas users get frontend/app changes on merge + release.
- SDK changes reach every conversation sandbox through the runtime image pin.
- Automation service changes can require **Enterprise-first ordering**: an
  Automation image that calls a new Enterprise route fails runs against any
  deployment where the route does not exist yet. Name the gate and the fail
  mode (before-allocation refusal, upgrade message) in the matrix.

## Sequencing and revert facts to check

- Which image/chart/release actually carries the change (open PR? merged to
  main? in a release tag? pinned anywhere yet?).
- Ordering gates between repos (Enterprise route before Automation image; chart
  bump before KOTS release).
- Revert symmetry: does undoing the change restore the old behavior, or does
  the first forward step make the revert destructive (pod replacement wiping
  `emptyDir`, deleted credentials needing re-entry, one-way migrations)?
- Migration presence: DB migrations make rollback versions incompatible.
