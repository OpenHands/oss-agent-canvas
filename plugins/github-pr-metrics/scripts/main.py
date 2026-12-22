"""Read GitHub PRs and write facts and snapshots to the factory outcome stream."""

import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

GITHUB = "https://api.github.com"
LOOKBACK = timedelta(days=30)
OVERLAP = timedelta(hours=2)
# At most four merge facts per PR. With five repos, 200 PRs leave room for
# snapshots under the service's 1,000 outcome rows per run.
MERGES_PER_REPO = 40
MAX_QUEUE_ROWS = 20
RESOLVER_MARKER = "<!-- openhands-factory-issue-resolver -->"

OPEN_PRS_QUERY = """
query($owner: String!, $name: String!, $bot: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 15, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url createdAt isDraft headRefOid reviewDecision mergeStateStatus
        reviewRequests(first: 100) { nodes { requestedReviewer { ... on User { login } ... on Bot { login } } } }
        reviews(last: 1, author: $bot, states: [APPROVED, CHANGES_REQUESTED, COMMENTED]) {
          nodes { commit { oid } state body }
        }
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
      }
    }
  }
}
"""


def utc(value):
    return datetime.fromisoformat(value)


def http(url, *, method="GET", body=None, headers=None):
    request = Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})},
        method=method,
    )
    with urlopen(request, timeout=15) as response:
        return response.read(), response.headers


def api(url, token, *, method="GET", body=None):
    data, _ = http(
        url, method=method, body=body, headers={"Authorization": f"Bearer {token}"}
    )
    return json.loads(data) if data else None


def get_secret(name):
    if value := os.environ.get(name):
        return value
    session = os.environ.get("SESSION_API_KEY") or os.environ.get(
        "OH_SESSION_API_KEYS_0", ""
    )
    base = os.environ.get("AGENT_SERVER_URL", "").rstrip("/")
    if base:
        url = f"{base}/api/settings/secrets/{quote(name, safe='')}"
    else:
        base = os.environ["OPENHANDS_CLOUD_API_URL"].rstrip("/")
        url = f"{base}/api/v1/sandboxes/{os.environ['SANDBOX_ID']}/settings/secrets/{quote(name, safe='')}"
    data, _ = http(url, headers={"X-Session-API-Key": session})
    if not data.strip():
        raise RuntimeError(f"Missing GitHub read credential: {name}")
    return data.decode().strip()


