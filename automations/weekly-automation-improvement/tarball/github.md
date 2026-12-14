# GitHub publication

Use standard `gh` commands. File issues in `repository` and look for existing
issues and pull requests in `repositories`. Skim titles, states, and labels
first. Read full bodies and recent comments only for the closest candidates.
Before proposing a write, search the eligible repositories for the representative
finding IDs in issue bodies or comments. Verify exact matches in the issue or
thread. Treat a finding already marked on matching work as recorded. Ignore
clearly marked QA or test fixtures in normal runs. Before commenting, confirm
the issue or pull request is open and unlocked. Keep its existing body and
labels intact. Follow repository issue templates and contributor guidance.
Before filing, check the destination's newest issues directly and reuse that
listing across topics. Use judgment when there is no template.

In preview mode, use the public GitHub REST API for public reads when no read
token is available. For private repositories, use the configured read-only
token. Include draft issues in `run_report`.

Add `<!-- automation-improvement-finding: FINDING_ID -->` on its own line for
each covered finding in a new issue or comment. These markers identify all
findings covered by a publication, including group members beyond the example
limit. Mark new issues with `<!-- automation-improvement-topic: SCOPE -->`.
Use the supplied scope and stable finding IDs to recognize work already posted.
When `isolated_validation` is true, only match issues or PRs with the topic
marker for this scope.

After posting, use the returned URL to confirm the result. If the result is
unclear, check the newest issues in the destination or the latest comments on
the target directly for the matching marker. If you still cannot tell whether
it posted, report it as uncertain and continue with other topics.

Update the weekly summary when there is verified work or a deferral worth
reporting. Search for `Automation improvement discovery: WEEK` and reuse the
issue with the exact marker `<!-- automation-improvement-triage: SCOPE/WEEK -->`
in its body. If none exists, create it. Use these Markdown sections as applicable:

- `## Filed` lists new issues and why they matter.
- `## Added evidence` links to comments and explains what they add.
- `## Deferred` lists topics worth revisiting and the evidence they still need.

Report recovered or dismissed findings in the run report. Merge summary
entries across runs and preserve maintainers' notes.

If `maintain_epic` is enabled and open work changed, update the index marked
`<!-- automation-improvement-epic: SCOPE -->` with open issues and the latest
summary. Keep private repository links out of public summaries and indexes.
