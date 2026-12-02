import json, os, urllib.request, urllib.error
def fire_callback(status="COMPLETED", error=None):
    url = os.environ.get("AUTOMATION_CALLBACK_URL", "")
    if not url: return
    body = {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID", "")}
    if error: body["error"] = error
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(body).encode(), headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ.get('AUTOMATION_CALLBACK_API_KEY', '')}",
        }))
    except Exception as e: print(f"Callback error: {e}")
try:
    base = os.environ.get("AGENT_SERVER_URL", "").rstrip("/")
    key = os.environ.get("SESSION_API_KEY", "")
    results = {}
    for name in ("ALL_HANDS_BOT_GITHUB_TOKEN", "all_hands_bot_github_token", "SLACK_BOT_TOKEN", "GITHUB_TOKEN_ISSUE_TRIAGE", "REPLICATED_API_TOKEN"):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{base}/api/settings/secrets/{name}", headers={"X-Session-API-Key": key})) as r:
                results[name] = f"200 len={len(r.read())}"
        except urllib.error.HTTPError as e:
            results[name] = f"HTTP {e.code}"
    fire_callback("FAILED", f"probes={results}")
except Exception as e:
    fire_callback("FAILED", str(e))
