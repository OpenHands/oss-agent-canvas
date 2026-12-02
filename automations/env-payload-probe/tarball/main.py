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
    info = {k: os.environ.get(k) for k in ("AGENT_SERVER_URL", "AUTOMATION_MODEL", "LLM_MODEL", "LLM_BASE_URL") if os.environ.get(k)}
    from openhands.sdk.workspace.remote.base import RemoteWorkspace
    session_key = os.environ.get("OH_SESSION_API_KEYS_0") or os.environ.get("SESSION_API_KEY")
    ws = RemoteWorkspace(host=os.environ["AGENT_SERVER_URL"], api_key=session_key,
                         working_dir=os.path.expanduser(os.environ.get("WORKSPACE_BASE", "/workspace")))
    llm = ws.get_llm()
    key = getattr(llm, "api_key", None); key = (key.get_secret_value() if hasattr(key, "get_secret_value") else (key or ""))
    info["profile_model"] = getattr(llm, "model", None)
    info["profile_base_url"] = getattr(llm, "base_url", None)
    info["profile_api_key"] = f"len={len(key)} prefix={str(key)[:7]}..."
    try:
        from litellm import completion
        resp = completion(model=llm.model, api_key=key, base_url=llm.base_url,
                          messages=[{"role": "user", "content": "say ok"}], max_tokens=5)
        info["live_completion"] = str(resp.choices[0].message.content)[:40]
    except Exception as e:
        info["live_completion"] = f"{type(e).__name__}: {str(e)[:200]}"
    fire_callback("FAILED", f"probe={info}")
except Exception as e:
    fire_callback("FAILED", f"{type(e).__name__}: {str(e)[:250]}")
