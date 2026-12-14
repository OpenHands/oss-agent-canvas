# Automation improvement discovery

```mermaid
flowchart TD
    Start["Schedule or on-demand run"] --> Source["Collect Laminar findings and source health"]
    Source -->|No eligible findings| Idle["Return source status"]
    Source --> Group["Group findings by mechanism"]
    Group --> Match["Match against GitHub issues and PRs"]
    Match --> Rank["Rank genuinely new topics"]
    Match --> Prepare["Record genuinely new evidence for existing work"]
    Rank --> Prepare
    Prepare --> Publish["Agent publishes and verifies with gh"]
    Publish --> Save["Update the weekly summary and optional epic"]
```

The Laminar adapter supplies a compact evidence snapshot, source health,
stable finding IDs, and a scoped read tool. The agent can inspect selected
evidence and ask Laminar whether a finding is still current. It reads
untrusted evidence and GitHub content as data.

The launcher starts the standard OpenHands CLI agent with the selected model
profile and run limits. The discovery prompt describes the decision process.
The GitHub playbook covers existing work, issue guidance, publication through
the standard terminal and `gh`, and the weekly summary. GitHub
enforces repository scope through the installation token.

The agent uses GitHub issues, PRs, and comments to recognize existing work.
Finding markers identify evidence it already posted. For an uncertain response,
the agent checks recent issues or comments for the marker before continuing.
Repository conventions determine issue formatting. The weekly summary uses
ordinary Markdown to report new issues, added evidence, and deferrals.

The local workspace is temporary. Each invocation returns a short structured
status and budget report.
