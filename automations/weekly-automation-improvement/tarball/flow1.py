import hashlib
import uuid

from common import encode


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
