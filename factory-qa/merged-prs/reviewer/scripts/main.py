import json
import os
import urllib.request

values = [
    {"key": "merged_prs", "type": "number", "value": 7},
    {"key": "reviewed_prs", "type": "number", "value": 12},
]
OUTCOME_URL = "https://pr-3390.staging.all-hands.dev/api/automation/v1/outcomes"

request = urllib.request.Request(
    OUTCOME_URL,
    data=json.dumps({"values": values}).encode(),
    headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.environ['AUTOMATION_OUTCOME_TOKEN']}",
    },
)
with urllib.request.urlopen(request, timeout=30) as response:
    print(response.status, response.read().decode())
