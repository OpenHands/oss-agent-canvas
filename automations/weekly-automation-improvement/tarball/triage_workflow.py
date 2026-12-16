import argparse
import datetime as dt
import hashlib
import math
import os
import re
import sys
import time
from pathlib import Path
from urllib.request import Request, build_opener

from agent_runtime import github_token, load_credentials, run_agent
from common import NoRedirect, encode, read_json, redact, register_secret
from finding_source import LaminarFindingSource
from github_report import GitHub, ReportError, WeeklyReport

REPOSITORY = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"


def settings_for(config, source, preview, limit):
    repository = config["repository"]
    repos = config.get("repositories", [])
    search = config.get("search_repositories", [])
    if not isinstance(repos, (dict, list)) or not isinstance(search, list):
        raise ValueError("Repositories must list GitHub destinations")
    if any(
        not isinstance(repo, str) or not re.fullmatch(REPOSITORY, repo)
        for repo in [repository, *repos, *search]
    ):
        raise ValueError("Use owner/repository names for GitHub destinations")
    writable = list(dict.fromkeys([repository, *repos]))
    searchable = list(dict.fromkeys([*writable, *search]))
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("Choose one to three representatives per topic")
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
    namespace = config.get(
        "summary_namespace",
        "validation" if config.get("isolated_validation") else "default",
    )
    if not isinstance(namespace, str) or not re.fullmatch(r"[\w.-]{1,60}", namespace):
        raise ValueError("Invalid summary namespace")
    scope = hashlib.sha256(
        encode([source.key, repository.casefold(), namespace]).encode()
    ).hexdigest()[:20]
    year, week, _ = dt.datetime.now(dt.UTC).isocalendar()
    return {
        "repository": repository,
        "repositories": writable,
        "search_repositories": [repo for repo in searchable if repo not in writable],
        "scope": scope,
        "week": f"{year}-W{week:02d}",
        "max_representatives_per_topic": limit,
        "maintain_epic": config.get("maintain_epic", True),
        "isolated_validation": config.get("isolated_validation", False),
        "preview": preview,
    }


def positive_number(name, value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return value


def run(config, *, dry_run=False, limit=3, source=None):
    started = time.monotonic()
    preview = dry_run or bool(config.get("input"))
    credentials = load_credentials(config)
    source = source if source is not None else LaminarFindingSource(config, credentials)
    settings = settings_for(config, source, preview, limit)
    cost = positive_number(
        "max_inference_cost_usd", config.get("max_inference_cost_usd", 15)
    )
    seconds = positive_number("max_run_seconds", config.get("max_run_seconds", 10800))
    snapshot = source.collect()
    result = {"status": "completed", "run_report": "No eligible findings collected."}
    report = None
    if snapshot["health"]["status"] == "incomplete":
        result = {
            "status": "blocked",
            "run_report": "Signal attempts had no completions.",
        }
    else:
        read_token = os.environ.get("GH_READ_TOKEN")
        register_secret(read_token)
        token = read_token if preview else github_token(config)
        settings["github_token_available"] = bool(token)
        settings["github_read_token_available"] = bool(read_token)
        if snapshot["findings"]:
            agent_seconds = positive_number(
                "triage_agent.max_run_seconds",
                config.get("triage_agent", {}).get("max_run_seconds", 600),
            )
            remaining = min(agent_seconds, seconds - (time.monotonic() - started))
            if remaining <= 0:
                raise TimeoutError("Discovery exceeded its run budget before starting")
            result = run_agent(
                config,
                credentials,
                source,
                settings,
                snapshot,
                token,
                read_token,
                remaining,
                cost,
            )
        if not preview and result["status"] != "blocked":
            try:
                report = WeeklyReport(GitHub(token), settings).publish(snapshot, result)
            except ReportError as error:
                result["status"] = "partial"
                result["publication_error"] = str(error)
        if snapshot["collection_errors"] and result["status"] == "completed":
            result["status"] = "partial"
    reported_cost = result.pop("reported_inference_cost_usd", None)
    return redact(
        result
        | {
            "source_health": snapshot["health"],
            "finding_count": snapshot["finding_count"],
            "weekly_report": report,
            "preview": preview,
            "budget": {
                "max_inference_cost_usd": cost,
                "reported_inference_cost_usd": reported_cost,
                "max_run_seconds": seconds,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            },
        }
    )


def callback(status):
    if url := os.environ.get("AUTOMATION_CALLBACK_URL"):
        request = Request(
            url,
            data=encode(
                {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID")}
            ).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer "
                + os.environ.get("AUTOMATION_CALLBACK_API_KEY", ""),
            },
        )
        try:
            build_opener(NoRedirect()).open(request, timeout=10).close()
        except OSError:
            print("Completion callback failed", file=sys.stderr)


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
        "--dry-run", action="store_true", help="Review with read-only GitHub access"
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
