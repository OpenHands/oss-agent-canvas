import json
import os

from agent_runtime import model_config, terminal_environment
from github_destination import GitHubDestination
from triage_workflow import settings_for

from test_weekly import CONFIG


def test_terminal_only_inherits_approved_credentials(tmp_path, monkeypatch):
    for name in ("LMNR_PROJECT_API_KEY", "SESSION_API_KEY", "LITELLM_API_KEY"):
        monkeypatch.setenv(name, "internal-service-credential")
    destination = GitHubDestination(CONFIG)
    monkeypatch.setenv("GH_TOKEN", "ghs_publication")
    monkeypatch.setenv("GH_READ_TOKEN", "read_only_token")
    destination.prepare(preview=False)
    with terminal_environment(
        tmp_path, destination.environment(tmp_path), destination.secrets
    ):
        assert os.environ["GH_TOKEN"] == "ghs_publication"
        assert os.environ["GH_READ_TOKEN"] == "read_only_token"
        assert (
            not {"LMNR_PROJECT_API_KEY", "SESSION_API_KEY", "LITELLM_API_KEY"}
            & os.environ.keys()
        )
    assert os.environ["LMNR_PROJECT_API_KEY"] == "internal-service-credential"


def test_publication_scope_and_search_only_repositories(monkeypatch):
    from finding_source import LaminarFindingSource

    config = CONFIG | {"search_repositories": ["example/SOURCE", "Example/other"]}
    destination = GitHubDestination(config)
    source = LaminarFindingSource(config, {})
    settings = settings_for(config, source, destination, False, 2)
    assert destination.settings["repositories"] == ["Example/source"]
    assert destination.settings["search_repositories"] == ["Example/other"]
    assert settings["max_representatives_per_topic"] == 2
    assert (
        settings_for(
            config | {"summary_namespace": "qa"},
            source,
            destination,
            False,
            2,
        )["scope"]
        != settings["scope"]
    )

    monkeypatch.setenv("GH_TOKEN", "ghs_test_installation")
    monkeypatch.setenv("GH_READ_TOKEN", "read_only_token")
    destination.prepare(preview=False)
    assert destination.secrets["GH_TOKEN"] == "ghs_test_installation"
    destination.prepare(preview=True)
    assert destination.secrets["GH_TOKEN"] == "read_only_token"


def test_saved_openhands_profile_is_still_supported(monkeypatch):
    data = {
        "/api/agent-profiles/qa": {
            "profile": {"agent_kind": "openhands", "llm_profile_ref": "provider"}
        },
        "/api/profiles/provider": {
            "config": {
                "model": "openai/gpt-6-sol",
                "api_key": "test-provider-key",
                "telemetry": True,
            }
        },
    }
    monkeypatch.setattr(
        "agent_runtime.native_request",
        lambda path, **kwargs: json.dumps(data[path]).encode(),
    )
    assert model_config({"triage_agent_profile": "qa"}, {}, {}) == {
        "model": "openai/gpt-6-sol",
        "api_key": "test-provider-key",
    }
