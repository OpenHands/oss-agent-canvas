import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_triage import disposition, plan, recurrence, topic
from test_weekly import SIGNAL, inventory, record


class FixtureServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.model_turns = []
        self.laminar_calls = []
        self.errors = []
        self.rows = [record(1), record(2)]
        self.behavior = "topic"
        self.representatives = 1
        self.bad_first_plan = None
        self.received_correction = False

    def model(self, payload, mode):
        assert {
            tool["name"] if mode == "responses" else tool["function"]["name"]
            for tool in payload["tools"]
        } == {"read_discovery", "finish"}
        assert "test-github-token-not-for-model" not in json.dumps(payload)
        assert "test-laminar-token-not-for-model" not in json.dumps(payload)
        text = json.dumps(
            payload["input"] if mode == "responses" else payload["messages"]
        )
        seen_read = "Failure hidden" in text
        seen_work = '"w1"' in text or '\\"w1\\"' in text
        if not seen_read:
            name = "read_discovery"
            arguments = {
                "section": "finding",
                "reference": "f1",
                "offset": 0,
                "part": "",
                "field": "",
            }
        elif self.behavior == "recurrence" and not seen_work:
            name = "read_discovery"
            arguments = {
                "section": "search",
                "reference": "",
                "offset": 0,
                "part": "",
                "field": "",
            }
        else:
            name = "finish"
            refs = [f"f{index}" for index in range(1, len(self.rows) + 1)]
            if self.behavior == "recurrence":
                result = plan(recurrences=[recurrence(*refs)])
            elif self.behavior == "decline":
                result = plan(dispositions=[disposition(*refs)])
            else:
                result = plan(
                    topic(*refs, representatives=refs[: self.representatives])
                )
            if self.bad_first_plan and not self.received_correction:
                sdk_rejected_uuid = (
                    self.bad_first_plan == "raw_reference"
                    and self.model_turns[-1:] == ["finish"]
                    and self.rows[0]["event"]["id"] in text
                )
                if "Your plan was rejected." in text or sdk_rejected_uuid:
                    self.received_correction = True
                elif self.bad_first_plan == "public_text":
                    result["topics"][0]["brief"]["example"] = "Read `private details`."
                else:
                    result["topics"][0]["representative_refs"] = [
                        self.rows[0]["event"]["id"]
                    ]
            arguments = {"message": "Prepared a discovery plan.", **result}
        self.model_turns.append(name)
        serial = len(self.model_turns)
        now = int(time.time())
        if mode == "responses":
            return {
                "id": f"resp_{serial}",
                "object": "response",
                "created_at": now,
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "function_call",
                        "status": "completed",
                        "id": f"fc_{serial}",
                        "call_id": f"call_{serial}",
                        "name": name,
                        "arguments": json.dumps(arguments),
                    }
                ],
                "usage": {
                    "input_tokens": 30,
                    "output_tokens": 20,
                    "total_tokens": 50,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            }
        return {
            "id": f"chatcmpl-{serial}",
            "object": "chat.completion",
            "created": now,
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call_{serial}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(arguments),
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
        }

    def laminar(self, path, payload):
        self.laminar_calls.append(path)
        frame = inventory(self.rows)
        if path.endswith("/versions"):
            return {"versions": []}
        if "/signals/" in path:
            return frame["flow1_signal"]
        if "/llm-profiles/" in path:
            return frame["flow1_profile"]
        if "FROM signal_runs" in payload["query"]:
            return {"data": [row["run"] for row in self.rows]}
        if "FROM signal_events" in payload["query"]:
            return {"data": [row["event"] for row in self.rows]}
        return {"data": [row["owner"] for row in self.rows]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def serve(self, payload=None):
        try:
            if self.path.endswith(("/chat/completions", "/responses")):
                assert self.headers["Authorization"] == "Bearer test-provider-token"
                mode = "responses" if self.path.endswith("/responses") else "chat"
                value = self.server.model(payload, mode)
            else:
                assert (
                    self.headers["Authorization"]
                    == "Bearer test-laminar-token-not-for-model"
                )
                value = self.server.laminar(self.path, payload or {})
            body = json.dumps(value).encode()
            self.send_response(200)
        except Exception as error:
            self.server.errors.append(repr(error))
            self.send_response(500)
            body = b'{"error":{"message":"Fixture could not answer request."}}'
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.serve()

    def do_POST(self):
        self.serve(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))


def fake_gh():
    from test_topic_issue import GitHub

    assert os.environ["GH_TOKEN"] == "test-github-token-not-for-model"
    assert (
        "LMNR_PROJECT_API_KEY" not in os.environ and "LITELLM_API_KEY" not in os.environ
    )
    state = Path(os.environ["GH_CONFIG_DIR"]) / "state.json"
    values = json.loads(state.read_text()) if state.exists() else {}
    github = GitHub()
    for key, value in values.items():
        setattr(
            github, key, set(value) if key in ("labels", "hidden_issues") else value
        )
    try:
        print(github(["gh", *sys.argv[1:]]))
    except TimeoutError:
        print("HTTP/2.0 503 Service Unavailable\n\n{}")
        return 1
    finally:
        state.write_text(json.dumps(vars(github), default=list))
    return 0


