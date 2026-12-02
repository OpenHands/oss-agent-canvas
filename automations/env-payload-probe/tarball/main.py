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
    p = os.environ.get("AUTOMATION_EVENT_PAYLOAD", "")
    keys = sorted(os.environ.keys())
    ev_keys = [k for k in keys if "EVENT" in k.upper() or "PAYLOAD" in k.upper()]
    fire_callback("FAILED", f"EV_KEYS={ev_keys} PAYLOAD_HEAD={p[:600]!r}")
except Exception as e:
    fire_callback("FAILED", str(e))
