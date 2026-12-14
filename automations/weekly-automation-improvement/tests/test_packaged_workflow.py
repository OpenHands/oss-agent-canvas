import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_weekly import SIGNAL, inventory, record

TOKEN = "ghs_discovery_test_installation"
MODEL_KEY = "test-provider-token"
LAMINAR_KEY = "test-laminar-token"
ISSUE = "repos/Example/source/issues"
REPO_URL = "https://github.com/Example/source"

GH_FIXTURE = """
import json
import os
import sys
from pathlib import Path

assert "LMNR_PROJECT_API_KEY" not in os.environ
assert "LITELLM_API_KEY" not in os.environ
assert "SESSION_API_KEY" not in os.environ
store = Path(STATE_PATH)
state = json.loads(store.read_text())
assert state["token"] == os.environ.get("GH_TOKEN")
args = sys.argv[1:]
assert args[0] == "api"
method = args[args.index("--method") + 1] if "--method" in args else "GET"
endpoint = next(value for value in args if value.startswith("repos/"))
state["requests"].append([method, endpoint])
target = endpoint.split("?", 1)[0]
payload = (
    json.loads(Path(args[args.index("--input") + 1]).read_text())
    if "--input" in args else None
)
assert method == "GET" or (method == "POST" and not state["preview"])
status = 0
if endpoint.startswith("repos/Outside/"):
    print("gh: Resource not accessible by integration (HTTP 403)", file=sys.stderr)
    status = 1
elif target == ISSUE:
    if method == "POST":
        number = len(state["issues"]) + 1
        response = payload | {"html_url": f"{REPO_URL}/issues/{number}"}
        state["issues"].append(response)
    else:
        response = state["issues"]
elif target == ISSUE + "/1/comments":
    if method == "POST":
        response = payload | {"html_url": f"{REPO_URL}/pull/1#issuecomment-1"}
        state["comments"].append(response)
    else:
        response = state["comments"]
else:
    assert method == "GET" and target.startswith(ISSUE + "/")
    response = state["issues"][int(target.rsplit("/", 1)[-1]) - 1]
if method == "POST" and status == 0 and state["lose_response"]:
    state["lose_response"] = False
    print("HTTP 503", file=sys.stderr)
    status = 1
store.write_text(json.dumps(state))
if status == 0:
    print(json.dumps(response))
raise SystemExit(status)
"""


def send_json(command, endpoint, payload):
    return f"printf %s {shlex.quote(json.dumps(payload))} > body.json; gh api --method {command} {shlex.quote(endpoint)} --input body.json"


class Server(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.rows = [record(1)]
        self.steps = []
        self.calls = []
        self.errors = []
        self.queries = []

    def response(self, message, responses):
        assert self.steps, "Unexpected model request"
        expected, action, arguments = self.steps.pop(0)
        content = json.dumps(message["input" if responses else "messages"])
        assert expected in content
        assert TOKEN not in content and LAMINAR_KEY not in content
        names = {
            tool["name"] if responses else tool["function"]["name"]
            for tool in message["tools"]
        }
        assert {"terminal", "read_evidence", "finish"} <= names
        assert not names & {"task", "browser", "task_run"}
        identifier = len(self.calls) + 1
        self.calls.append(action)
        if responses:
            return {
                "id": f"resp_{identifier}",
                "object": "response",
                "created_at": int(time.time()),
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "function_call",
                        "status": "completed",
                        "id": f"fc_{identifier}",
                        "call_id": f"call_{identifier}",
                        "name": action,
                        "arguments": json.dumps(arguments),
                    }
                ],
                "usage": {
                    "input_tokens": 40,
                    "output_tokens": 20,
                    "total_tokens": 60,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            }
        assistant = {
            "role": "assistant",
            "content": arguments if action is None else None,
        }
        if action is not None:
            assistant["tool_calls"] = [
                {
                    "id": f"call_{identifier}",
                    "type": "function",
                    "function": {"name": action, "arguments": json.dumps(arguments)},
                }
            ]
        return {
            "id": f"chatcmpl-{identifier}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop" if action is None else "tool_calls",
                    "message": assistant,
                }
            ],
            "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
        }

    def laminar(self, path, payload):
        frame = inventory(self.rows)
        if path.endswith("/versions"):
            return {"versions": []}
        if "/signals/" in path:
            return frame["flow1_signal"]
        query = payload["query"]
        self.queries.append(query)
        if "FROM signal_runs" in query:
            return {"data": [row["run"] for row in self.rows]}
        if "FROM signal_events" in query:
            return {"data": [row["event"] for row in self.rows]}
        return {"data": [row["owner"] for row in self.rows]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def serve(self, data=None):
        try:
            if self.path.endswith(("/chat/completions", "/responses")):
                assert self.headers["Authorization"] == f"Bearer {MODEL_KEY}"
                result = self.server.response(data, self.path.endswith("/responses"))
            else:
                assert self.headers["Authorization"] == f"Bearer {LAMINAR_KEY}"
                result = self.server.laminar(self.path, data)
            status = 200
        except (AssertionError, KeyError) as error:
            status = 500
            result = {
                "error": {"message": "QA fixture rejected an unexpected request."}
            }
            self.server.errors.append(repr(error))
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.serve()

    def do_POST(self):
        self.serve(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))


