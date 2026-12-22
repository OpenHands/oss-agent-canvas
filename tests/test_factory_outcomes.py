import importlib.util
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "plugins/github-pr-reviewer-events/scripts/factory_outcomes.py"
)
spec = importlib.util.spec_from_file_location("review_outcomes", SCRIPT)
outcomes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(outcomes)


class OutcomeHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received = (self.path, self.headers["Authorization"], body)
        self.send_response(self.server.response_code)
        self.end_headers()

    def log_message(self, *args):
        pass


class FactoryOutcomeTests(unittest.TestCase):
    def test_reports_a_typed_value_over_http_without_blocking_on_rejection(self):
        with HTTPServer(("127.0.0.1", 0), OutcomeHandler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            env = {
                "AUTOMATION_OUTCOME_URL": f"http://127.0.0.1:{server.server_port}/v1/outcomes",
                "AUTOMATION_OUTCOME_TOKEN": "test-run-token",
            }
            try:
                for status in (201, 422):
                    with self.subTest(status=status), patch.dict(os.environ, env):
                        server.response_code = status
                        outcomes.report_count(
                            "bot_reviews_submitted", dedupe_key="OpenHands/repo:123"
                        )
                        self.assertEqual(
                            server.received,
                            (
                                "/v1/outcomes",
                                "Bearer test-run-token",
                                {
                                    "dedupe_key": "OpenHands/repo:123",
                                    "values": [
                                        {
                                            "key": "bot_reviews_submitted",
                                            "type": "number",
                                            "value": 1,
                                        }
                                    ],
                                },
                            ),
                        )
                server.response_code = 201
                with patch.dict(os.environ, {**env, "AUTOMATION_RUN_ID": "run-1"}):
                    self.assertTrue(
                        outcomes.report_activation(
                            "conversation-1",
                            repository="OpenHands/repo",
                            pr_number=123,
                        )
                    )
                self.assertEqual(
                    server.received[2],
                    {
                        "dedupe_key": "run-1:conversation-1",
                        "values": [
                            {
                                "key": "conversation_activated",
                                "type": "json",
                                "value": {
                                    "conversation_id": "conversation-1",
                                    "repository": "OpenHands/repo",
                                    "pr_number": 123,
                                },
                            }
                        ],
                    },
                )
            finally:
                server.shutdown()
                worker.join()

    def test_standalone_runs_do_not_require_outcome_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            outcomes.report_count("bot_reviews_submitted")
