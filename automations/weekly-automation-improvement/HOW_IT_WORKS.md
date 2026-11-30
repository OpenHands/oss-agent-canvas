# From Signal findings to GitHub topics

```mermaid
flowchart LR
    signal["Persisted Laminar findings"] --> plan["OpenHands ranks mechanisms"]
    plan --> publish["Publish or reconcile GitHub work"]
    publish --> weekly["Weekly summary"]
    publish --> epic["Persistent epic"]
    plan --> evidence["Private evidence catalog"]
    evidence -.-> publish
```

Laminar supplies Flow-1 analysis and cluster hints. Discovery reads the stored
records with their coverage and attribution limits. A cluster can contain
several mechanisms, and a mechanism can span automations or clusters. The
agent can use scoped reads to check the original evidence.

The validated plan is persisted before the worker writes to GitHub. A stable
topic marker and recurrence receipts let it resume partial batches. GitHub
holds the issue body and maintainer-controlled priority. Private worker state
tracks observed Signal revisions, publication receipts, and immutable evidence.
The weekly summary links the published work and the epic lists currently open
issues. Repository visibility is checked before adding cross-repository links.
