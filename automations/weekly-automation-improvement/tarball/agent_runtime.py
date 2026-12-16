import json
import math
import os
import re
import signal
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import quote, urlparse
from urllib.request import Request, build_opener

from common import NoRedirect, encode, read_json, register_secret

ROOT = Path(__file__).parent

LINK_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"url": {"type": "string"}, "summary": {"type": "string"}},
        "required": ["url", "summary"],
        "additionalProperties": False,
    },
}
FINISH_SCHEMA = {
    "type": "object",
    "required": ["status", "filed", "evidence"],
    "additionalProperties": False,
    "properties": {
        "status": {"enum": ["completed", "partial", "blocked"]},
        "filed": LINK_SCHEMA,
        "evidence": LINK_SCHEMA,
        "follow_ups": {"type": "array", "items": {"type": "string"}},
    },
}


class AgentDeadline(BaseException):
    pass


def load_credentials(config):
    names = ("LMNR_PROJECT_API_KEY", "LITELLM_API_KEY", "LLM_API_KEY")
    credentials = {name: os.environ[name] for name in names if name in os.environ}
    if config.get("credentials_file"):
        path = Path(config["credentials_file"]).expanduser()
        if path.stat().st_mode & 0o077:
            raise ValueError("Credentials file must be owner-only")
        values = read_json(path)
        credentials.update({name: values[name] for name in names if name in values})
    if any(not isinstance(value, str) for value in credentials.values()):
        raise ValueError("Credential values must be strings")
    for value in credentials.values():
        register_secret(value)
    return credentials


def native_request(path, *, expose_secrets=False):
    base = os.environ.get("AGENT_SERVER_URL", "")
    parsed = urlparse(base)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Native service requires HTTPS or a loopback URL")
    key = os.environ.get("OH_SESSION_API_KEYS_0") or os.environ.get("SESSION_API_KEY")
    if not key:
        raise ValueError("Native service session credential is unavailable")
    headers = {"X-Session-API-Key": key}
    if expose_secrets:
        headers["X-Expose-Secrets"] = "plaintext"
    with build_opener(NoRedirect()).open(
        Request(base.rstrip("/") + path, headers=headers), timeout=30
    ) as response:
        raw = response.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ValueError("Native response exceeds its byte budget")
    return raw


def github_token(config):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        name = config.get("github_token_secret", "GITHUB_TOKEN")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ValueError("Invalid native secret name")
        token = native_request("/api/settings/secrets/" + name).decode().strip()
    if not token.startswith("ghs_"):
        raise ValueError(
            "Supply a GitHub App installation token scoped to publication repositories"
        )
    register_secret(token)
    return token


def model_config(config, credentials, settings):
    name = config.get("triage_agent_profile")
    if name:
        profile = json.loads(
            native_request("/api/agent-profiles/" + quote(name, safe=""))
        )["profile"]
        if profile["agent_kind"] != "openhands":
            raise ValueError("The agent profile must use an OpenHands agent")
        reference = quote(profile["llm_profile_ref"], safe="")
        llm = json.loads(
            native_request("/api/profiles/" + reference, expose_secrets=True)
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


@contextmanager
def terminal_environment(workspace, token, read_token=None):
    original = dict(os.environ)
    previous_tempdir = tempfile.tempdir
    keep = (
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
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
    if read_token:
        os.environ["GH_READ_TOKEN"] = read_token
    try:
        yield
    finally:
        tempfile.tempdir = previous_tempdir
        os.environ.clear()
        os.environ.update(original)


def run_agent(
    config, credentials, source, settings, snapshot, token, read_token, timeout, budget
):
    from openhands.sdk import LLM, Conversation
    from openhands.sdk.event import ActionEvent, MessageEvent
    from openhands.sdk.llm import TextContent
    from openhands.sdk.tool import Tool
    from openhands.sdk.tool.builtins.finish import FinishAction
    from openhands.tools.preset.default import get_default_agent
    from openhands.tools.terminal import TerminalTool
    from freshness import readers

    agent_settings = config.get("triage_agent", {})
    preset = get_default_agent(
        llm=LLM.model_validate(model_config(config, credentials, agent_settings)),
        cli_mode=True,
        finish_tool_response_schema=FINISH_SCHEMA,
    )
    tools = [
        Tool(
            name=tool.name,
            params={"terminal_type": "subprocess", "max_observation_wait_seconds": 20},
        )
        if tool.name == TerminalTool.name
        else tool
        for tool in preset.tools
        if tool.name not in ("task", "task_tracker")
    ]
    reader_id = uuid.uuid4().hex
    if not settings["preview"]:
        tools.append(
            Tool(name="check_current_findings", params={"reader_id": reader_id})
        )
        readers[reader_id] = source.current
    agent = preset.model_copy(update={"tools": tools})
    prompt = "\n\n".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in ("discovery.md", "github.md")
    )
    prompt += "\n\nRun settings\n" + encode(settings)
    finish = None
    last_message = ""

    def capture_report(event):
        nonlocal finish, last_message
        if isinstance(event, ActionEvent) and isinstance(event.action, FinishAction):
            finish = event
        elif isinstance(event, MessageEvent) and event.source == "agent":
            last_message = "\n".join(
                part.text
                for part in event.llm_message.content
                if isinstance(part, TextContent)
            ).strip()

    def expired(signum, frame):
        raise AgentDeadline()

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(math.ceil(timeout))
    try:
        with tempfile.TemporaryDirectory(prefix="discovery-") as directory:
            workspace = Path(directory)
            (workspace / "findings.json").write_text(encode(snapshot), encoding="utf-8")
            with (
                terminal_environment(workspace, token, read_token),
                closing(
                    Conversation(
                        agent=agent,
                        workspace=directory,
                        visualizer=None,
                        max_iteration_per_run=agent_settings.get("max_iterations", 40),
                        secrets={
                            k: v
                            for k, v in {
                                "GH_TOKEN": token,
                                "GH_READ_TOKEN": read_token,
                            }.items()
                            if v
                        },
                        callbacks=[capture_report],
                    )
                ) as conversation,
            ):
                conversation.max_budget_per_run = budget
                conversation.send_message(prompt)
                conversation.run()
                if conversation.state.execution_status.value.upper() != "FINISHED":
                    raise ValueError("Discovery agent did not finish")
                if finish is not None:
                    result = agent.tools_map["finish"].parse_last_response([finish])
                    report = finish.action.message.strip()
                    if result is not None and report:
                        cost = conversation.conversation_stats.get_combined_metrics().accumulated_cost
                        return result | {
                            "run_report": report[:12000],
                            "reported_inference_cost_usd": cost,
                        }
                if last_message:
                    return {"status": "partial", "run_report": last_message[:12000]}
                raise ValueError("Discovery agent did not report a run outcome")
    except AgentDeadline:
        return {"status": "partial", "run_report": "Discovery exceeded its run budget."}
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        readers.pop(reader_id, None)
