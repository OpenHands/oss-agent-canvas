import json
import os
from contextlib import contextmanager
from urllib.parse import quote

from common import register_secret
from sources import native_request


class AgentDeadline(BaseException):
    pass


@contextmanager
def ranking_environment():
    names = (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "LMNR_PROJECT_API_KEY",
        "LMNR_SPAN_CONTEXT",
        "OTEL_ENDPOINT",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OPENHANDS_OBSERVABILITY_PARENT_SPAN_CONTEXT",
    )
    previous = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(previous)


def model_for(config, credentials, settings):
    from openhands.sdk import LLM
    from pydantic import SecretStr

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
        usage = LLM.model_fields
        for field, value in (
            ("telemetry", {}),
            ("log_completions_to_file", False),
            ("log_completions", False),
        ):
            if field in usage:
                llm[field] = value
        return LLM.model_validate(llm)
    key = credentials.get("LITELLM_API_KEY") or credentials.get("LLM_API_KEY")
    if not key:
        raise ValueError("A ranking model credential is required")
    return LLM(
        model=config.get("triage_model", "openai/gpt-6-luna"),
        base_url=config["llm_base_url"],
        api_key=SecretStr(key),
        reasoning_effort=settings.get("effort", "low"),
        max_output_tokens=settings.get("max_output_tokens", 16384),
        api_mode=settings.get("api_mode", "responses"),
        num_retries=settings.get("num_retries", 1),
        timeout=settings.get("llm_timeout", 180),
    )
