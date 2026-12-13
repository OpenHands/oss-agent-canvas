import datetime as dt
import hashlib
import json
import os
import re
import uuid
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


def topic_id(automation_id, key):
    if (
        not isinstance(key, str)
        or len(key) > 40
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key)
    ):
        raise ValueError("Topic keys must be short lowercase kebab-case identifiers")
    return hashlib.sha256(encode([automation_id, key]).encode()).hexdigest()[:20]


def replace_json(path, value, *, durable=False):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    try:
        write_json(temporary, value)
        if durable:
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
        os.replace(temporary, path)
        if durable:
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def read_json(path, limit=8_000_000):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Input file exceeds its byte limit")
    return json.loads(data)


def write_artifact(root, name, value):
    value = redact(value)
    data = json.dumps(value, ensure_ascii=False, indent=2).encode()
    if len(data) > 32_000_000:
        raise ValueError("Private evidence exceeds its byte budget")
    digest = hashlib.sha256(data).hexdigest()
    reference = digest + ".json"
    path = root / reference
    if path.is_symlink():
        raise ValueError("Private evidence must be a regular file")
    if not path.exists():
        write_json(path, value)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Private evidence was modified")
    return {"name": name, "reference": reference}


def read_artifact(root, reference):
    if not isinstance(reference, str) or not re.fullmatch(
        r"[a-f0-9]{64}\.json", reference
    ):
        raise ValueError("Invalid evidence reference")
    path = root / reference
    if path.is_symlink() or not path.is_file():
        raise ValueError("Evidence is missing from this directory")
    if path.stat().st_size > 32_000_000:
        raise ValueError("Evidence exceeds its byte budget")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != reference[:-5]:
        raise ValueError("Private evidence was modified")
    return data.decode()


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
