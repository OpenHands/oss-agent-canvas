"""Best-effort Factory Outcome API client, vendored for isolated plugin runs."""

import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def report_count(key: str, count: int = 1, *, dedupe_key: str | None = None) -> None:
    url = os.environ.get("AUTOMATION_OUTCOME_URL")
    token = os.environ.get("AUTOMATION_OUTCOME_TOKEN")
    if not url or not token:
        return
    body = {"values": [{"key": key, "type": "number", "value": count}]}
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
            pass
    except HTTPError as exc:
        print(f"Factory outcome {key} rejected (HTTP {exc.code})")
    except (OSError, ValueError) as exc:
        print(f"Factory outcome {key} could not be sent ({type(exc).__name__})")
