"""Reconcile authenticated worker activations against live Agent Server status."""

import json
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

STATE_KEY = "active-conversations-v1"
OVERLAP = timedelta(minutes=2)
START_GRACE = timedelta(minutes=2)
HEARTBEAT = timedelta(minutes=10)
LEASE = timedelta(minutes=5)
PAGE_SIZE = 100
MAX_ROWS = 20
REPO_PATTERN = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")
WORKERS = {
    "github-pr-reviewer": "Scheduled PR reviewer",
    "github-pr-reviewer-events": "Requested PR reviewer",
    "issue-triage": "Issue triage",
    "github-issue-resolver": "Issue resolver",
    "friday-issue-closure-review": "Friday closure review",
    "high-priority-issue-notification": "Priority notification",
}


def utc(value):
    return datetime.fromisoformat(value).astimezone(UTC)


def request(url, headers, *, method="GET", body=None):
    req = Request(
        url,
        headers={"Content-Type": "application/json", **headers},
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
    )
    with urlopen(req, timeout=15) as response:
        data = response.read()
        return json.loads(data) if data else None


class Collector:
    def __init__(self, env):
        self.automation_url = env["AUTOMATION_API_URL"].rstrip("/")
        self.agent_url = env["AGENT_SERVER_URL"].rstrip("/")
        self.automation_id = str(UUID(env["AUTOMATION_ID"]))
        self.run_id = str(UUID(env["AUTOMATION_RUN_ID"]))
        self.read_headers = {"X-Session-API-Key": env["AUTOMATION_CALLBACK_API_KEY"]}
        self.agent_headers = {"X-Session-API-Key": env["SESSION_API_KEY"]}
        self.kv_headers = {"Authorization": f"Bearer {env['AUTOMATION_KV_TOKEN']}"}
        self.outcome_headers = {
            "Authorization": f"Bearer {env['AUTOMATION_OUTCOME_TOKEN']}"
        }
        self.outcome_url = env["AUTOMATION_OUTCOME_URL"]

    def load(self):
        try:
            result = request(
                f"{self.automation_url}/v1/kv/{STATE_KEY}?meta=true", self.kv_headers
            )
        except HTTPError as exc:
            if exc.code != 404:
                raise
            return {}, "nx=true"
        return result["value"], f"if_version={result['version']}"

    def save(self, state, condition):
        request(
            f"{self.automation_url}/v1/kv/{STATE_KEY}?{condition}",
            self.kv_headers,
            method="PUT",
            body=state,
        )

    def activations(self, since, until):
        automation = request(
            f"{self.automation_url}/v1/{self.automation_id}", self.read_headers
        )
        factory_id = UUID(automation["factory_id"])
        offset = 0
        while True:
            query = urlencode(
                {
                    "key": "conversation_activated",
                    "source": "agent",
                    "since": since.isoformat(),
                    "until": until.isoformat(),
                    "limit": PAGE_SIZE,
                    "offset": offset,
                }
            )
            result = request(
                f"{self.automation_url}/v1/factories/{factory_id}/outcomes/values?{query}",
                self.read_headers,
            )
            batch = result["values"]
            yield from batch
            offset += len(batch)
            if not batch or offset >= result["total"]:
                return

    def statuses(self, ids):
        statuses = {}
        for start in range(0, len(ids), 50):
            batch = ids[start : start + 50]
            query = urlencode({"ids": batch}, doseq=True)
            conversations = request(
                f"{self.agent_url}/api/conversations?{query}", self.agent_headers
            )
            if len(conversations) != len(batch):
                raise RuntimeError("Incomplete Agent Server status response")
            for expected, conv in zip(batch, conversations, strict=True):
                if conv is not None and str(UUID(conv["id"])) != expected:
                    raise RuntimeError(
                        "Agent Server returned an unexpected conversation ID"
                    )
                statuses[expected] = (
                    conv["execution_status"] if conv is not None else None
                )
        return statuses

    def publish(self, snapshot, now):
        request(
            self.outcome_url,
            self.outcome_headers,
            method="POST",
            body={
                "values": [
                    {"key": "active_conversations", "type": "json", "value": snapshot},
                    {
                        "key": "active_conversation_count",
                        "type": "number",
                        "value": snapshot["total_rows"],
                    },
                ],
                "effective_at": now.isoformat(),
                "dedupe_key": f"active-conversations:{self.run_id}",
            },
        )


