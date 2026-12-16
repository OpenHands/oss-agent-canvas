import argparse
import datetime as dt
import hashlib
import math
import os
import re
import shutil
import signal
import sys
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_runtime import AgentDeadline, model_config, terminal_environment
from budget import RunBudget
from common import encode, read_json, redact, register_secret
from finding_source import LaminarFindingSource
from sources import github_token
from workflow_runtime import callback, load_credentials

ROOT = Path(__file__).parent
REPOSITORY = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
FINISH_SCHEMA = {
    "type": "object",
    "required": ["status"],
    "additionalProperties": False,
    "properties": {
        "status": {"enum": ["completed", "partial", "blocked"]},
    },
}


def settings_for(config, source, dry_run, limit):
    repository = config["repository"]
    repositories = config.get("repositories", {})
    if not isinstance(repositories, (dict, list)):
        raise ValueError("repositories must list GitHub repositories")
    names = [repository, *repositories]
    if any(
        not isinstance(name, str) or not re.fullmatch(REPOSITORY, name)
        for name in names
    ):
        raise ValueError("Use owner/repository names for GitHub destinations")
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("Choose one to three representatives per topic")
    if profile := config.get("triage_agent_profile"):
        if not isinstance(profile, str) or not re.fullmatch(r"[\w.-]+", profile):
            raise ValueError("Use a saved OpenHands agent profile name")
    for option, default, upper in (
        ("lookback_days", 7, 30),
        ("population_limit", 10_000, 10_000),
        ("finding_batch_size", 60, 200),
    ):
        value = config.get(option, default)
        if type(value) is not int or not 1 <= value <= upper:
            raise ValueError(f"{option} must be an integer from 1 to {upper}")
    for option in ("isolated_validation", "maintain_epic"):
        if option in config and type(config[option]) is not bool:
            raise ValueError(f"{option} must be a boolean")
    default_namespace = "validation" if config.get("isolated_validation") else "default"
    namespace = config.get("summary_namespace", default_namespace)
    if not isinstance(namespace, str) or not re.fullmatch(r"[\w.-]{1,60}", namespace):
        raise ValueError("Invalid summary_namespace")
    scope = hashlib.sha256(
        encode([source.key, repository.casefold(), namespace]).encode()
    ).hexdigest()[:20]
    year, week, _ = dt.datetime.now(dt.UTC).isocalendar()
    return {
        "repository": repository,
        "repositories": list(dict.fromkeys(names)),
        "scope": scope,
        "week": f"{year}-W{week:02d}",
        "max_representatives_per_topic": limit,
        "finding_batch_size": config.get("finding_batch_size", 60),
        "maintain_epic": config.get("maintain_epic", True),
        "isolated_validation": config.get("isolated_validation", False),
        "preview": dry_run,
    }


def run(config, *, dry_run=False, limit=3):
    preview = dry_run or bool(config.get("input"))
    budget = RunBudget(config)
    credentials = load_credentials(config)
    source = LaminarFindingSource(config, credentials)
    settings = settings_for(config, source, preview, limit)
    evidence = source.collect()
    if evidence["health"]["status"] == "incomplete":
        return {
            "status": "blocked",
            "source_health": evidence["health"],
            "summary": "The Signal window has attempts and no completions.",
        }
    result = {"status": "completed", "run_report": "No eligible findings collected."}
    if evidence["finding_count"] or not preview:
        result = review_findings(
            config,
            credentials,
            source,
            settings | {"source_snapshot": evidence},
            budget,
        )
    if evidence["collection_errors"] and result["status"] == "completed":
        result["status"] = "partial"
    return redact(
        result
        | {
            "source_health": evidence["health"],
            "finding_count": evidence["finding_count"],
            "preview": preview,
            "budget": budget.snapshot(),
        }
    )


def review_findings(config, credentials, source, settings, budget):
    preview = settings["preview"]
    token = (
        os.environ.get("GH_READ_TOKEN")
        if preview
        else github_token(config, settings["repositories"])
    )
    if not preview and not token.startswith("ghs_"):
        raise ValueError("Publication requires a seeded GitHub App installation token")
    register_secret(token)
    settings = settings | {"github_token_available": bool(token)}
    agent_settings = config.get("triage_agent", {})
    llm = model_config(config, credentials, agent_settings)
    with TemporaryDirectory(prefix="discovery-") as directory:
        workspace = Path(directory)
        if not preview:
            shutil.copyfile(
                ROOT / "weekly_coverage.py", workspace / "weekly_coverage.py"
            )
            (workspace / "weekly-coverage-source.json").write_text(
                encode(settings["source_snapshot"]), encoding="utf-8"
            )
        with terminal_environment(workspace, token):
            return run_agent(
                llm, source, settings, agent_settings, workspace, token, budget
            )


