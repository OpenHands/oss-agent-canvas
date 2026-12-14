import json
import os
import tempfile
from contextlib import contextmanager
from urllib.parse import quote

from common import register_secret
from sources import native_request


class AgentDeadline(BaseException):
    pass


@contextmanager
def terminal_environment(workspace, token):
    original = dict(os.environ)
    previous_tempdir = tempfile.tempdir
    keep = (
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "OPENHANDS_SUPPRESS_BANNER",
    )
    os.environ.clear()
    os.environ.update({name: original[name] for name in keep if name in original})
    os.environ.update(
        GH_CONFIG_DIR=str(workspace / "gh-config"),
        GH_HOST="github.com",
        GH_PROMPT_DISABLED="1",
        GH_NO_UPDATE_NOTIFIER="1",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        OTEL_SDK_DISABLED="true",
        TMPDIR=str(workspace),
    )
    tempfile.tempdir = str(workspace)
    if token:
        os.environ["GH_TOKEN"] = token
    try:
        yield
    finally:
        tempfile.tempdir = previous_tempdir
        os.environ.clear()
        os.environ.update(original)


def model_config(config, credentials, settings):
    name = config.get("triage_agent_profile")
    if name:
        host = os.environ.get("AGENT_SERVER_URL", "")
        profile = json.loads(
            native_request(host, "/api/agent-profiles/" + quote(name, safe=""))
        )["profile"]
        if profile["agent_kind"] != "openhands":
            raise ValueError("The agent profile must use an OpenHands agent")
        reference = profile["llm_profile_ref"]
        llm = json.loads(
            native_request(
                host, "/api/profiles/" + quote(reference, safe=""), expose_secrets=True
            )
        )["config"]
        for field in (
            "api_key",
            "aws_access_key_id",
            "aws_secret_access_key",
            "aws_session_token",
        ):
            register_secret(llm.get(field))
        for field in (
            "telemetry",
            "log_completions",
            "log_completions_to_file",
            "log_completions_folder",
        ):
            llm.pop(field, None)
        return llm
    key = credentials.get("LITELLM_API_KEY") or credentials.get("LLM_API_KEY")
    if not key:
        raise ValueError("A model credential is required")
    return {
        "model": config.get("triage_model", "openai/gpt-6-luna"),
        "base_url": config["llm_base_url"],
        "api_key": key,
        "reasoning_effort": settings.get("effort", "low"),
        "max_output_tokens": settings.get("max_output_tokens", 16384),
        "api_mode": settings.get("api_mode", "responses"),
        "num_retries": settings.get("num_retries", 1),
        "timeout": settings.get("llm_timeout", 180),
    }
