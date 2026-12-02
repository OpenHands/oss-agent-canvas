import sys
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace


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


def install_sdk(monkeypatch, execute):
    captured = {"instances": []}
    agent = SimpleNamespace(
        tools=[
            SimpleNamespace(name=name)
            for name in ("terminal", "file_editor", "browser", "task")
        ]
    )

    class Conversation:
        def __init__(self, **kwargs):
            assert "max_budget_per_run" not in kwargs
            captured["conversation"] = kwargs
            captured["instance"] = self
            captured["instances"].append(self)
            self.kwargs, self.messages = kwargs, []
            self.cost, self.closed = 0.0, False
            self.state = SimpleNamespace(
                execution_status=SimpleNamespace(value="finished")
            )
            self.id = "native-sdk-conversation-" + str(len(captured["instances"]))
            self.conversation_stats = SimpleNamespace(
                get_combined_metrics=lambda: SimpleNamespace(accumulated_cost=self.cost)
            )

        def send_message(self, prompt):
            self.messages.append(prompt)
            captured["prompt"] = prompt

        def run(self):
            captured.update(
                instance=self, conversation=self.kwargs, prompt=self.messages[-1]
            )
            self.cost += 0.12
            execute(Path(captured["conversation"]["workspace"]))

        def close(self):
            self.closed = True
            captured["closed"] = True

    modules = {
        "openhands": {},
        "openhands.sdk": {
            "Conversation": Conversation,
            "LLM": lambda **kwargs: captured.update(llm=kwargs) or object(),
        },
        "openhands.sdk.tool": {"Tool": lambda name: SimpleNamespace(name=name)},
        "openhands.tools": {},
        "openhands.tools.preset": {},
        "openhands.tools.preset.default": {
            "get_default_agent": lambda **kwargs: agent,
            "register_builtins_agents": lambda: None,
        },
        "openhands.tools.task": {"TaskToolSet": SimpleNamespace(name="task")},
    }
    for name, values in modules.items():
        module = ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test")
    monkeypatch.setenv("LITELLM_API_KEY", "private-test-key")
    return captured
