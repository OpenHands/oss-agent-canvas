# Comment template

The posted comment follows this skeleton. Sections are fixed so readers can
scan across assessments; drop "What changed" for shallow PRs, never drop
Verdict, matrix, Validation, or Rollout. Keep every claim either
executed-validated, statically grounded in a `path:line` you read, or marked
*not verified*.

```markdown
## Impact assessment: <audience — OHE / SaaS / full fleet>

> [!WARNING]
> <only when something is destructive or irreversible on upgrade or revert:
> what happens, which installs it hits, what to do first>

**Verdict:** <1–4 plain sentences: what changes, for whom, the deciding
variable, additive / behavior-changing / posture, opt-out or not.>

### What changed

<only for deep assessments — numbered, with `path:line`; else omit>

| Result | <deployment / environment> | <deciding-variable column(s)> | Behavior (before → after) |
|---|---|---|---|
| 🟢 fixed | ... | ... | ... |
| 🟢 unchanged | ... | ... | ... |
| 🟡 changed | ... | ... | ... |
| 🟡 needs follow-up | ... | ... | ... |
| 🔴 broken | ... | ... | ... |

<sub>Validation: <what was validated and how — executed probes / chart render
at both revisions / live env / unit tests, including the base-branch failure
for fixes. Then: what is NOT verified and why (no access, not deployed).></sub>

**Customer installs:**          <!-- OHE audience; for SaaS use "SaaS behavior:" -->
- <only matrix-grounded observations; name chart values / config options by key>
- <if a knob exists, name it; if none, say there is no opt-out>

**Rollout:** <merge state → image/chart/release → which pins per surface;
ordering gates; revert path and symmetry; migration presence.>

<details><summary>Changed symbols and call sites</summary>

- `<symbol>` (`path:line`): callers/consumers and the load-bearing note.
- <unchanged-but-load-bearing code belongs here too>

</details>

---
This analysis was produced by an AI agent (OpenHands) on behalf of @<user>.
```

## Worked mini-example

Condensed from a real assessment (bundled-MinIO fix) to show calibration:

```markdown
## Impact assessment: OHE / self-hosted

> [!WARNING]
> The first upgrade restarts the bundled MinIO pod on each install that runs
> it. If `minio.persistence.enabled` is `false`, the restart deletes the stored
> objects. Back up these objects before you upgrade.

**Verdict:** This PR fixes MinIO root access on hosts with 202 or more cores.
It works with the Replicated and chart defaults. Each install with bundled
MinIO restarts MinIO one time. You can override the new values with
`minio.environment.GOMAXPROCS` and `minio.environment.MINIO_API_TRANSITION_WORKERS`.
No setting prevents the restart.

| Result | Deployment | MinIO CPU limit / storage | Behavior (before → after) |
|---|---|---|---|
| 🟡 changed | Helm, bundled MinIO, chart defaults | `100m` / `emptyDir` | Go uses node cores → 1 CPU; restart **deletes objects** |
| 🟢 fixed | Replicated / EC, host ≥ 202 cores | `2` / PVC | root access fails → root access works |
| 🟢 unchanged | Helm with external S3 | MinIO off | no MinIO; no change |

<sub>Validation: The OHE values come from the chart and Replicated defaults.
With MinIO on, `helm template` shows only the two new env vars. A local run of
the bundled image gave these results. Customer core counts and CPU limits are
not verified.</sub>

**Customer installs:**
- The new env vars change the MinIO pod template. Thus the first upgrade
  replaces the pod. S3 is not available during the restart.
- An install with no MinIO CPU limit still uses all node cores. On a host with
  202 or more cores, set a CPU limit or set `MINIO_API_TRANSITION_WORKERS`.

**Rollout:** The next `openhands` chart release contains the change.
Replicated installs get it from the next KOTS release that uses that chart.
A revert removes the env vars and restarts MinIO again; the `emptyDir` data
loss also applies to the revert.

<details><summary>Changed symbols and call sites</summary>

- `minio.environment.GOMAXPROCS` … (`charts/openhands/values.yaml:921-934`):
  rendered only by the minio subchart Deployment/StatefulSet env loop.
- `templates/NOTES.txt:17-32`: prints the upgrade warning only when
  `minio.enabled`, `persistence.enabled=false`, and no live `GOMAXPROCS`.

</details>

---
This analysis was produced by an AI agent (OpenHands) on behalf of @<user>.
```

## Calibration notes

- **Result emojis are earned, not assigned.** 🟢 fixed requires a demonstrated
  before-failure and after-success (executed or live). 🟡 changed means the
  behavior differs with no functional break; 🔴 broken means a regression; 🟡
  needs follow-up means the change ships broken unless another PR/rollout step
  lands first — name that dependency in the row.
- **Posture changes** (security stance, no functional break) still get rows,
  marked `changed (posture)`, and the verdict names the posture plainly.
- **The Validation line is the honesty budget.** Separate *standalone-validated
  against real extracted code* from *live* from *chart defaults* from *not
  verified*. An unverified population ("how many org rows hold this shape") is
  never estimated — it decides whether a risk is a footnote or a blocker, so
  say a prod read-replica check would settle it, and stop there.
- **Reply, don't repost.** Corrections go as a reply to your own assessment
  comment; note what changed ("the matrix originally listed surfaces twice
  … retracted: load-time canonicalization is in-memory only") so the thread
  shows the correction, not a silent rewrite.
- **The comment may be public.** No credentials, tokens, cookies, or private
  hostnames. Internal URLs that appear in public chart values may be cited;
  values-file contents you could not read are cited as *not verified*, never
  guessed.
