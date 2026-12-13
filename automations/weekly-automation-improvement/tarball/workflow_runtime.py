import argparse
import fcntl
import os
import re
import sys
from pathlib import Path

from budget import RunBudget
from common import encode, read_json, redact, register_secret
from repository_scope import resolve


def load_environment(config):
    names = ("LMNR_PROJECT_API_KEY", "LITELLM_API_KEY", "LLM_API_KEY")
    credentials = {name: os.environ[name] for name in names if name in os.environ}
    if config.get("credentials_file"):
        path = Path(config["credentials_file"]).expanduser()
        if path.stat().st_mode & 0o077:
            raise ValueError("Credentials file must be owner-only")
        values = read_json(path)
        credentials.update({name: values[name] for name in names if name in values})
    if any(not isinstance(value, str) for value in credentials.values()):
        raise ValueError("Credential values must be strings")
    for value in credentials.values():
        register_secret(value)
    return credentials


def run(config, run_locked, *, dry_run=False, limit=3, retry=None):
    if type(config.get("isolated_validation", False)) is not bool:
        raise ValueError("isolated_validation must be a boolean")
    profile = config.get("triage_agent_profile")
    if profile is not None and (
        not isinstance(profile, str) or not re.fullmatch(r"[\w.-]+", profile)
    ):
        raise ValueError(
            "triage_agent_profile must be a saved OpenHands profile name or null"
        )
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("Select one to three representatives per topic")
    resolve(config)
    if retry is not None and (dry_run or not re.fullmatch(r"[a-f0-9]{20}", retry)):
        raise ValueError("A retry needs a decision ID and publication mode")
    for name, low, high in (
        ("finding_batch_size", 1, 200),
        ("publication_attempts", 1, 8),
        ("publication_retry_seconds", 0, 7 * 86400),
        ("index_refresh_seconds", 3600, 7 * 86400),
    ):
        value = config.get(name, low)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} must be an integer from {low} to {high}")
    budget = RunBudget(config)
    credentials = load_environment(config)
    state_dir = Path(config["state_dir"]).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(state_dir / "weekly.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "skipped_overlap"}
        return run_locked(
            config,
            state_dir,
            dry_run=dry_run,
            limit=limit,
            budget=budget,
            credentials=credentials,
            retry=retry,
        )
    finally:
        os.close(lock)


def callback(status):
    import urllib.request

    url = os.environ.get("AUTOMATION_CALLBACK_URL")
    if url:
        request = urllib.request.Request(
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
            urllib.request.urlopen(request, timeout=10).close()
        except OSError:
            print("Completion callback failed", file=sys.stderr)


def main(run):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(
            os.environ.get(
                "AUTOMATION_CONFIG_PATH",
                str(Path.home() / ".config/automation-improvement/config.json"),
            )
        ),
    )
    parser.add_argument(
        "--input", type=Path, help="Load a frozen Laminar inventory before analysis"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Rank findings and write a private preview",
    )
    parser.add_argument("--limit", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument(
        "--retry-decision",
        help="Resume a publication decision listed as needs_attention",
    )
    args = parser.parse_args()

    try:
        config = read_json(args.config)
        if args.input:
            config["input"] = str(args.input.resolve())
        result = run(
            config, dry_run=args.dry_run, limit=args.limit, retry=args.retry_decision
        )
        print(encode(redact(result)))
        if result["status"] in (
            "collection_incomplete",
            "discovery_incomplete",
            "triage_incomplete",
        ):
            raise ValueError("Discovery incomplete; inspect triage-report.json")
    except Exception:
        callback("FAILED")
        raise
    callback("COMPLETED")
