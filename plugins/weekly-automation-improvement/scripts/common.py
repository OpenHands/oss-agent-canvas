import datetime as dt
import json
import os
import re
from functools import lru_cache
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

SECRET = re.compile(
    r"(?P<protocol_marker><!-- triage-source:[a-f0-9]{64} -->)|"
    r"\bsk-[\w-]{8,}|gh[pousr]_[\w]{15,}|github_pat_[\w]{15,}|xox[baprs]-[\w-]+|Bearer\s+\S+"
    r"|(?P<opaque>(?<![\w/.-])[A-Za-z0-9_-]{48,}(?![\w/.-]))"
)

ASSIGNMENT = re.compile(
    r"(?i)((?:api[_-]?key|password|client_secret|[a-z_]*token)\s*[=:]\s*[\x22\x27]?)([^\s\x22\x27,;]{8,})"
)


_explicit_secrets = set()
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD")


def register_secret(value):
    if isinstance(value, str) and len(value) >= 8:
        _explicit_secrets.add(value)


@lru_cache(maxsize=1)
def _environment_secrets(environment):
    return {
        value
        for name, value in environment
        if _SECRET_NAME.search(name) and len(value) >= 8
    }


def redact(value):
    secrets = _environment_secrets(tuple(os.environ.items())) | _explicit_secrets
    return _redact(value, sorted(secrets, key=lambda value: (-len(value), value)))


def _redact(value, secrets):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if key.lower()
            in (
                "api_key",
                "apikey",
                "authorization",
                "secret_registry",
                "password",
                "credentials",
            )
            or key.lower().endswith(("_api_key", "_secret_key", "_secret", "_token"))
            else _redact(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        value = SECRET.sub(
            lambda match: (
                match[0]
                if match.lastgroup == "protocol_marker"
                or re.fullmatch(r"[a-f0-9]{64}", match[0])
                or match.lastgroup == "opaque"
                and re.fullmatch(r"test_[a-z0-9_]+", match[0])
                else "[REDACTED]"
            ),
            value,
        )
        value = ASSIGNMENT.sub(
            lambda match: (
                match.group(0)
                if re.fullmatch(
                    r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*",
                    match.group(2),
                )
                else match.group(1) + "[REDACTED]"
            ),
            value,
        )
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PublicationError(ValueError):
    pass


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


def native_secret(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("Invalid native secret name")
    value = native_request("/api/settings/secrets/" + name).decode().strip()
    register_secret(value)
    return value


def read_json(path, limit=8_000_000):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Input file exceeds its byte limit")
    return json.loads(data)


def timestamp(value):
    result = dt.datetime.fromisoformat(str(value))
    return (
        result.replace(tzinfo=dt.UTC)
        if result.tzinfo is None
        else result.astimezone(dt.UTC)
    )
