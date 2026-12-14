import datetime as dt
import json
import os
import re
from functools import lru_cache

EXPLICIT_SECRET = re.compile(
    r"\bsk-[\w-]{8,}|gh[pousr]_[\w]{15,}|github_pat_[\w]{15,}|xox[baprs]-[\w-]+|Bearer\s+\S+"
)
SECRET = re.compile(
    r"(?P<protocol_marker><!-- triage-source:[a-f0-9]{64} -->)|"
    + EXPLICIT_SECRET.pattern
    + r"|(?P<opaque>(?<![\w/.-])[A-Za-z0-9_-]{48,}(?![\w/.-]))"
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


def redact(value, *, opaque=True):
    secrets = _environment_secrets(tuple(os.environ.items())) | _explicit_secrets
    return _redact(
        value, opaque, sorted(secrets, key=lambda value: (-len(value), value))
    )


def _redact(value, opaque, secrets):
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
            else _redact(item, opaque, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, opaque, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        value = (SECRET if opaque else EXPLICIT_SECRET).sub(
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


def page(text, offset, size=6000):
    end = offset + size
    return {
        "content": text[offset:end],
        "next_offset": end if end < len(text) else None,
    }
