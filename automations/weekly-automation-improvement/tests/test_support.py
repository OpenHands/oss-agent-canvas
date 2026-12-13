import uuid
from types import SimpleNamespace


def arguments(tmp_path, **overrides):
    values = {
        "output": tmp_path,
        "project_id": str(uuid.UUID(int=1)),
        "app_url": "https://example.test",
        "since": "2026-10-10T00:00:00Z",
        "until": "2026-10-17T00:00:00Z",
        "population_limit": 100,
        "limit": 3,
        "max_response_bytes": 8000000,
        "model": "small",
    }
    return SimpleNamespace(**(values | overrides))


SIGNAL = str(uuid.UUID(int=10))


def frozen():
    project = str(uuid.UUID(int=1))
    profile = str(uuid.UUID(int=13))
    return {
        "schema_version": 1,
        "project_id": project,
        "app_url": "https://example.test",
        "analysis_backend": "flow1",
        "selection": {},
        "flow1_signal": {
            "id": SIGNAL,
            "projectId": project,
            "model": "flow-1",
            "llmProfileId": profile,
            "version": 1,
        },
        "flow1_profile": {
            "id": profile,
            "provider": "custom",
            "config": {"baseUrl": "https://api.lmnr.ai/v1"},
            "models": ["flow-1"],
        },
    }
