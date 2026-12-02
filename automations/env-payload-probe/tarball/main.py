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
    base = os.environ.get("AGENT_SERVER_URL", "<unset>")
    key = os.environ.get("SESSION_API_KEY", "")
    tok_status = "<no base>"
    if base:
        req = urllib.request.Request(f"{base.rstrip('/')}/api/settings/secrets/github_token", headers={"X-Session-API-Key": key})
        try:
            with urllib.request.urlopen(req) as r:
                tok_status = f"200 len={len(r.read())}"
        except urllib.error.HTTPError as e:
            tok_status = f"HTTP {e.code}"
    fire_callback("FAILED", f"AGENT_SERVER_URL={base} SESSION_KEY_SET={bool(key)} github_token_fetch={tok_status}")
except Exception as e:
    fire_callback("FAILED", str(e))
