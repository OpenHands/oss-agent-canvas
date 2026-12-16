# GitHub publication

The workspace is an empty scratch directory. Use standard `gh` commands.
File issues in `repository` and look for existing issues and pull requests in
`repositories`. Skim titles, states, and labels first, then read the closest
candidates. Before declaring a topic new, search each configured repository's
open and closed work for the specific failure or error. If that search remains
inconclusive, defer the write.
Match mechanisms before searching exact finding IDs. For topics where you
intend to propose or make a write, check the exact IDs for at most
`max_representatives_per_topic` findings per mechanism. Use relevant issue
bodies and comments to verify exact matches and check other group members.
Treat marked evidence on matching work as recorded. Exclude report
and index issues from topic matching. Ignore clearly marked QA or test fixtures
in normal runs. Before commenting, confirm the issue or pull request is open
and unlocked. Keep its existing body and labels intact.
Before drafting or filing an issue, check the repository contents for its issue
templates and contributor guidance, including `.github/ISSUE_TEMPLATE` and
`CONTRIBUTING.md`. Use the repository's format when it provides one. Before
filing, check the destination's newest issues directly. Reuse verified reads
across topics, report lookup, and dashboard refresh.

In preview mode, `github_token_available` indicates whether to use `gh` with
the read-only token. Otherwise use the public GitHub REST API. Use `python3`
for Python scripts in the terminal. Skip report-thread lookup during previews.
Check existing work before proposing a draft. If a necessary topic
lookup fails, mark the draft as provisional and report partial. Include each
draft issue's title and visible body in the finish message, without publication
markers. Refer to supporting findings by their short references.

Add `<!-- automation-improvement-finding: FINDING_ID -->` on its own line for
each covered finding in a new issue or comment. These markers identify all
findings covered by a publication, including group members beyond the example
limit. Mark new issues with `<!-- automation-improvement-topic: SCOPE -->`.
Use the supplied scope and stable finding IDs to recognize work already posted.
When `isolated_validation` is true, only match issues or PRs with the topic
marker for this scope.

Send each issue or comment creation once per run. Use one creation per shell
command. Verify it by reading the returned URL. A 5xx response, timeout, or
lost output can follow a successful write. After one of these outcomes, read
the newest issues in the destination or the latest comments on the target
and look for the exact marker. Record the existing URL when confirmed. If the
read is inconclusive, stop work on that write and report partial. Continue
with other topics. A later run can reconsider it through normal matching.

Save every Markdown body to a file before creating or editing an issue or
comment. Use `--body-file` or pass a JSON request file with `gh api --input`.
Keep Markdown out of inline shell arguments. Interrupt a stalled shell command
and check the destination for any completed write.

## Report thread

On every publishing run, including an empty snapshot, look up the issue with
`<!-- automation-improvement-epic: SCOPE -->` in `repository`. Reuse an existing
index with this marker. If no report exists and there is work worth reporting,
create one issue titled `Automation improvement report`. Use the same issue
for future weeks.

The issue description is the current view. Under **Latest weekly report**,
link to the newest weekly comment and summarize that week's coverage and any
important outcome or follow-up. When `maintain_epic` is enabled, include a
compact **Open work** list of verified open topics and issues or pull requests
that received evidence. Refresh earlier links to reflect their current status,
including on quiet weeks. Rewrite these sections in place and preserve
maintainers' notes and links to earlier standalone reports.
On quiet weeks, use the existing report, current weekly comment, and open-work
links to check what changed.

Post the weekly report as a comment on that issue. Use the `## WEEK` heading
and `<!-- automation-improvement-week: SCOPE/WEEK -->`. Look for that exact
marker in the thread first. Also reuse a comment with the matching week heading
and an older scope-only marker when it identifies a single comment. Preserve
all other comments.

Under `### Coverage`, put the coverage table between these exact markers. Use
this layout for every week, including quiet weeks.

```markdown
<!-- automation-improvement-coverage:start -->

| Start (UTC) | End (UTC) | Eligible findings | Signal attempts |
| --- | --- | ---: | --- |
| 2026-01-05T00:00:00Z | 2026-01-12T00:00:00Z | 2 | 3 completed, 1 failed |

<!-- automation-improvement-coverage:end -->
```

Run `python3 weekly_coverage.py DRAFT.md RESULT.md` from the workspace before
posting or editing a weekly comment. The formatter uses the collected source
counts and the exact UTC start and end as the row key. It preserves earlier
coverage and converts legacy entries with exact timestamps into rows. Keep
coverage notes outside the marked table.

- `### Filed` links to new issues and explains why they matter. Keep one entry
  per URL.
- `### Added evidence` links to comments and explains what they add. Keep one
  entry per URL.
- `### Follow-ups` describes topics worth revisiting and what evidence or action
  would move them forward.

When updating an existing weekly comment:

1. Save its body with
   `gh api repos/OWNER/REPO/issues/comments/ID --jq .body > weekly-before.md`.
   Use the comment ID as the only numeric component of that endpoint.
   Use `python3 weekly_coverage.py weekly-before.md weekly-edit.md` to prepare
   the updated body. Run `cmp -s weekly-before.md weekly-edit.md` before
   drafting any prose. If the files match and this run published no new issue
   or evidence comment, skip the weekly edit and put this run's observations
   in the finish report. This rule also applies when replaying an older row.
   Otherwise add new links in **Filed** or **Added evidence** and preserve the
   formatter's coverage section, earlier links, and maintainer notes. If the
   formatter fails, report partial and preserve the saved comment.
2. Send `weekly-patch.json` with `gh api --method PATCH` and `--input`. Read
   the same comment by ID into `weekly-saved.json`. Compare the parsed `body`
   fields in these two JSON files after trimming trailing whitespace. On a
   timeout, send `C-c` with `is_input: true` before the read. On a 5xx or lost
   response, read the comment before retrying. If readback shows the complete
   merge, continue without another edit.
3. If a successful readback shows an incomplete merge, use the formatter on
   that latest saved body, keep the original history, and retry once on the
   same comment. Read it again to verify. If you cannot read the comment by ID
   or confirm that both the current update and its history are saved, report
   partial and stop updating the report for this run.

Update the issue description only after the weekly comment is verified. Skip
that edit too if the dashboard already reflects the run.

Keep recovered or dismissed findings in the run report. Use public-safe
summaries and include private repository links only in private reports.
