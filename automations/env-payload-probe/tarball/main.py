import json, os, urllib.request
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
    with open("/tmp/probe/env_dump.json", "w") as f:
        json.dump({k: v for k, v in os.environ.items() if "EVENT" in k.upper() or "PAYLOAD" in k.upper() or k in ("AUTOMATION_RUN_ID","AGENT_SERVER_URL")}, f, indent=1)
    print("payload:", os.environ.get("AUTOMATION_EVENT_PAYLOAD", "<unset>")[:2000])
    fire_callback("COMPLETED")
except Exception as e:
    print(f"ERROR: {e}", file=sys.stderr)
    fire_callback("FAILED", str(e))