@pytest.fixture
def packaged(tmp_path):
    pytest.importorskip("openhands.sdk")
    source = Path(__file__).parents[1] / "tarball"
    package = tmp_path / "package"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__"))
    fake = tmp_path / "bin"
    fake.mkdir()
    gh = fake / "gh"
    env = os.environ | {
        "PATH": f"{fake}:{os.environ['PATH']}",
        "GH_CONFIG_DIR": str(tmp_path),
        "GH_TOKEN": "test-github-token-not-for-model",
        "LITELLM_API_KEY": "test-provider-token",
        "LMNR_PROJECT_API_KEY": "test-laminar-token-not-for-model",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "OTEL_SDK_DISABLED": "true",
        "OPENHANDS_SUPPRESS_BANNER": "1",
    }
    env.pop("AUTOMATION_CALLBACK_URL", None)
    tests = Path(__file__).resolve().parent
    gh.write_text(
        f"#!{sys.executable}\nimport sys\nsys.path[:0] = [{str(tests)!r}, {str(package)!r}]\nfrom test_packaged_workflow import fake_gh\nraise SystemExit(fake_gh())\n"
    )
    gh.chmod(0o700)
    server = FixtureServer()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    config = {
        "repository": "Example/source",
        "project_id": "00000000-0000-0000-0000-000000000001",
        "signal_id": SIGNAL,
        "laminar_base_url": base,
        "llm_base_url": base + "/v1",
        "state_dir": str(tmp_path / "workflow"),
        "triage_model": "openai/gpt-4o-mini",
        "since": "2026-10-20T00:00:00Z",
        "until": "2026-10-25T00:00:00Z",
        "triage_agent": {
            "num_retries": 0,
            "llm_timeout": 10,
            "max_run_seconds": 25,
            "max_iterations": 8,
        },
        "publication_retry_seconds": 0,
    }

    def run(*options, expected=0, **overrides):
        effective = config | overrides
        path = tmp_path / "config.json"
        path.write_text(json.dumps(effective))
        process = subprocess.run(
            [
                sys.executable,
                str(package / "triage_workflow.py"),
                "--config",
                str(path),
                *options,
            ],
            cwd=package,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert process.returncode == expected, (
            server.errors,
            process.stdout[-8000:],
            process.stderr[-8000:],
        )
        return json.loads(process.stdout.splitlines()[-1])

    try:
        yield server, run, tmp_path
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("mode,limit", [("chat", 1), ("responses", 2)])
def test_packaged_live_collection_publish_recur_and_replay(packaged, mode, limit):
    server, run, root = packaged
    server.representatives = limit
    server.bad_first_plan = "public_text" if mode == "chat" else "raw_reference"
    settings = {"api_mode": mode, "num_retries": 0, "max_run_seconds": 25}
    first = run("--limit", str(limit), triage_agent=settings)
    assert first["status"] == "published" and first["finding_counts"] == {"handled": 2}
    assert len(first["topics"][0]["topic"]["representative_event_ids"]) == limit
    assert server.model_turns == ["read_discovery", "finish", "finish"]
    assert server.received_correction
    assert server.laminar_calls
    path = root / "state.json"
    before = path.read_bytes()
    assert run(triage_agent=settings)["status"] == "no_unhandled_findings"
    assert before == path.read_bytes() and len(server.model_turns) == 3

    server.rows = [record(3)]
    server.behavior = "recurrence"
    result = run(triage_agent=settings)
    assert result["status"] == "published"
    assert server.model_turns[-3:] == ["read_discovery", "read_discovery", "finish"]
    state = json.loads(path.read_text())
    assert len(state["comments"]) == 1
    assert (
        len([item for item in state["issues"] if "improvement-topic" in item["labels"]])
        == 1
    )


def test_packaged_frozen_preview_and_decline_are_write_free(packaged):
    server, run, root = packaged
    server.behavior = "decline"
    source = root / "frozen.json"
    source.write_text(json.dumps(inventory(server.rows)))
    override = {
        "isolated_validation": True,
        "population_limit": 2,
        "triage_agent": {"api_mode": "chat", "max_run_seconds": 25},
    }
    result = run("--input", str(source), "--dry-run", **override)
    assert result["status"] == "preview"
    assert not list((root / "workflow").glob("*.sqlite3"))
    result = run("--input", str(source), **override)
    assert result["status"] == "no_action"
    state = json.loads((root / "state.json").read_text())
    assert not state["comments"] and not state["issues"]
    assert not server.laminar_calls


def test_packaged_recovers_lost_create_using_durable_journal(packaged):
    server, run, root = packaged
    server.rows.append(record(3))
    server.representatives = 3
    state_file = root / "state.json"
    state_file.write_text(json.dumps({"lose_topic_response": True}))
    settings = {"api_mode": "chat", "max_run_seconds": 25}
    first = run("--limit", "3", expected=1, triage_agent=settings)
    assert first["topics"][0]["status"] == "pending"
    assert len(first["topics"][0]["topic"]["representative_event_ids"]) == 3
    second = run(triage_agent=settings)
    assert second["status"] == "published" and second["finding_counts"] == {
        "handled": 3
    }
    state = json.loads(state_file.read_text())
    assert (
        len([item for item in state["issues"] if "improvement-topic" in item["labels"]])
        == 1
    )
    assert any("state=all&since=" in " ".join(call) for call in state["calls"])
    assert server.model_turns == ["read_discovery", "finish"]
