import datetime as dt
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

from backlog import (
    IDENTITY,
    TOPIC,
    ensure_labels,
    identity,
    namespace,
    public_reason,
    publish,
)
from common import read_json, redact, replace_json, write_json
from epic import is_index, refresh as refresh_epic
from events import collect_events
from flow1 import definition_key, signal_definition
from github_io import (
    IMPROVEMENT_LABEL,
    command,
    github_pages,
    safe_work_link,
    work_item,
)
from laminar import Laminar
from repository_scope import permits, resolve
from signal_history import latest_events
from sources import github_auth
from topic_issue import TopicIssue
from tracked_work import comment
from triage import triage
from triage_agent import evidence_root
from workflow_runtime import main as workflow_main, run as run_workflow


def source_revision(config):
    checkout = Path(config["checkout"]).expanduser().resolve()
    repository = config["repository"]
    allowed_remotes = {
        f"https://github.com/{repository}",
        f"https://github.com/{repository}.git",
        f"git@github.com:{repository}.git",
    }
    if command(["git", "remote", "get-url", "origin"], checkout) not in allowed_remotes:
        raise ValueError("Source origin differs from the approved repository")
    branch = config.get("base_branch", "main")
    command(["git", "check-ref-format", "--branch", branch], checkout)
    if config.get("_source_revision"):
        revision = config["_source_revision"]
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("Invalid frozen source revision")
        return command(
            ["git", "rev-parse", "--verify", revision + "^{commit}"], checkout
        )
    reference = "refs/automation-improvement/base"
    command(
        ["git", "fetch", "origin", "+refs/heads/" + branch + ":" + reference], checkout
    )
    return command(["git", "rev-parse", reference], checkout)


def update_backlog(state, inventory, existing, history=None, *, dry_run=False):
    handled = set(state.setdefault("events", {}))
    for item in existing:
        if item["kind"] == "pull":
            handled.update(
                re.findall(
                    r"<!-- automation-improvement-event: ([0-9a-f-]{36}) -->",
                    item["body"],
                )
            )
    backlog = state.setdefault("backlog", {})
    definition = definition_key(inventory["flow1_signal"])
    records = [
        row
        for row in [*backlog.values(), *inventory.get("events", [])]
        if definition_key(row["definition"]) == definition
    ]
    runs = [row["run"] for row in records]
    runs.extend(inventory.get("latest_runs", []))
    latest = latest_events(definition, runs, history, dry_run=dry_run)
    for record in records:
        identifier = record["event"]["id"]
        if (
            identifier not in handled
            and latest[record["event"]["trace_id"]] == identifier
        ):
            backlog[identifier] = record
        else:
            backlog.pop(identifier, None)
    return [
        row
        for row in backlog.values()
        if definition_key(row["definition"]) == definition
    ]


def repository_catalog(config):
    configured = {
        config["repository"]: {
            "checkout": config["checkout"],
            "base_branch": config.get("base_branch", "main"),
        }
    }
    configured.update(config.get("repositories", {}))
    catalog = {}
    for repository, value in configured.items():
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid repository slug")
        source = {"repository": repository, "base_branch": "main"} | value
        source["checkout"] = str(Path(source["checkout"]).expanduser().resolve())
        try:
            source["revision"] = source_revision(source)
        except Exception as error:
            source["error"] = redact(str(error))[:1000]
        catalog[repository] = source
    return catalog


def existing_work(repository):
    rows = github_pages(f"repos/{repository}/issues?state=open&per_page=100")
    rows += github_pages(
        f"repos/{repository}/issues?state=closed&labels={IMPROVEMENT_LABEL}&per_page=100"
    )
    return [
        work_item(row, repository)
        for row in rows
        if not is_index(row.get("body") or "")
    ]


def discovery_repositories(config, repositories, state):
    if config.get("isolated_validation"):
        return []
    names = set(repositories)
    names.update(
        resource["repository"]
        for attempt in state.get("topic_weeks", {}).values()
        for resource in attempt.get("resources", [])
        if resource.get("repository")
    )
    for event in state.get("events", {}).values():
        for url in event.get("existing_work_urls", []):
            match = re.fullmatch(
                r"https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/[1-9][0-9]*",
                url,
            )
            if match:
                names.add(match[1])
    policy = resolve(config)
    return sorted(name for name in names if permits(policy, name))


