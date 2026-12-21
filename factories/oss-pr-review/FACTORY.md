# OpenHands OSS PR Review

GitHub reviewer requests trigger bot reviews. The hourly scan handles eligible PRs without an outstanding bot review request. Both reviewers cover `OpenHands`, `extensions`, `software-agent-sdk`, and `automation`.

Issue triage, stale nudges, and issue resolution cover those four repositories plus `enterprise`. Priority digests and Friday closure review cover OpenHands and the SDK. Friday review only recommends closure; the separate stale-issue automation can auto-close eligible SDK issues.

The hourly GitHub poller tracks merges, delivery and review times, bot coverage and rework, and the open review queue in the four reviewer repositories. It backfills the previous 30 days in batches. The delivery summary appears once the backfill catches up. The resolver merge count includes only PRs with the resolver marker and the configured author, not older unmarked PRs.

Dispatch cards count work handed to agents; **Bot reviews submitted** counts actual GitHub review events. Slack digests and Friday recommendations are agent-reported. Only the poller backfills historical activity.

Before installing, set up the `github-events` webhook source, `factory-reviewer` and `factory-triage` profiles, and the GitHub and Slack secrets used by the member plugins. The poller needs GitHub pull request and issue read access. Installation activates eight new automations. Coordinate with the owners of existing instances to avoid duplicate activity.
