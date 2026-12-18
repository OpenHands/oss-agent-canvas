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

from agent_runtime import load_credentials, run_agent
from common import NoRedirect, PublicationError, encode, read_json, redact
from finding_source import LaminarFindingSource
from github_destination import GitHubDestination


def settings_for(config, source, destination, preview, limit):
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
    isolated = config.get("isolated_validation", False)
    if type(isolated) is not bool:
        raise ValueError("isolated_validation must be a boolean")
    namespace = config.get(
        "summary_namespace",
        "validation" if isolated else "default",
    )
    if not isinstance(namespace, str) or not re.fullmatch(r"[\w.-]{1,60}", namespace):
        raise ValueError("Invalid summary namespace")
    scope = hashlib.sha256(
        encode([source.key, destination.key, namespace]).encode()
    ).hexdigest()[:20]
    year, week, _ = dt.datetime.now(dt.UTC).isocalendar()
    return {
        "scope": scope,
        "week": f"{year}-W{week:02d}",
        "max_representatives_per_topic": limit,
        "isolated_validation": isolated,
        "preview": preview,
    }


def positive_number(name, value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return value


def run(
    config, *, dry_run=False, limit=None, source=None, planner=None, destination=None
):
    started = time.monotonic()
    configured_preview = config.get("dry_run", False)
    if type(configured_preview) is not bool:
        raise ValueError("dry_run must be a boolean")
    preview = dry_run or configured_preview or bool(config.get("input"))
    if limit is None:
        limit = config.get("max_representatives_per_topic", 3)
    credentials = load_credentials(config)
    source = source if source is not None else LaminarFindingSource(config, credentials)
    destination = destination if destination is not None else GitHubDestination(config)
    planner = planner if planner is not None else run_agent
    settings = settings_for(config, source, destination, preview, limit)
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
            "run_report": "The finding source reported no completed analysis.",
        }
    else:
        destination.prepare(preview)
        if snapshot["findings"]:
            agent_seconds = positive_number(
                "triage_agent.max_run_seconds",
                config.get("triage_agent", {}).get("max_run_seconds", 600),
            )
            remaining = min(agent_seconds, seconds - (time.monotonic() - started))
            if remaining <= 0:
                raise TimeoutError("Discovery exceeded its run budget before starting")
            result = planner(
                config,
                credentials,
                source,
                destination,
                settings,
                snapshot,
                remaining,
                cost,
            )
        if not preview and result["status"] != "blocked":
            try:
                report = destination.publish(settings, snapshot, result)
            except PublicationError as error:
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
    config_path = os.environ.get("AUTOMATION_CONFIG_PATH")
    parser.add_argument(
        "--config",
        type=Path,
        default=config_path,
        required=not config_path,
        help="Workflow JSON (defaults to the Canvas-provided config)",
    )
    parser.add_argument("--input", type=Path, help="Preview a frozen Laminar inventory")
    parser.add_argument(
        "--dry-run", action="store_true", help="Review with read-only GitHub access"
    )
    parser.add_argument("--since", help="Override the start of the analysis window")
    parser.add_argument("--until", help="Override the end of the analysis window")
    parser.add_argument("--limit", type=int, choices=(1, 2, 3))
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