class GitHub:
    def __init__(self, token):
        self.token = token

    def pages(self, path, **params):
        url = f"{GITHUB}{path}?{urlencode({'per_page': 100, **params})}"
        while url:
            data, headers = http(
                url,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            yield from json.loads(data)
            next_link = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link", ""))
            url = next_link[1] if next_link else None
            if url and (urlsplit(url).scheme, urlsplit(url).netloc) != (
                "https",
                "api.github.com",
            ):
                raise RuntimeError("Unexpected GitHub pagination origin")

    def merged(self, repo, since, now):
        for pr in self.pages(
            f"/repos/{repo}/pulls", state="closed", sort="updated", direction="desc"
        ):
            if utc(pr["updated_at"]) < since:
                break
            if pr.get("merged_at") and now - LOOKBACK <= utc(pr["merged_at"]) < now:
                yield pr

    def timeline(self, repo, number):
        return self.pages(f"/repos/{repo}/issues/{number}/timeline")

    def open_prs(self, repo, bot):
        owner, name = repo.split("/")
        variables = {"owner": owner, "name": name, "bot": bot, "after": None}
        while True:
            for attempt in range(3):
                try:
                    result = api(
                        f"{GITHUB}/graphql",
                        self.token,
                        method="POST",
                        body={"query": OPEN_PRS_QUERY, "variables": variables},
                    )
                    break
                except HTTPError as error:
                    if error.code not in {502, 503, 504} or attempt == 2:
                        raise
                    error.close()
                    time.sleep(2**attempt)
            if result.get("errors") or not (result.get("data") or {}).get("repository"):
                raise RuntimeError(f"GitHub could not read the review queue for {repo}")
            page = result["data"]["repository"]["pullRequests"]
            yield from page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                return
            variables["after"] = page["pageInfo"]["endCursor"]


class Factory:
    def __init__(self):
        self.kv_url = os.environ["AUTOMATION_API_URL"].rstrip("/") + "/v1/kv"
        self.kv_token = os.environ["AUTOMATION_KV_TOKEN"]
        self.outcome_url = os.environ["AUTOMATION_OUTCOME_URL"]
        self.outcome_token = os.environ["AUTOMATION_OUTCOME_TOKEN"]

    def load(self, key):
        try:
            stored = api(f"{self.kv_url}/{key}?meta=true", self.kv_token)
            return stored["value"], f"if_version={stored['version']}"
        except HTTPError as error:
            if error.code != 404:
                raise
            return {}, "nx=true"

    def save(self, key, state, condition):
        api(f"{self.kv_url}/{key}?{condition}", self.kv_token, method="PUT", body=state)

    def publish(self, values, **metadata):
        typed = [
            {
                "key": key,
                "type": "json" if isinstance(value, dict) else "number",
                "value": value,
            }
            for key, value in values.items()
        ]
        api(
            self.outcome_url,
            self.outcome_token,
            method="POST",
            body={"values": typed, **metadata},
        )


def is_changes_requested(state, body):
    return state.upper() == "CHANGES_REQUESTED" or (body or "").rstrip().endswith(
        "🔄 CHANGES REQUESTED"
    )


def review_metrics(timeline, bot, merged_at):
    """Measure the first outstanding request fulfilled, not a withdrawn request."""
    history = []
    for event in timeline:
        kind = event.get("event")
        if (
            kind == "reviewed"
            and (event.get("user") or {}).get("login", "").lower() == bot
        ):
            if event.get("state", "").upper() == "PENDING" or not event.get(
                "submitted_at"
            ):
                continue
            history.append((utc(event["submitted_at"]), event))
        elif (
            kind in {"review_requested", "review_request_removed"}
            and (event.get("requested_reviewer") or {}).get("login", "").lower() == bot
        ):
            history.append((utc(event["created_at"]), event))
    covered, reworked = False, False
    requested_at = latency = None
    changes_head = None
    for when, event in sorted(history, key=lambda item: item[0]):
        if when > merged_at:
            break
        kind = event["event"]
        if kind == "review_requested":
            requested_at = when
        elif kind == "review_request_removed":
            requested_at = None
        else:
            covered = True
            if requested_at is not None and latency is None:
                latency = int((when - requested_at).total_seconds())
            requested_at = None
            head = event.get("commit_id")
            if head and changes_head and head != changes_head:
                reworked = True
            if head and is_changes_requested(event["state"], event.get("body")):
                changes_head = head
    return covered, latency, reworked


def is_resolver_pr(pr, repo, resolver):
    head = pr.get("head") or {}
    return (
        (pr.get("user") or {}).get("login", "").lower() == resolver
        and ((head.get("repo") or {}).get("full_name") or "").lower() == repo.lower()
        and RESOLVER_MARKER in (pr.get("body") or "").splitlines()
    )


def collect_merges(github, factory, repo, bot, resolver, now):
    key = f"merge-cursor:{repo.lower().replace('/', ':')}"
    saved, condition = factory.load(key)
    cutoff = now - LOOKBACK
    records = {
        key: value
        for key, value in saved.get("records", {}).items()
        if value[0] >= cutoff.timestamp()
    }
    cursor = utc(saved["through"]) if saved.get("through") else cutoff
    candidates = {
        str(pr["id"]): pr
        for pr in github.merged(repo, max(cutoff, cursor - OVERLAP), now)
        if str(pr["id"]) not in records
    }
    ordered = sorted(
        candidates.items(), key=lambda item: (item[1]["merged_at"], item[0])
    )
    for pr_id, pr in ordered[:MERGES_PER_REPO]:
        merged_at = utc(pr["merged_at"])
        covered, latency, reworked = review_metrics(
            github.timeline(repo, pr["number"]), bot, merged_at
        )
        facts = {"prs_merged": 1, "merged_pr_bot_review_pct": 100 * int(covered)}
        if covered:
            facts["bot_review_rework_pct"] = 100 * int(reworked)
        if is_resolver_pr(pr, repo, resolver):
            facts["resolver_prs_merged"] = 1
        factory.publish(
            facts,
            effective_at=pr["merged_at"],
            dedupe_key=f"github-pr:{pr_id}",
            dimensions={"repository": repo},
        )
        records[pr_id] = [
            int(merged_at.timestamp()),
            int((merged_at - utc(pr["created_at"])).total_seconds()),
            latency,
            covered,
        ]
    caught_up = len(ordered) <= MERGES_PER_REPO
    # Leave the cursor behind a partial batch. Previously written PR IDs are
    # skipped next time, and outcome deduplication covers a crash before save.
    factory.save(
        key,
        {"through": (now if caught_up else cursor).isoformat(), "records": records},
        condition,
    )
    print(
        f"{repo}: recorded {min(len(ordered), MERGES_PER_REPO)} merges; backlog {max(0, len(ordered) - MERGES_PER_REPO)}"
    )
    return caught_up, list(records.values())


def delivery_summary(records, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    last_week = (midnight - timedelta(days=7)).timestamp()
    previous_week = (midnight - timedelta(days=14)).timestamp()
    merges = sum(last_week <= record[0] < midnight.timestamp() for record in records)
    prior = sum(previous_week <= record[0] < last_week for record in records)
    rows = [
        [
            "Merged PRs/day (7 complete UTC days)",
            round(merges / 7, 2),
            merges,
            round(prior / 7, 2),
        ]
    ]
    for name, values in (
        ("Median PR open → merge (hours, 30d)", [record[1] for record in records]),
        (
            "Median bot request → review (hours, 30d)",
            [record[2] for record in records if record[2] is not None],
        ),
    ):
        rows.append(
            [
                name,
                round(median(values) / 3600, 2) if values else None,
                len(values),
                None,
            ]
        )
    covered = sum(record[3] for record in records)
    coverage = round(100 * covered / len(records), 1) if records else None
    rows.append(
        [
            "Bot review coverage (30d)",
            {
                "v": coverage,
                "f": f"{coverage}% ({covered}/{len(records)})"
                if coverage is not None
                else "—",
            },
            len(records),
            None,
        ]
    )
    return {"rows": rows}


def queue_status(pr, bot):
    requests = (pr.get("reviewRequests") or {}).get("nodes", [])
    requested = any(
        (item.get("requestedReviewer") or {}).get("login", "").lower() == bot
        for item in requests
    )
    if pr["isDraft"] and not requested:
        return None
    if requested:
        return "Awaiting bot review"
    commit = pr["commits"]["nodes"][-1]["commit"] if pr["commits"]["nodes"] else {}
    ci = (commit.get("statusCheckRollup") or {}).get("state")
    if ci in {"EXPECTED", "PENDING", "ERROR", "FAILURE"}:
        return "CI pending or failing"
    reviews = pr["reviews"]["nodes"]
    latest = reviews[-1] if reviews else {}
    if pr["reviewDecision"] == "CHANGES_REQUESTED":
        return "Needs author changes"
    if (latest.get("commit") or {}).get("oid") != pr["headRefOid"]:
        return "Awaiting bot review"
    if is_changes_requested(latest["state"], latest.get("body")):
        return "Needs author changes"
    if (
        pr["mergeStateStatus"] in {"CLEAN", "HAS_HOOKS"}
        and pr["reviewDecision"] == "APPROVED"
    ):
        return "Ready to merge"
    return "Awaiting maintainer"


def review_queue(github, repos, bot, now):
    entries = []
    for repo in repos:
        for pr in github.open_prs(repo, bot):
            if state := queue_status(pr, bot):
                opened = utc(pr["createdAt"])
                age = max(0, int((now - opened).total_seconds() // 3600))
                days, hours = divmod(age, 24)
                entries.append(
                    (
                        opened,
                        repo,
                        pr["number"],
                        [
                            repo,
                            {"v": f"#{pr['number']} {pr['title']}", "href": pr["url"]},
                            state,
                            {
                                "v": pr["createdAt"],
                                "f": f"{days}d {hours}h" if days else f"{hours}h",
                            },
                        ],
                    )
                )
    entries.sort(key=lambda item: item[:3])
    return {
        "rows": [entry[3] for entry in entries[:MAX_QUEUE_ROWS]],
        "total_rows": len(entries),
    }


def collect(github, factory, repos, bot, resolver, now):
    records = []
    caught_up = True
    failures = []
    for repo in repos:
        try:
            complete, recent = collect_merges(github, factory, repo, bot, resolver, now)
            records.extend(recent)
            caught_up = caught_up and complete
        except (OSError, ValueError, RuntimeError) as error:
            failures.append(f"{repo}: {type(error).__name__}: {error}")
    if caught_up and not failures:
        factory.publish(
            {"pr_delivery_summary": delivery_summary(records, now)},
            effective_at=now.isoformat(),
        )
    try:
        factory.publish(
            {"pr_review_queue": review_queue(github, repos, bot, now)},
            effective_at=now.isoformat(),
        )
    except (OSError, ValueError, RuntimeError) as error:
        failures.append(f"review queue: {type(error).__name__}: {error}")
    if failures:
        raise RuntimeError("; ".join(failures))


def callback(status, error=None):
    if url := os.environ.get("AUTOMATION_CALLBACK_URL"):
        body = {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID", "")}
        if error:
            body["error"] = str(error)[:1000]
        api(
            url,
            os.environ.get("AUTOMATION_CALLBACK_API_KEY", ""),
            method="POST",
            body=body,
        )


def main():
    config = json.loads(Path(os.environ["AUTOMATION_CONFIG_PATH"]).read_text())
    collect(
        GitHub(get_secret(config["github_token_secret"])),
        Factory(),
        config["repos"],
        config["review_bot"].lower(),
        config["resolver_author"].lower(),
        datetime.now(UTC),
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        callback("FAILED", error)
        raise
    else:
        callback("COMPLETED")
