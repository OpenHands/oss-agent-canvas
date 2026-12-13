# Automation improvement discovery

```mermaid
flowchart TD
    Start["Weekly or on-demand run"] --> Collect["Collect authorized findings and source health"]
    Collect --> Ledger["Reconcile source revisions and finding dispositions"]
    Ledger --> Retry["Verify or retry due publication decisions"]
    Ledger --> Fresh{"New or eligible deferred findings?"}
    Fresh -->|Yes| Work["Build a compact existing-work catalog"]
    Work --> Rank["Rank with scoped evidence reads and structured finish"]
    Rank --> Validate["Validate coverage and freeze canonical targets"]
    Validate --> Persist["Save decisions and dispositions"]
    Persist --> Publish["Publish each effect and record its receipt"]
    Retry --> Publish
    Publish --> Summary["Refresh affected summaries and the index"]
    Fresh -->|No| Report["Write the private run report"]
    Summary --> Report
```

`FindingSource` translates source records, checks identity and supersession,
and serves scoped reads. The Laminar adapter collects compatible Flow-1
versions and retains uncertain attribution. The ranker pages one cached
population snapshot and can inspect the original prepared finding or its trace.

`WorkDestination` supplies compact work cards and bounded detail reads. It
owns publication, receipt verification, summaries, and the index. Work owned
by another run and recently updated closed improvement issues are available
for matching as read-only work. The validator rejects publication for findings
already attached to an existing issue. The GitHub
adapter carries the canonical repository and issue identity into each
recurrence decision. Readback verifies effect identity, evidence references
and initial labels before the worker records success.

The workflow keeps normalized findings and decisions in an owner-only
SQLite ledger. The model sees only the discovery reads and structured finish.
Each public brief describes the observed impact, a sanitized example, the
proposed change, and acceptance checks for the failure and a healthy control.
The model gets one chance to correct a rejected plan before the worker
validates it for publication.
The worker owns GitHub credentials and supplies them to its GitHub subprocesses.

The same decision and create marker are reused after a crash. A lost response
can be reconciled to a matching issue or comment. Partial recurrence receipts
are saved per effect. Summary and index updates can recover independently, and
a pending decision leaves unrelated findings eligible for ranking.

The index reuses the active run's work catalog and directly checks recent
publication links. When no ranking is needed, a due index refresh uses the
managed topic listing and recent receipts. An unchanged replay before the
next index refresh uses no ranking calls or GitHub operations.