def add_activations(watched, outcomes):
    for outcome in outcomes:
        worker = WORKERS.get(outcome.get("stream_name"))
        value = outcome.get("value")
        if not worker or not isinstance(value, dict):
            continue
        try:
            cid = str(UUID(value["conversation_id"]))
            stamp = utc(outcome["effective_at"]).isoformat()
        except (KeyError, ValueError, AttributeError, TypeError):
            continue
        if cid in watched and watched[cid]["activated_at"] >= stamp:
            continue
        repository = value.get("repository")
        title = value.get("title")
        pr = value.get("pr_number")
        issue = value.get("issue_number")
        watched[cid] = {
            "worker": worker,
            "activated_at": stamp,
            "repository": repository
            if isinstance(repository, str) and REPO_PATTERN.fullmatch(repository)
            else None,
            "title": title[:160] if isinstance(title, str) and title else worker,
            "pr_number": pr if type(pr) is int and pr > 0 else None,
            "issue_number": issue if type(issue) is int and issue > 0 else None,
            "observed_running": False,
        }


def row(cid, activation):
    repository = activation["repository"]

    def link(number, path):
        if number is None:
            return None
        result = {"v": f"#{number}"}
        if repository:
            result["href"] = f"https://github.com/{repository}/{path}/{number}"
        return result

    return [
        repository,
        link(activation["issue_number"], "issues"),
        link(activation["pr_number"], "pull"),
        activation["title"],
        {"v": cid[:8], "href": f"/conversations/{cid}"},
        activation["worker"],
        activation["activated_at"],
    ]


def refresh(collector, state, now):
    checkpoint = utc(state["checkpoint"]) if state.get("checkpoint") else now - OVERLAP
    watched = {cid: entry.copy() for cid, entry in state.get("watched", {}).items()}
    # Replay recent facts to cover clock skew. After pruning a conversation,
    # previously consumed activations within the overlap cannot add it back.
    seen = {
        oid: stamp
        for oid, stamp in state.get("seen", {}).items()
        if utc(stamp) >= checkpoint - OVERLAP
    }
    for outcome in collector.activations(checkpoint - OVERLAP, now):
        oid = outcome["id"]
        if oid not in seen:
            add_activations(watched, [outcome])
            seen[oid] = outcome["effective_at"]

    statuses = collector.statuses(list(watched))
    running = []
    for cid, status in statuses.items():
        activation = watched[cid]
        if status == "running":
            activation["observed_running"] = True
            running.append((activation["activated_at"], cid, activation))
        elif (
            activation["observed_running"]
            or status not in {"idle", None}
            or now - utc(activation["activated_at"]) >= START_GRACE
        ):
            del watched[cid]
    running.sort(reverse=True)
    snapshot = {
        "rows": [row(cid, item) for _, cid, item in running[:MAX_ROWS]],
        "total_rows": len(running),
    }
    return {
        **state,
        "checkpoint": now.isoformat(),
        "watched": watched,
        "seen": seen,
    }, snapshot


def collect(collector, now):
    original, condition = collector.load()
    if original.get("lease_until") and utc(original["lease_until"]) > now:
        return
    leased = {
        **original,
        "owner": collector.run_id,
        "lease_until": (now + LEASE).isoformat(),
    }
    try:
        collector.save(leased, condition)
    except HTTPError as exc:
        if exc.code == 409:
            return
        raise
    state = original
    try:
        updated, snapshot = refresh(collector, original, now)
        latest, _ = collector.load()
        if latest.get("owner") != collector.run_id or datetime.now(UTC) >= utc(
            leased["lease_until"]
        ):
            return
        last_write = original.get("published_at")
        if (
            not last_write
            or snapshot != original.get("snapshot")
            or now - utc(last_write) >= HEARTBEAT
        ):
            collector.publish(snapshot, now)
            updated.update(snapshot=snapshot, published_at=now.isoformat())
        state = updated
    finally:
        latest, condition = collector.load()
        if latest.get("owner") == collector.run_id:
            collector.save(
                {
                    key: value
                    for key, value in state.items()
                    if key not in {"lease_until", "owner"}
                },
                condition,
            )


def main():
    url = os.environ["AUTOMATION_CALLBACK_URL"]
    run_id = os.environ["AUTOMATION_RUN_ID"]
    headers = {"Authorization": f"Bearer {os.environ['AUTOMATION_CALLBACK_API_KEY']}"}
    try:
        collect(Collector(os.environ), datetime.now(UTC))
    except Exception as exc:
        request(
            url,
            headers,
            method="POST",
            body={"run_id": run_id, "status": "FAILED", "error": str(exc)[:500]},
        )
        raise
    else:
        request(
            url, headers, method="POST", body={"run_id": run_id, "status": "COMPLETED"}
        )


if __name__ == "__main__":
    main()
