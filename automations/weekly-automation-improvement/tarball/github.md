# GitHub publication

Use standard `gh` commands. File issues in `repository` and look for existing
issues and pull requests in `repositories`. Skim titles, states, and labels
first. Read full bodies and recent comments only for the closest candidates.
Before proposing a write, search the eligible repositories for the representative
finding IDs in issue bodies or comments. Verify exact matches in the issue or
thread. Treat a finding already marked on matching work as recorded. Exclude
report and index issues from topic matching. Ignore clearly marked QA or test
fixtures in normal runs. Before commenting, confirm the issue or pull request
is open and unlocked. Keep its existing body and labels intact. Follow
repository issue templates and contributor guidance.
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

## Report thread

On a publishing run, find the issue with `<!-- automation-improvement-epic: SCOPE -->`
in its body in `repository`. Reuse the existing index issue if it has this
marker. If there is no match and there is work worth reporting, create one
issue titled `Automation improvement report`. Use the same issue for future
weeks.

The issue description is the current view. Under **Latest weekly report**,
link to the newest weekly comment and summarize that week's coverage and any
important outcome or follow-up. When `maintain_epic` is enabled, include a
compact **Open work** list of verified open topics and issues or pull requests
that received evidence. Refresh earlier links to reflect their current status,
including on quiet weeks. Rewrite these sections in place and preserve
maintainers' notes and links to earlier standalone reports.

Post the weekly report as a comment on that issue. Use the `## WEEK` heading
and `<!-- automation-improvement-week: SCOPE/WEEK -->`. Look for that exact
marker in the thread first. If it exists, edit that comment to merge distinct
outcomes and analysis windows. Skip edits when the report and dashboard already
reflect the run. Preserve all other comments.

Record the UTC analysis windows and keep reviewed counts tied to each window.
Include material coverage gaps when relevant. On quiet weeks a single line can
explain that there was no new work. Use the subsections that apply.

- `### Filed` links to new issues and explains why they matter.
- `### Added evidence` links to comments and explains what they add.
- `### Follow-ups` describes topics worth revisiting and what evidence or action
  would move them forward.

Verify the weekly comment before linking to it in the issue description. Keep
recovered or dismissed findings in the run report. Use public-safe summaries
and include private repository links only in private reports.