def discover_work(config, repositories, state, scope):
    isolated = config.get("isolated_validation", False)
    names = (
        repositories
        if isolated
        else discovery_repositories(config, repositories, state)
    )
    work, errors = [], []
    for repository in names:
        try:
            if isolated:
                endpoint = (
                    f"repos/{repository}/issues?state=all&labels={TOPIC}&per_page=100"
                )
                rows = [work_item(row, repository) for row in github_pages(endpoint)]
                work.extend(item for item in rows if identity(item, scope))
            else:
                work.extend(
                    item
                    for item in existing_work(repository)
                    if not IDENTITY.search(item["body"]) or identity(item, scope)
                )
        except Exception as error:
            errors.append(
                {"repository": repository, "error": redact(str(error))[:1000]}
            )
    return work, errors


def discovery_options(config, output, limit):
    population_limit = config.get("population_limit", 10000)
    if type(population_limit) is not int or not 1 <= population_limit <= 10000:
        raise ValueError("population_limit must be an integer from 1 to 10000")
    return SimpleNamespace(
        project_id=str(uuid.UUID(config["project_id"])),
        signal_id=str(uuid.UUID(config["signal_id"])),
        app_url=config.get("app_url", "https://laminar.app.all-hands.dev"),
        model=config.get("triage_model", "openai/gpt-6-luna"),
        population_limit=population_limit,
        max_response_bytes=8_000_000,
        since=config.get("since"),
        until=config.get("until"),
        limit=limit,
        output=output,
    )


def render_plan(plan, repository, pending_count):
    lines, visibility = [], {}
    for update in plan["updates"]:
        topic = update["topic"]
        text = f"- **P{topic['priority']}** {topic['title']}"
        url = update.get("issue_url")
        if url and safe_work_link(repository, url, visibility):
            text = f"- **P{topic['priority']}** [{topic['title']}]({url})"
        for receipt in update.get("comments", []):
            if safe_work_link(repository, receipt["url"], visibility):
                text += f" · [Recurrence]({receipt['url']})"
        status = {
            "topic_created": "Investigation issue published",
            "topic_updated": "New evidence added to existing topic",
            "recurrence_recorded": "New evidence recorded on existing work",
            "publication_pending": "Publication pending",
            "superseded": "Finding superseded before publication",
        }[update["status"]]
        lines.append(f"{text} — {status}. {public_reason(topic['reason'])}")
    if not lines:
        lines.append("No investigation topics were selected.")
    return "\n".join(lines) + f"\n\nFindings still pending: {pending_count}."


def reconcile(config, plan, state, state_path, scope, eligible, labels):
    repository = config["repository"]
    output = Path(plan["output"])
    context = plan["context"]
    issue = TopicIssue.ensure_brief(
        repository,
        output / "summary",
        Path(context["triage_evidence_dir"]),
        plan["brief_body"],
        f"Automation improvement triage: {plan['week']}",
    )
    weekly = issue.context()
    context["triage_issue"] = {"url": weekly["url"]}
    state.setdefault("latest_summary", {})[scope] = weekly["url"]
    records = read_json(Path(context["records_path"]), 32_000_000)
    targets = {target["url"]: target for target in plan["targets"]}
    policy = resolve(config)
    for update in plan["updates"]:
        if update["status"] not in ("planned", "publication_pending"):
            continue
        topic = update["topic"]
        identifiers = topic["representative_event_ids"]
        if any(identifier not in eligible for identifier in identifiers):
            update["status"] = "superseded"
            update.pop("error", None)
            continue
        try:
            matches = [targets[url] for url in update["existing_work_urls"]]
            managed = [item for item in matches if identity(item, scope)]
            if len(managed) > 1:
                raise ValueError("Multiple topic issues match this finding")
            if not matches or managed:
                update["issue_url"] = publish(
                    config,
                    context,
                    topic,
                    managed[0] if managed else None,
                    output / "topics" / topic["id"],
                    labels,
                )
            if matches:
                update["comments"] = comment(
                    topic,
                    matches,
                    records,
                    issue,
                    output / "recurrences",
                    policy,
                    scope,
                )
            update["status"] = (
                "topic_updated"
                if managed
                else "recurrence_recorded"
                if matches
                else "topic_created"
            )
            update.pop("error", None)
            links = set(update["existing_work_urls"])
            if update.get("issue_url"):
                links.add(update["issue_url"])
            for identifier in identifiers:
                state["events"][identifier] = {
                    "topic_id": topic["id"],
                    "existing_work_urls": sorted(links),
                    "comments": update.get("comments", []),
                }
                state["backlog"].pop(identifier, None)
        except Exception as error:
            update.update(status="publication_pending", error=redact(str(error))[:1000])
        replace_json(state_path, state)
    issue.update_block(
        "triage-plan", render_plan(plan, repository, len(state["backlog"]))
    )
    return all(update["status"] != "publication_pending" for update in plan["updates"])


