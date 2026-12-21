# OpenHands OSS PR Review

GitHub reviewer requests trigger bot reviews. The hourly scan handles eligible PRs without an outstanding bot review request. Both reviewers cover `OpenHands`, `extensions`, `software-agent-sdk`, and `automation`.

Issue triage, stale nudges, and issue resolution cover those four repositories plus `enterprise`. Priority digests and Friday closure review cover OpenHands and the SDK. Friday review only recommends closure; the separate stale-issue automation can auto-close eligible SDK issues.

Cards show 30-day totals and daily trends. Dispatch cards count work handed to agents; **Bot reviews submitted** counts actual GitHub review events. Slack digests and Friday recommendations are agent-reported. Metrics do not backfill prior activity.

Before installing, set up the `github-events` webhook source, `factory-reviewer` and `factory-triage` profiles, and the GitHub and Slack secrets used by the member plugins. Installation activates seven new automations. Coordinate with the owners of existing instances to avoid duplicate activity.
