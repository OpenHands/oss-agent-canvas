import hashlib
import uuid

from common import encode, timestamp


def signal_definition(value, project_id):
    if (
        value.get("projectId") != project_id
        or value.get("model") != "flow-1"
        or not value.get("llmProfileId")
        or not isinstance(value.get("version"), int)
        or value["version"] < 1
    ):
        raise ValueError("Require a versioned flow-1 Signal in the selected project")
    uuid.UUID(value["id"])
    uuid.UUID(value["llmProfileId"])
    return value


def estimated_cost(runs, pricing):
    if not pricing:
        return None
    latest = {
        run["run_id"]: run
        for run in sorted(runs, key=lambda run: timestamp(run["updated_at"]))
    }
    total = 0.0
    for run in latest.values():
        input_tokens = int(run.get("input_tokens", 0))
        cached_tokens = int(run.get("cache_read_tokens", 0))
        output_tokens = int(run.get("output_tokens", 0))
        if (
            min(input_tokens, cached_tokens, output_tokens) < 0
            or cached_tokens > input_tokens
            or input_tokens + output_tokens == 0
        ):
            return None
        total += (
            (input_tokens - cached_tokens) * pricing["input_usd_per_million"]
            + cached_tokens * pricing["cached_input_usd_per_million"]
            + output_tokens * pricing["output_usd_per_million"]
        ) / 1_000_000
    return total


def definition_key(definition):
    return hashlib.sha256(
        encode(
            {
                key: definition.get(key)
                for key in (
                    "id",
                    "projectId",
                    "prompt",
                    "structuredOutput",
                    "model",
                    "llmProfileId",
                )
            }
        ).encode()
    ).hexdigest()
