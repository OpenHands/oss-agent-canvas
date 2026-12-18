# GitHub publication

Use standard `gh` commands. File issues in `repository`, and add evidence in
`repositories`. Use `search_repositories` for additional read-only matching.
When `github_read_token_available` is true, use `GH_TOKEN="$GH_READ_TOKEN" gh ...`
for search-only repositories. Preview runs use read-only GitHub access or the
public REST API when no token is available.

Search the open and closed backlog for the specific failure or error in each
configured repository before declaring a topic new. Start with short queries
such as `gh search issues '"error text"' --repo OWNER/REPO --limit 10 --json title,url,state,repository`
and the equivalent `gh search prs` command. Both states are included by default.
Keep terminal batches small so each search result and error is visible. Read
the closest candidates in full and reuse those reads. Defer a write if
necessary matching is incomplete.
Exclude discovery reports, indexes, and unrelated QA fixtures. When
`isolated_validation` is true, consider only work with the topic marker for
this scope.

Before a write, check the matched issue or pull request body and comments for
the exact finding markers. A finding already recorded there needs no duplicate
issue or comment. Confirm a target is open and unlocked before adding evidence.
For a new issue, inspect the repository's guidance and issue templates and
follow its format.

Mark a new issue with `<!-- automation-improvement-topic: SCOPE -->`. Use one
`<!-- automation-improvement-finding: FINDING_ID -->` line for each newly
covered finding in an issue or comment, including group members beyond the
representative limit. Include any required AI attribution in the initial
draft. Save the complete Markdown body to a file and pass it to `gh`.

Send a create once and verify it by reading the returned URL. If its result is
uncertain, read the newest issues or the target's latest comments for the exact
marker. Include a verified URL in the finish result. If the read is inconclusive,
report partial and continue with other topics. The workflow manages the weekly
report separately.
