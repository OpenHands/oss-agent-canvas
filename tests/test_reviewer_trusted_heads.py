"""Every PR reviewer copy runs no PR code and reads untrusted heads' guidance from base."""

import contextlib
import io
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import NAMESPACE_URL, UUID, uuid5

from test_automation_reliability import load_function

ROOT = Path(__file__).resolve().parents[1]
REVIEWER_DIRS = sorted(
    path.parent for path in (ROOT / "plugins").glob("github-pr-reviewer*/scripts/worker.py")
)
SCRIPT_MODULES = ("main", "worker", "github_client", "maintainer_handoff", "agent_conversation")


def load_worker(directory):
    """Import one copy's worker.py; the SDK-backed dispatcher is not needed here."""
    for name in SCRIPT_MODULES:
        sys.modules.pop(name, None)
    dispatcher = types.ModuleType("agent_conversation")
    dispatcher.AgentConversationDispatcher = object
    sys.modules["agent_conversation"] = dispatcher
    sys.path.insert(0, str(directory))
    try:
        import worker
    finally:
        sys.path.remove(str(directory))
        for name in SCRIPT_MODULES:
            sys.modules.pop(name, None)
    return worker


def reviewer(module, gh):
    run = object.__new__(module.PullRequestReviewer)
    run.config = {"trigger_label": "openhands-review-canary"}
    run.repository = "OpenHands/repo"
    run.token = "token"
    run.token_name = "GITHUB_TOKEN_REVIEW"
    run.github_login = "all-hands-bot"
    run.gh = gh
    run.dispatcher = Mock()
    return run


def pull_request(head_repo, labels=()):
    return {
        "number": 5,
        "head": {"sha": "head-5", "repo": {"full_name": head_repo}},
        "base": {"ref": "main"},
        "user": {"login": "alice"},
        "labels": [{"name": name} for name in labels],
        "requested_reviewers": [],
        "draft": False,
    }


class TrustedHeadTests(unittest.TestCase):
    def test_every_reviewer_copy_is_covered(self):
        self.assertEqual(
            {directory.parent.name for directory in REVIEWER_DIRS},
            {"github-pr-reviewer", "github-pr-reviewer-canary", "github-pr-reviewer-events"},
        )

    def test_fork_head_is_untrusted_without_reading_permissions(self):
        for directory in REVIEWER_DIRS:
            with self.subTest(directory=directory):
                gh = Mock()
                run = reviewer(load_worker(directory), gh)
                self.assertFalse(run._trusted_head(pull_request("someone/repo")))
                gh.assert_not_called()

    def test_author_permission_decides_a_same_repository_head(self):
        cases = {"admin": True, "write": True, "read": False, "none": False}
        for directory in REVIEWER_DIRS:
            for permission, trusted in cases.items():
                with self.subTest(directory=directory, permission=permission):
                    gh = Mock(return_value={"permission": permission})
                    run = reviewer(load_worker(directory), gh)
                    self.assertIs(run._trusted_head(pull_request("OpenHands/repo")), trusted)
                    self.assertIs(run._trusted_head(pull_request("OpenHands/repo")), trusted)
                    gh.assert_called_once_with("GET", "/collaborators/alice/permission")

    def test_unreadable_permission_is_untrusted(self):
        for directory in REVIEWER_DIRS:
            with self.subTest(directory=directory):
                gh = Mock(side_effect=HTTPError("url", 404, "Not Found", {}, None))
                run = reviewer(load_worker(directory), gh)
                self.assertFalse(run._trusted_head(pull_request("OpenHands/repo")))


class ReviewPromptTests(unittest.TestCase):
    def prompt(self, directory, head_repo):
        run = reviewer(load_worker(directory), Mock(return_value={"permission": "write"}))
        pr = pull_request(head_repo, labels=["openhands-review-canary"])
        return run._prompt(pr, {"id": 7, "created_at": "t"}, label="openhands-review-canary")

    def test_no_review_runs_the_pull_request_code(self):
        for directory in REVIEWER_DIRS:
            for head_repo in ("OpenHands/repo", "someone/repo"):
                with self.subTest(directory=directory, head_repo=head_repo):
                    prompt = self.prompt(directory, head_repo)
                    self.assertIn("Do not run, build, install, or test", prompt)
                    self.assertNotIn("focused tests", prompt)
                    self.assertIn("`git init repo`", prompt)
                    self.assertIn("never in the working directory itself", prompt)

    def test_untrusted_head_reads_base_guidance(self):
        for directory in REVIEWER_DIRS:
            with self.subTest(directory=directory):
                prompt = self.prompt(directory, "someone/repo")
                self.assertIn("UNTRUSTED HEAD", prompt)
                self.assertIn("Read the guidance from the base branch `main`", prompt)

    def test_every_head_may_be_approved(self):
        for directory in REVIEWER_DIRS:
            for head_repo in ("OpenHands/repo", "someone/repo"):
                with self.subTest(directory=directory, head_repo=head_repo):
                    prompt = self.prompt(directory, head_repo)
                    self.assertIn("Use `event: APPROVE` when there are", prompt)
                    self.assertEqual("UNTRUSTED HEAD" in prompt, head_repo == "someone/repo")