def run_locked(config, state_dir, *, dry_run, limit, budget):
    now = dt.datetime.now(dt.UTC)
    year, week, _ = now.isocalendar()
    week = f"{year}-W{week:02d}"
    output = (
        state_dir
        / "runs"
        / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
    )
    output.mkdir(parents=True, mode=0o700)
    state_path = state_dir / "state.json"
    state = read_json(state_path, 32_000_000) if state_path.exists() else {"events": {}}
    scope = namespace(config, state_dir)
    pending = state.setdefault("pending_publication", {})
    plan = pending.get(scope) if not dry_run else None

    github_auth(config)
    repositories = repository_catalog(config)
    existing, discovery_errors = discover_work(config, repositories, state, scope)
    args = discovery_options(config, output / "triage", limit)
    inventory = (
        read_json(Path(config["input"]), 32_000_000)
        if config.get("input")
        else collect_events(Laminar(args))
    )
    inventory = redact(inventory)
    definition = signal_definition(inventory["flow1_signal"], args.project_id)
    if definition["id"] != args.signal_id:
        raise ValueError("Frozen inventory belongs to a different Signal")
    inventory_path = output / "collection" / "input.json"
    write_json(inventory_path, inventory)
    records = update_backlog(
        state,
        inventory,
        existing,
        state_dir / "signal-history.sqlite3",
        dry_run=dry_run,
    )
    if not dry_run:
        replace_json(state_path, state)
    summary = {
        "week": week,
        "output": str(output),
        "status": "no_unhandled_findings",
        "collection_errors": inventory.get("collection_errors", []),
        "attribution_warnings": inventory.get("attribution_warnings", []),
        "discovery_errors": discovery_errors,
        "topics": [],
    }
    if discovery_errors:
        summary["status"] = "discovery_incomplete"
    else:
        if plan is None and records:
            isolated = config.get("isolated_validation", False)
            args.output.mkdir(mode=0o700)
            vars(args).update(
                repository=config["repository"],
                checkout=config["checkout"],
                repositories=repositories,
                state_dir=str(state_dir),
                triage_week=week,
                run_id=output.name,
                inventory_path=str(inventory_path),
                triage_agent_profile=config.get("triage_agent_profile"),
                triage_agent_config=config.get("triage_agent", {}),
                isolated_validation=isolated,
                topic_namespace=scope if isolated else "shared",
                work_scope=resolve(config),
                budget=budget,
            )
            previous = [
                value["topic"]
                | {"status": value["status"], "resources": value.get("resources", [])}
                for value in state.get("topic_weeks", {}).values()
                if not isolated
            ]
            plan = triage(args, records, existing, previous)
            if not dry_run:
                records_path = output / "signal-records.json"
                write_json(records_path, redact(records))
                plan.update(
                    week=week,
                    output=str(output),
                    context={
                        "state_dir": str(state_dir),
                        "inventory_path": str(inventory_path),
                        "records_path": str(records_path),
                        "triage_evidence_dir": str(evidence_root(args)),
                    },
                )
                pending[scope] = plan
                replace_json(state_path, state)

        if dry_run:
            summary.update(status="preview", topics=plan["updates"] if plan else [])
        else:
            try:
                labels = ensure_labels(
                    config["repository"], topics=bool(plan and plan["updates"])
                )
                if plan:
                    summary["topics"] = plan["updates"]
                    eligible = {record["event"]["id"] for record in records}
                    complete = reconcile(
                        config, plan, state, state_path, scope, eligible, labels
                    )
                    summary["status"] = "published" if complete else "triage_incomplete"
                    if complete:
                        pending.pop(scope)
                        replace_json(state_path, state)
                recent = {
                    url
                    for update in summary["topics"]
                    if update["status"]
                    in ("topic_created", "topic_updated", "recurrence_recorded")
                    for url in [update.get("issue_url"), *update["existing_work_urls"]]
                    if url
                }
                summary["epic"] = refresh_epic(
                    config,
                    state_dir,
                    state,
                    output / "epic",
                    state.get("latest_summary", {}).get(scope),
                    recent=recent,
                )
                if summary["epic"]["status"] != "refreshed":
                    summary["status"] = "triage_incomplete"
            except Exception as error:
                summary.update(
                    status="triage_incomplete",
                    publication_error=redact(str(error))[:1000],
                )

    if summary["collection_errors"] and summary["status"] in (
        "published",
        "no_unhandled_findings",
    ):
        summary["status"] = "collection_incomplete"
    summary.update(pending_events=len(state["backlog"]), budget=budget.snapshot())
    write_json(output / "triage-report.json", redact(summary))
    return summary


def run(config, *, dry_run=False, limit=3):
    return run_workflow(config, run_locked, dry_run=dry_run, limit=limit)


if __name__ == "__main__":
    workflow_main(run)