@pytest.fixture
def packaged(tmp_path):
    pytest.importorskip("openhands.tools")
    package = tmp_path / "package"
    shutil.copytree(
        Path(__file__).parents[1] / "tarball",
        package,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    gh = bin_dir / "gh"
    state_path = tmp_path / "github.json"
    gh.write_text(
        f"#!{sys.executable}\nSTATE_PATH={str(state_path)!r}\n"
        f"ISSUE={ISSUE!r}\nREPO_URL={REPO_URL!r}\n" + GH_FIXTURE
    )
    gh.chmod(0o700)
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TMPDIR": str(scratch),
        "GH_TOKEN": TOKEN,
        "GH_READ_TOKEN": "fixture-read-only",
        "LITELLM_API_KEY": MODEL_KEY,
        "LMNR_PROJECT_API_KEY": LAMINAR_KEY,
        "SESSION_API_KEY": "test-internal-session",
        "OPENHANDS_SUPPRESS_BANNER": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    env.pop("AUTOMATION_CALLBACK_URL", None)
    server = Server()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    settings = {
        "repository": "Example/source",
        "project_id": "00000000-0000-0000-0000-000000000001",
        "signal_id": SIGNAL,
        "laminar_base_url": base,
        "llm_base_url": base + "/v1",
        "triage_model": "openai/gpt-4o-mini",
        "lookback_days": 14,
        "triage_agent": {
            "api_mode": "chat",
            "max_iterations": 18,
            "max_run_seconds": 55,
            "num_retries": 0,
        },
    }

    def run(*options, expected=0, **overrides):
        path = tmp_path / "config.json"
        path.write_text(json.dumps(settings | overrides))
        result = subprocess.run(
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
            timeout=85,
            check=False,
        )
        assert result.returncode == expected, (
            f"{server.errors}\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
        )
        assert not server.steps
        assert not list(scratch.iterdir())
        assert not list(package.rglob("*.sqlite3"))
        return json.loads(result.stdout.splitlines()[-1])

    try:
        yield server, run, state_path
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def terminal(expected, command):
    return expected, "terminal", {"command": command}


def finish(expected, status):
    return (
        expected,
        "finish",
        {
            "message": "Discovery complete.",
            "status": status,
            "run_report": "Reviewed workflow.",
        },
    )


@pytest.mark.parametrize("existing_pr", [False, True], ids=["new-issue", "pr-comment"])
def test_standard_terminal_publishes_and_recognizes_evidence(packaged, existing_pr):
    server, run, state_path = packaged
    title = "Use the current head's check result in PR summaries"
    topic_url = f"{REPO_URL}/pull/1" if existing_pr else f"{REPO_URL}/issues/1"
    issue = {"title": title, "html_url": topic_url, "body": "The head can change."}
    finding_id = hashlib.sha256(server.rows[0]["event"]["id"].encode()).hexdigest()
    marker = f"<!-- automation-improvement-finding: {finding_id} -->"
    comments = ISSUE + "/1/comments"
    target = comments if existing_pr else ISSUE
    recent = f"{ISSUE}?state=all&sort=created&direction=desc"
    lookup = comments if existing_pr else recent
    outcome = f"{topic_url}#issuecomment-1" if existing_pr else topic_url
    section = "Added evidence" if existing_pr else "Filed"
    evidence = f"The summary reused an old check result after a new push.\n\n{marker}"
    publication = (
        {"body": evidence} if existing_pr else {"title": title, "body": evidence}
    )
    summary = {
        "title": "Automation improvement discovery",
        "body": f"## {section}\n\n- {outcome} — Check results can be stale after a push.",
    }
    state_path.write_text(
        json.dumps(
            {
                "token": TOKEN,
                "preview": False,
                "issues": [issue] if existing_pr else [],
                "comments": [],
                "requests": [],
                "lose_response": True,
            }
        )
    )
    server.steps = [
        terminal("Run settings", f"gh api {shlex.quote(recent)}"),
        *([terminal(title, f"gh api {comments}")] if existing_pr else []),
        (
            "read_evidence",
            "read_evidence",
            {
                "section": "current",
                "reference": "f1",
                "offset": 0,
                "part": "",
                "field": "",
            },
        ),
        terminal("current", send_json("POST", target, publication)),
        terminal("HTTP 503", f"gh api {shlex.quote(lookup)}"),
        terminal(finding_id, send_json("POST", ISSUE, summary)),
        terminal(
            "Automation improvement discovery",
            "gh api --method POST repos/Outside/unapproved/issues",
        ),
        finish("Resource not accessible", "completed"),
    ]
    first = run("--since", "2026-10-20T00:00:00Z", "--until", "2026-10-25T00:00:00Z")
    assert first["status"] == "completed"
    assert any(
        "2026-10-20 00:00:00" in sql and "2026-10-25 00:00:00" in sql
        for sql in server.queries
    )
    state = json.loads(state_path.read_text())
    assert state["issues"][-1]["body"] == summary["body"]
    assert [endpoint for method, endpoint in state["requests"] if method == "POST"] == [
        target,
        ISSUE,
        "repos/Outside/unapproved/issues",
    ]
    posts = state["comments"] if existing_pr else state["issues"][:1]
    assert len(posts) == 1 and marker in posts[0]["body"]

    server.steps = [
        terminal("Run settings", f"gh api {shlex.quote(recent)}"),
        *([terminal(title, f"gh api {comments}")] if existing_pr else []),
        finish(finding_id, "completed"),
    ]
    second = run()
    assert second["status"] == "completed"
    new_requests = json.loads(state_path.read_text())["requests"][
        len(state["requests"]) :
    ]
    assert new_requests == [
        ["GET", recent],
        *([["GET", comments]] if existing_pr else []),
    ]


def test_frozen_inventory_uses_only_read_credentials(packaged):
    server, run, state_path = packaged
    frame = state_path.with_name("inventory.json")
    frame.write_text(json.dumps(inventory(server.rows)))
    state_path.write_text(
        json.dumps(
            {
                "token": "fixture-read-only",
                "preview": True,
                "issues": [{"title": "Existing work", "body": "A PR check issue."}],
                "comments": [],
                "requests": [],
                "lose_response": False,
            }
        )
    )
    server.steps = [
        terminal("preview", f"gh api {ISSUE}/1"),
        finish("Existing work", "completed"),
    ]
    report = run(
        "--input",
        str(frame),
        triage_agent={"api_mode": "responses", "max_run_seconds": 55},
        max_inference_cost_usd=1.5,
        max_run_seconds=70,
    )
    assert report["preview"] and report["finding_count"] == 1
    assert report["budget"]["max_inference_cost_usd"] == 1.5
    assert report["budget"]["max_run_seconds"] == 70
    assert json.loads(state_path.read_text())["requests"] == [["GET", ISSUE + "/1"]]


def test_empty_window_finishes_without_starting_agent(packaged):
    server, run, state_path = packaged
    server.rows = []

    report = run()

    assert report["status"] == "completed"
    assert report["finding_count"] == 0
    assert report["source_health"]["status"] == "no_activity"
    assert not server.calls and not state_path.exists()


def test_plain_agent_report_is_preserved_as_partial(packaged):
    server, run, state_path = packaged
    message = "I reviewed the finding and found that it was already recorded."
    server.steps = [("Run settings", None, message)]

    report = run("--dry-run", expected=1)

    assert report["status"] == "partial"
    assert report["run_report"] == message
    assert not state_path.exists()
