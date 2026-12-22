"""Best-effort Factory Outcome API client, vendored for isolated plugin runs."""

import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import httpx


def report_count(key: str, count: int = 1, *, dedupe_key: str | None = None) -> None:
    _report(key, "number", count, dedupe_key)


def report_activation(
    conversation_id, *, repository=None, issue_number=None, pr_number=None, title=None
) -> bool:
    run_id = os.environ.get("AUTOMATION_RUN_ID")
    if not run_id:
        return False
    value = {"conversation_id": str(conversation_id)}
    if repository:
        value["repository"] = repository
    if issue_number:
        value["issue_number"] = issue_number
    if pr_number:
        value["pr_number"] = pr_number
    if title:
        value["title"] = title[:160]
    return _report("conversation_activated", "json", value, f"{run_id}:{conversation_id}")


def _report(key, value_type, value, dedupe_key) -> bool:
    url = os.environ.get("AUTOMATION_OUTCOME_URL")
    token = os.environ.get("AUTOMATION_OUTCOME_TOKEN")
    if not url or not token:
        return False
    body = {"values": [{"key": key, "type": value_type, "value": value}]}
    if dedupe_key:
        body["dedupe_key"] = dedupe_key
    try:
        request = Request(
            url,
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5):
            return True
    except HTTPError as exc:
        print(f"Factory outcome {key} rejected (HTTP {exc.code})")
    except (OSError, ValueError) as exc:
        print(f"Factory outcome {key} could not be sent ({type(exc).__name__})")
    return False


_RESULT_PREFIX = "Factory outcome count:"


def add_count_instruction(prompt: str, what: str) -> str:
    if not (os.environ.get("AUTOMATION_OUTCOME_URL") and os.environ.get("AUTOMATION_OUTCOME_TOKEN")):
        return prompt
    return (
        f"{prompt.rstrip()}\n\nFor factory reporting, append a line to your final response "
        f"in the exact format `{_RESULT_PREFIX} N`, where N is the number of {what} "
        "in this run. Use 0 if none succeeded. Do not put this line in GitHub or Slack."
    )


def report_agent_count(client, conversation_id, key: str, *, maximum: int) -> None:
    if not (os.environ.get("AUTOMATION_OUTCOME_URL") and os.environ.get("AUTOMATION_OUTCOME_TOKEN")):
        return
    try:
        response = client.get(f"/api/conversations/{conversation_id}/agent_final_response")
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Factory outcome {key} could not read the final response ({type(exc).__name__})")
        return
    final = result.get("response") if isinstance(result, dict) else None
    if isinstance(final, str) and final.strip():
        line = final.strip().splitlines()[-1]
        match = re.fullmatch(rf"{_RESULT_PREFIX} ([0-9]{{1,6}})", line)
        if match and (count := int(match[1])) <= maximum:
            report_count(key, count, dedupe_key=str(conversation_id))
            return
    print(f"Factory outcome {key} missing a valid count in the final response")
