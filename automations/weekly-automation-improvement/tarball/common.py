import datetime as dt
import hashlib
import json
import os
import re
import uuid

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


def redact(value, *, opaque=True):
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
            else redact(item, opaque=opaque)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, opaque=opaque) for item in value]
    if isinstance(value, str):
        for name, secret in os.environ.items():
            if re.search(r"KEY|TOKEN|SECRET|PASSWORD", name) and len(secret) >= 8:
                value = value.replace(secret, "[REDACTED]")
        value = (SECRET if opaque else EXPLICIT_SECRET).sub(
            lambda match: match[0]
            if match.lastgroup == "protocol_marker"
            or re.fullmatch(r"[a-f0-9]{64}", match[0])
            or match.lastgroup == "opaque"
            and re.fullmatch(r"test_[a-z0-9_]+", match[0])
            else "[REDACTED]",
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
