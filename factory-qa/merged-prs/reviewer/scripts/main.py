import json
import os
import sys
import urllib.request

OUTCOME_URL = os.environ.get(
    "AUTOMATION_OUTCOME_URL",
    "https://pr-3390.staging.all-hands.dev/api/automation/v1/outcomes",
)
VALUES = [
    {"key": "merged_prs", "type": "number", "value": 7},
    {"key": "reviewed_prs", "type": "number", "value": 12},
]


def fire_callback(status="COMPLETED", error=None):
    url = os.environ.get("AUTOMATION_CALLBACK_URL")
    if not url:
        return
    body = {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID", "")}
    if error:
        body["error"] = error
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": (
                f"Bearer {os.environ.get('AUTOMATION_CALLBACK_API_KEY', '')}"
            ),
        },
    )
    try:
        urllib.request.urlopen(request, timeout=30)
    except Exception as exc:
        print(f"Callback error: {exc}", file=sys.stderr)


def submit_outcomes():
    token = os.environ.get("AUTOMATION_OUTCOME_TOKEN") or os.environ.get(
        "AUTOMATION_KV_TOKEN"
    )
    if not token:
        raise RuntimeError("Missing AUTOMATION_OUTCOME_TOKEN or AUTOMATION_KV_TOKEN")
    request = urllib.request.Request(
        OUTCOME_URL,
        data=json.dumps({"values": VALUES}).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        print(response.status, response.read().decode())


try:
    submit_outcomes()
    fire_callback("COMPLETED")
except Exception as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    fire_callback("FAILED", str(exc))
    sys.exit(1)
