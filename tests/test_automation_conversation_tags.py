import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
AGENT_URL = "http://agent.invalid"
API_KEY = "test-key"
CONVERSATION_ID = "00000000-0000-0000-0000-000000000001"


class ConversationProvenanceTests(unittest.TestCase):
    def create_payload(self, launcher, args, env):
        requests = []
        responses = {
            f"{AGENT_URL}/api/settings": {"agent_settings": {"llm": {"model": "test"}}},
            f"{AGENT_URL}/api/settings/secrets": {"secrets": [{"name": "TEST_SECRET"}]},
            f"{AGENT_URL}/api/conversations": {"id": CONVERSATION_ID},
        }

        def urlopen(request, **kwargs):
            requests.append(request)
            return io.BytesIO(json.dumps(responses[request.full_url]).encode())

        script = ROOT / "plugins" / launcher / "scripts" / "main.py"
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "path", [str(script.parent), *sys.path]),
            patch("urllib.request.urlopen", side_effect=urlopen),
        ):
            launch = runpy.run_path(str(script))["create_conversation"]
            self.assertEqual(launch(*args), CONVERSATION_ID)

        (post,) = (request for request in requests if request.get_method() == "POST")
        self.assertEqual(post.full_url, f"{AGENT_URL}/api/conversations")
        self.assertEqual(post.get_header("X-session-api-key"), API_KEY)
        return json.loads(post.data)

    def test_create_payloads_include_tags_only_with_run_id(self):
        prompt = "Review this request"
        run_id = "00000000-0000-0000-0000-000000000002"
        automation_id = "00000000-0000-0000-0000-000000000003"
        automation_name = "é" * 256 + " extra"
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "run" / "workspace"
            agent_args = (AGENT_URL, API_KEY, prompt)
            launchers = {
                "fix-failing-version-bump": agent_args,
                "github-issue-resolver-extensions": (prompt, workspace),
                "github-issue-resolver-openhands": (prompt, workspace),
                "github-mention-responder": (prompt, "thread"),
                "github-pr-reviewer": (*agent_args, workspace),
                "github-pr-reviewer-canary": (*agent_args, workspace),
                "github-pr-reviewer-events": (*agent_args, workspace),
                "linear-assistant": (prompt, workspace),
                "slack-channel-monitor-allhands": (prompt,),
            }
            env = {
                "AGENT_SERVER_URL": AGENT_URL,
                "SESSION_API_KEY": API_KEY,
                "WORKSPACE_BASE": str(workspace),
                "AUTOMATION_CONVERSATION_ID": CONVERSATION_ID,
                "AUTOMATION_EVENT_PAYLOAD": '{"trigger":"event","automation_id":"other"}',
            }
            for launcher, args in launchers.items():
                with self.subTest(launcher=launcher):
                    baseline = self.create_payload(launcher, args, env)
                    self.assertNotIn("tags", baseline)
                    self.assertNotIn("trigger", baseline)
                    self.assertEqual(
                        baseline["initial_message"], {"content": [{"text": prompt}]}
                    )
                    if launcher == "github-mention-responder":
                        self.assertEqual(baseline["conversation_id"], CONVERSATION_ID)

                    named = {
                        **env,
                        "AUTOMATION_ID": automation_id,
                        "AUTOMATION_NAME": automation_name,
                    }
                    self.assertEqual(
                        self.create_payload(
                            launcher, args, {**named, "AUTOMATION_RUN_ID": ""}
                        ),
                        baseline,
                    )

                    run_tags = {"automationtrigger": "automation", "automationrunid": run_id}
                    self.assertEqual(
                        self.create_payload(
                            launcher, args, {**env, "AUTOMATION_RUN_ID": run_id}
                        ),
                        {**baseline, "tags": run_tags},
                    )
                    self.assertEqual(
                        self.create_payload(
                            launcher, args, {**named, "AUTOMATION_RUN_ID": run_id}
                        ),
                        {
                            **baseline,
                            "tags": {
                                **run_tags,
                                "automationid": automation_id,
                                "automationname": "é" * 256,
                            },
                        },
                    )
