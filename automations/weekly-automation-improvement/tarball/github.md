# GitHub destination and weekly ledger

Use standard gh commands for GitHub operations. Open new topics in repository.
Search and comment on existing issues or pull requests in repositories.
Discover candidates through search or listings with titles, URLs, labels and
current state, then fetch full bodies on demand. No GitHub writes in preview
mode. When isolated_validation is true, use existing work only if it belongs
to this ledger scope.

Read recent weekly summaries in the destination and reuse the exact summary
for this scope and week. Search recent ledgers by a distinctive title and
verify the exact marker in the body. Bound the lookback by ledger_history_days.
Create the current summary when there is work to record. A failed or uncertain
summary create must be reconciled by its exact marker before trying another.
Use the title "Automation improvement discovery: WEEK" and first line
`<!-- automation-improvement-triage: SCOPE/WEEK -->`, substituting run settings.
Keep a readable summary of verified work and a single ledger block in its body:

<!-- discovery-ledger:v1:start -->
{"version":1,"operations":[],"dispositions":[]}
<!-- discovery-ledger:v1:end -->

The block contains JSON with these fields:

- operations entries have id, kind (topic or recurrence), finding_ids, target,
  status (planned, attempting, rejected, verified, or needs_attention),
  attempts, attempted_at, and receipt. For a recurrence, target is the canonical
  GitHub issue or PR URL resolved from GitHub, including repository and number.
  A topic starts with the destination repository as target. A receipt is the
  verified issue or comment URL. Keep a short public-safe note when useful.
- dispositions entries have finding_id, status (declined, deferred, ready, or
  superseded), reason, and reconsider when applicable. Revisit ready findings
  still eligible in the source snapshot. Keep the recent ledger history compact.

Write the planned operation to the ledger before creating a topic or comment.
Derive its ID once from the scope, decision kind, sorted founding finding IDs
and canonical destination, using SHA-256. Keep that ID stable during recovery.
Include `<!-- automation-improvement-operation: ID -->` in the issue body or
comment. For topics also add an invisible
`<!-- automation-improvement-topic: ID -->` marker and
`<!-- automation-improvement-finding: FINDING_ID -->` for each included finding.
On a recurrence keep the original issue body and labels intact. Record the
operation and its evidence IDs in the weekly ledger.

Before each attempt, record attempting, the time, and the attempt count.
Check live issue or PR identity, state, and lock status before commenting.
After a create or comment, read it back and verify the exact marker, identity,
and any labels expected by the destination. Record the verified URL in the
ledger. For missing labels on an existing issue, reconcile that issue
rather than creating another. Use destination labels only when applicable.

If a response is lost, check a known receipt URL first. Otherwise, search
for the exact marker using issues updated since the saved attempt time or
comments on the specific target since that time. Keep that search bounded
and include unlabeled results. An inconclusive read stays pending and must
never trigger a second create. Retry a confirmed rejection only if the
underlying problem is resolved and the evidence is still current. Move
exhausted or permanently blocked writes to needs_attention and continue
independent work. An explicitly requested retry_operation is a request to
reconcile that ledger entry. It does not authorize reproposing an uncertain
create. When recovering an older operation, update its original ledger and
confirm the update with a direct read.

Read back ledger writes before relying on them. Preserve maintainers' text
outside the ledger and your own managed summary sections. If maintain_epic
is enabled and the backlog changed, find or create the scope's index marked
`<!-- automation-improvement-epic: SCOPE -->`. Link verified open work and
the most recent summary, and reuse discovery reads. Include a cross-repository
link in a public summary or epic only if its repository is public. Refresh
recently written issues by direct read when listing results could lag.