class ScheduledScanTests(unittest.TestCase):
    def test_factory_scan_leaves_bot_requests_to_the_webhook_reviewer(self):
        directory = ROOT / "plugins/github-pr-reviewer/scripts"
        module = load_worker(directory)
        pr = pull_request("someone/repo", labels=["openhands-review-canary"])
        pr["requested_reviewers"] = [{"login": "all-hands-bot"}]
        run = reviewer(module, lambda method, path: {"id": 1} if path == "" else pr)
        run.config["handle_reviewer_requests"] = False
        run.gh_pages = lambda path: [pr]
        with patch.dict(os.environ, {"AUTOMATION_EVENT_PAYLOAD": ""}):
            run.run()
        run.dispatcher.deliver.assert_not_called()

    def test_scan_reviews_an_unrequested_fork_head_without_running_it(self):
        pr = pull_request("someone/repo")
        for directory in REVIEWER_DIRS:
            with self.subTest(directory=directory):
                module = load_worker(directory)
                run = reviewer(
                    module,
                    lambda method, path, body=None: {"id": 1} if path == "" else pr,
                )
                run.gh_pages = lambda path: [pr] if path.startswith("/pulls?") else []
                run.check_runs = lambda sha: []
                run.workflow_runs = lambda sha: []
                run.required_check_contexts = lambda number: []
                run.statuses = lambda sha: {}
                run.dispatcher.deliver.return_value = {
                    "disposition": "created",
                    "conversation_id": "conversation",
                }
                with patch.dict(os.environ, clear=False) as env, contextlib.redirect_stdout(io.StringIO()):
                    env.pop("AUTOMATION_EVENT_PAYLOAD", None)
                    env.pop("AUTOMATION_KV_TOKEN", None)
                    run.run()
                run.dispatcher.deliver.assert_called_once()
                prompt = run.dispatcher.deliver.call_args.kwargs["prompt"]
                self.assertIn("UNTRUSTED HEAD", prompt)
                self.assertIn("Do not run, build, install, or test", prompt)


class ConversationWorkspaceTests(unittest.TestCase):
    def test_each_conversation_gets_its_own_working_directory(self):
        for directory in REVIEWER_DIRS:
            with self.subTest(directory=directory):
                created = []

                class Remote:
                    @staticmethod
                    def attach(workspace, id, visualizer):
                        raise HTTPStatusError(404)

                    @staticmethod
                    def create(workspace, request, visualizer):
                        created.append(request)
                        return types.SimpleNamespace(close=lambda: None)

                class HTTPStatusError(Exception):
                    def __init__(self, status_code):
                        self.response = types.SimpleNamespace(status_code=status_code)

                namespace = {
                    "UUID": UUID,
                    "RemoteConversation": Remote,
                    "httpx": types.SimpleNamespace(HTTPStatusError=HTTPStatusError),
                    "LocalWorkspace": lambda **kwargs: kwargs,
                    "StartConversationRequest": lambda **kwargs: types.SimpleNamespace(**kwargs),
                    "SendMessageRequest": lambda **kwargs: kwargs,
                    "TextContent": lambda **kwargs: kwargs,
                    "automation_conversation_kwargs": lambda **kwargs: {},
                }
                deliver_once = load_function(
                    directory / "agent_conversation.py", "_deliver_once", namespace
                )
                dispatcher = types.SimpleNamespace(
                    _workspace=object(), profile_id=UUID(int=1), _secrets={}
                )
                conversation_id = uuid5(NAMESPACE_URL, "automation:repo:pr:5")

                deliver_once(dispatcher, conversation_id, "review", None, False, False)

                self.assertEqual(
                    created[0].workspace,
                    {"working_dir": f"/workspace/conversations/{conversation_id}"},
                )


if __name__ == "__main__":
    unittest.main()