def run_agent(llm, source, settings, agent_settings, workspace, token, budget):
    from openhands.sdk import LLM, Conversation
    from openhands.sdk.event import ActionEvent, MessageEvent
    from openhands.sdk.llm import TextContent
    from openhands.sdk.tool import Tool
    from openhands.sdk.tool.builtins.finish import FinishAction
    from openhands.tools.preset.default import get_default_agent
    from openhands.tools.terminal import TerminalTool
    from triage_tools import DiscoveryReadTool, readers

    reader_id = uuid.uuid4().hex
    preset = get_default_agent(
        llm=LLM.model_validate(llm),
        cli_mode=True,
        finish_tool_response_schema=FINISH_SCHEMA,
    )
    tools = [
        Tool(
            name=tool.name,
            params={
                "terminal_type": "subprocess",
                "max_observation_wait_seconds": 20,
            },
        )
        if tool.name == TerminalTool.name
        else tool
        for tool in preset.tools
        if tool.name not in ("task", "task_tracker")
    ]
    agent = preset.model_copy(
        update={
            "tools": [
                *tools,
                Tool(name=DiscoveryReadTool.name, params={"reader_id": reader_id}),
            ]
        }
    )
    prompt = "\n\n".join(
        [
            (ROOT / name).read_text(encoding="utf-8")
            for name in ("discovery.md", "github.md")
        ]
        + ["Run settings\n" + encode(settings)]
    )
    previous = signal.getsignal(signal.SIGALRM)
    seconds = budget.timeout(agent_settings.get("max_run_seconds", 600))
    if seconds <= 0:
        raise TimeoutError("Discovery exceeded its run budget before starting")

    def expired(signum, frame):
        raise AgentDeadline()

    finish = None
    last_message = ""

    def capture_report(event):
        nonlocal finish, last_message
        if isinstance(event, ActionEvent) and isinstance(event.action, FinishAction):
            finish = event
        elif isinstance(event, MessageEvent) and event.source == "agent":
            last_message = "\n".join(
                part.text
                for part in event.llm_message.content
                if isinstance(part, TextContent)
            ).strip()

    readers[reader_id] = source.read
    signal.signal(signal.SIGALRM, expired)
    signal.alarm(math.ceil(seconds))
    conversation = None
    try:
        conversation = Conversation(
            agent=agent,
            workspace=str(workspace),
            visualizer=None,
            max_iteration_per_run=agent_settings.get("max_iterations", 40),
            secrets={"GH_TOKEN": token} if token else {},
            callbacks=[capture_report],
        )
        conversation.max_budget_per_run = budget.maximum_cost
        conversation.send_message(prompt)
        conversation.run()
        if conversation.state.execution_status.value.upper() != "FINISHED":
            raise ValueError("Discovery agent did not finish")
        if finish is not None:
            result = agent.tools_map["finish"].parse_last_response([finish])
            report = finish.action.message.strip()
            if result is not None and report:
                return result | {"run_report": report[:12000]}
        if last_message:
            return {"status": "partial", "run_report": last_message[:12000]}
        raise ValueError("Discovery agent did not report a run outcome")
    except AgentDeadline:
        raise TimeoutError("Discovery exceeded its run budget") from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        del readers[reader_id]
        if conversation is not None:
            try:
                cost = conversation.conversation_stats.get_combined_metrics().accumulated_cost
            except (AttributeError, RuntimeError, ValueError):
                cost = None
            budget.record(cost)
            conversation.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        type=Path,
        default=os.environ.get(
            "AUTOMATION_CONFIG_PATH",
            str(Path.home() / ".config/automation-improvement/config.json"),
        ),
    )
    parser.add_argument("--input", type=Path, help="Preview a frozen Laminar inventory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Review and preview with read-only GitHub access",
    )
    parser.add_argument("--since", help="Override the start of the analysis window")
    parser.add_argument("--until", help="Override the end of the analysis window")
    parser.add_argument("--limit", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    try:
        config = read_json(args.config)
        for option in ("input", "since", "until"):
            if value := getattr(args, option):
                config[option] = str(value)
        result = run(config, dry_run=args.dry_run, limit=args.limit)
        print(encode(result))
    except Exception as error:
        print(redact(str(error))[:600], file=sys.stderr)
        callback("FAILED")
        return 1
    success = result["status"] == "completed"
    callback("COMPLETED" if success else "FAILED")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
