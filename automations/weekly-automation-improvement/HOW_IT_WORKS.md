# From Signal findings to GitHub topics

## Collect findings and prepare a plan

```mermaid
flowchart TD
    start(["Weekly schedule or on-demand run"]) --> lock{"Worker lock acquired?"}
    lock -->|Busy| overlap(["Exit with skipped_overlap"])
    lock -->|Acquired| existing["Read in-scope GitHub issues and PRs"]
    existing --> source{"Findings input"}
    source -->|Live| laminar["Read persisted Flow-1 findings<br/>from compatible Signal versions"]
    source -->|Frozen file| replay["Load and validate saved inventory"]
    laminar --> backlog["Reconcile handled findings<br/>and newer Signal results"]
    replay --> backlog
    backlog --> discovered{"Existing work read successfully?"}
    discovered -->|No| incomplete(["Report incomplete discovery"])
    discovered -->|Yes| saved{"Saved plan to resume?"}
    saved -->|Yes, publishing run| ready(["Continue to publication"])
    saved -->|No| eligible{"Any eligible findings?"}
    eligible -->|No| mode{"Dry run?"}
    eligible -->|Yes| cards["Pin source for issue guidance<br/>and save the selected Signal records"]
    cards --> rank["OpenHands ranks P0–P3<br/>and identifies recurrences"]
    rank --> check{"Plan valid?"}
    check -->|No| rejected(["Fail run, leave findings pending"])
    check -->|Yes| mode
    mode -->|Yes| preview(["Write a private preview"])
    mode -->|No, with plan| persist["Save the validated plan"]
    persist --> ready
    mode -->|No, without plan| refresh(["Continue to epic refresh"])
```

## Publish and verify GitHub work

```mermaid
flowchart TD
    plan(["Saved plan"]) --> summary["Create or recover the weekly summary issue"]
    summary --> decision{"For each pending decision"}
    decision -->|Superseded| skip["Skip the stale finding"]
    decision -->|New topic| create["Create or recover a structured issue<br/>with readiness and priority labels"]
    decision -->|Recurrence| recur["Post or recover the recurrence comment<br/>and refresh managed evidence"]
    create --> readback{"GitHub confirms all<br/>required writes?"}
    recur --> readback
    readback -->|Yes| receipt["Save receipt and mark<br/>referenced findings handled"]
    readback -->|No| pending["Keep decision pending<br/>for the next publishing run"]
    receipt --> weekly["Update weekly summary<br/>with verified links and pending work"]
    pending --> weekly
    skip --> weekly
    summary -->|No decisions left| weekly
    weekly --> epic["Refresh the persistent epic<br/>with currently open issues"]
    nofindings(["No eligible findings"]) --> epic
    epic --> report(["Write a private run report<br/>with status, pending findings and budget"])
```

Laminar supplies Flow-1 analysis and cluster hints. Discovery reads the stored
records with their coverage and attribution limits. A cluster can contain
several mechanisms, and a mechanism can span automations or clusters. The
agent can use scoped reads to check the original evidence.

Source revisions are pinned only when the agent ranks a new batch. The agent
reads the private preparation brief and evidence directly from the worker.
Ranking, validation, and publication use the same archived set of selected
Signal records. The reader verifies the archive hash and saved plans continue
using their recorded evidence paths.
The validated plan is persisted before the worker writes to GitHub. Each create
attempt records its stable marker before sending and saves GitHub's ID when
available. A lost response leaves the decision pending until it can be verified.
GitHub holds the issue body and maintainer-controlled priority. Private worker state
tracks observed Signal revisions, publication receipts, and immutable evidence.
The weekly summary links the published work and the epic lists currently open
issues. The epic reads issues from the latest publication directly and uses the
open-issues list to find earlier work. Repository visibility is checked before
adding cross-repository links.

Dry runs can spend ranking inference. They leave GitHub and canonical state
untouched. A publishing run resumes any saved plan before ranking another batch.
Each decision is recorded separately, so a failed write leaves that decision
pending. A failed epic refresh is reported and retried on the next run.
A Signal window with attempts and zero completions is reported as incomplete.
