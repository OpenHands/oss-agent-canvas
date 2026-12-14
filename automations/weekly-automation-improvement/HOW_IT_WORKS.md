# Automation improvement discovery

```mermaid
flowchart TD
    Start["Schedule or on-demand run"] --> Source["Collect Laminar findings and source health"]
    Source --> Ledger["Agent reads the GitHub ledger"]
    Ledger --> Group["Group unhandled findings by mechanism"]
    Group --> Match["Match against GitHub issues and PRs"]
    Match --> Rank["Rank genuinely new topics"]
    Match --> Prepare["Record genuinely new evidence for existing work"]
    Rank --> Prepare
    Prepare --> Publish["Agent publishes and verifies with gh"]
    Publish --> Save["Update the ledger and optional epic"]
    Ledger --> Recover["Reconcile uncertain writes from earlier runs"]
    Recover --> Save
```

The Laminar adapter supplies a compact evidence snapshot, source health,
stable finding IDs, and a scoped read tool. The agent can inspect selected
evidence and ask Laminar whether a finding is still current. It reads
untrusted evidence and GitHub content as data.

The launcher starts the standard OpenHands CLI agent with the selected model
profile and run limits. The discovery prompt describes the decision process.
The GitHub playbook describes catalog lookup, issue guidance, the weekly
ledger, and publication through the standard terminal and `gh`. GitHub
enforces repository scope through the installation token.

GitHub issues and comments give future runs their decisions and receipts. The
agent writes a planned operation to the ledger before publication, verifies
the result, and reconciles ambiguous responses by marker. An older unresolved
write can remain pending while fresh work moves forward. Repository conventions
determine issue formatting. Only the ledger has a fixed machine-readable
format.

The local workspace is temporary. Each invocation returns a short structured
status and budget report.
