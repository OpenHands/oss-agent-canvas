import json
import math
import os
import signal
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import quote

from common import encode, native_request, native_secret, read_json, register_secret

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


def model_config(config, credentials, settings):
    name = config.get("triage_agent_profile")
    if profile_id := os.environ.get("AUTOMATION_AGENT_PROFILE_ID"):
        profiles = json.loads(native_request("/api/agent-profiles"))["profiles"]
        name = next(
            (profile["name"] for profile in profiles if profile["id"] == profile_id),
            None,
        )
        if not name:
            raise ValueError("The selected Canvas agent profile is unavailable")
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
    if not key and config.get("llm_key_secret"):
        key = native_secret(config["llm_key_secret"])
    if not key:
        raise ValueError("A model credential is required")
    if not config.get("llm_base_url"):
        raise ValueError("Set llm_base_url for direct model configuration")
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
def terminal_environment(workspace, environment, secrets):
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
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        OTEL_SDK_DISABLED="true",
        TMPDIR=str(workspace),
    )
    tempfile.tempdir = str(workspace)
    os.environ.update(environment)
    os.environ.update(secrets)
    try:
        yield
    finally:
        tempfile.tempdir = previous_tempdir
        os.environ.clear()
        os.environ.update(original)


def run_agent(
    config, credentials, source, destination, settings, snapshot, timeout, budget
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
    discovery = (ROOT / "discovery.md").read_text(encoding="utf-8")
    prompt = f"{discovery}\n\n{destination.instructions}\n\nRun settings\n"
    prompt += encode(settings | destination.settings)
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
                terminal_environment(
                    workspace, destination.environment(workspace), destination.secrets
                ),
                closing(
                    Conversation(
                        agent=agent,
                        workspace=directory,
                        visualizer=None,
                        max_iteration_per_run=agent_settings.get("max_iterations", 40),
                        secrets=destination.secrets,
                        callbacks=[capture_report],
                    )
                ) as conversation,
            ):
                conversation.max_budget_per_run = budget
                conversation.send_message(prompt)
                conversation.run()
                if (
                    finish is None
                    and last_message
                    and conversation.state.execution_status.value.upper() == "FINISHED"
                ):
                    conversation.send_message(
                        "Call finish now with the outcome you already established. "
                        "Use empty filed and evidence lists if nothing was published. "
                        "Make no further writes."
                    )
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
