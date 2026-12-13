import datetime as dt
import hashlib
import json
from pathlib import Path

from common import encode, read_artifact, redact, write_artifact, write_json
from discovery_contracts import FindingSource, NeedsAttention, WorkDestination
from discovery_store import DAY, DiscoveryStore
from triage import prepare, validate
from triage_agent import rank


def run_discovery(
    config,
    state_dir,
    output,
    source: FindingSource,
    destination: WorkDestination,
    credentials,
    budget,
    *,
    dry_run=False,
    limit=3,
    retry=None,
    ranker=rank,
    now=None,
):
    identity = hashlib.sha256(
        encode([source.key, destination.key]).encode()
    ).hexdigest()[:20]
    store = DiscoveryStore(
        state_dir / f"discovery-{identity}.sqlite3", dry_run=dry_run, now=now
    )
    try:
        return _run(
            config,
            state_dir,
            output,
            source,
            destination,
            credentials,
            budget,
            store,
            dry_run=dry_run,
            limit=limit,
            retry=retry,
            ranker=ranker,
        )
    finally:
        store.close()


def _run(
    config,
    state_dir,
    output,
    source,
    destination,
    credentials,
    budget,
    store,
    *,
    dry_run,
    limit,
    retry,
    ranker,
):
    try:
        collected = source.collect()
    except Exception as error:
        report = {
            "status": "collection_incomplete",
            "output": str(output),
            "source_health": {"status": "incomplete"},
            "collection_errors": [{"error": redact(str(error))[:600]}],
            "errors": {},
            "topics": [],
            "dispositions": [],
            "budget": budget.snapshot(),
        }
        write_json(output / "triage-report.json", report)
        return report
    if hasattr(source, "legacy_finding"):
        store.migrate(state_dir / "state.json", source.legacy_finding)
    if retry and not dry_run:
        store.reopen(retry)
    store.ingest(collected["findings"])
    active = store.active()
    current = source.current(active, state_dir, dry_run=dry_run)
    store.supersede(item["id"] for item in active if item["id"] not in current)
    report = {
        "status": "no_unhandled_findings",
        "output": str(output),
        "topics": [],
        "dispositions": [],
        "source_health": collected["health"],
        "collection_errors": collected.get("collection_errors", []),
        "attribution_warnings": collected.get("attribution_warnings", []),
        "errors": {},
    }
    changed, attempted = set(), set()
    if not dry_run:
        changed.update(
            publish_due(config, store, destination, current, report, attempted)
        )
    candidates = store.ready(config.get("finding_batch_size", 60), source.in_batch)
    if candidates:
        try:
            catalog = destination.discover()
            context, findings, work = prepare(candidates, catalog, store.recent())
            result = ranker(
                config,
                credentials,
                context,
                findings,
                work,
                source,
                destination,
                output / "ranking",
                limit,
                budget,
            )
            batch_id = output.name
            decisions, dispositions = validate(result, findings, work, limit, batch_id)
            report["dispositions"] = dispositions
            report["status"] = (
                "preview" if dry_run else ("published" if decisions else "no_action")
            )
            if dry_run:
                report["topics"] = decisions
            else:
                year, week, _ = dt.datetime.fromtimestamp(
                    store.now, dt.UTC
                ).isocalendar()
                evidence_root = state_dir / "discovery-evidence"
                batch = {
                    "id": batch_id,
                    "week": f"{year}-W{week:02d}",
                    "finding_count": len(candidates),
                    "context": archive_batch(
                        state_dir, evidence_root, context, candidates
                    )
                    if decisions
                    else {},
                }
                store.save_plan(batch, decisions, dispositions)
                if decisions:
                    changed.add(batch_id)
                    update_summaries(config, store, destination, {batch_id}, report)
                    changed.update(
                        publish_due(
                            config, store, destination, current, report, attempted
                        )
                    )
        except Exception as error:
            report["status"] = "discovery_incomplete"
            report["errors"]["ranking"] = redact(str(error))[:600]
    if dry_run:
        report.setdefault("preview_count", len(candidates))
        if not candidates:
            report["status"] = "preview"
    else:
        refresh = update_summaries(config, store, destination, changed, report)
        last_refresh = store.get("index")
        period = config.get("index_refresh_seconds", DAY)
        latest = store.latest_summary()
        recent = store.linked()
        if (latest or recent) and (
            changed
            or refresh
            or not last_refresh
            or store.now - last_refresh["at"] >= period
        ):
            try:
                epic = destination.refresh_index(recent, latest)
                store.put("index", {"at": store.now, "receipt": epic})
                report["epic"] = epic
            except Exception as error:
                store.put("index", None)
                report["errors"]["index"] = redact(str(error))[:600]
        if report["status"] != "discovery_incomplete":
            if report["errors"] or any(
                item["status"] in ("pending", "needs_attention")
                for item in report["topics"]
            ):
                report["status"] = "triage_incomplete"
            elif report["topics"] and report["status"] == "no_unhandled_findings":
                report["status"] = "published"
    if (
        report["collection_errors"] or collected["health"]["status"] == "incomplete"
    ) and report["status"] in (
        "published",
        "no_action",
        "no_unhandled_findings",
        "preview",
    ):
        report["status"] = "collection_incomplete"
    report["publication_attention"] = store.attention()
    report["finding_counts"] = counts = store.counts()
    report["pending_events"] = sum(
        counts.get(status, 0) for status in ("ready", "queued", "deferred")
    )
    report["budget"] = budget.snapshot()
    write_json(output / "triage-report.json", report)
    return report


def archive_batch(state_dir, root, context, candidates):
    findings = {
        item["id"]: write_artifact(root, "finding.json", item)["reference"]
        for item in candidates
    }
    manifest = write_artifact(root, "findings.json", findings)["reference"]
    preparation = write_artifact(root, "preparation.json", context)["reference"]
    return {
        "state_dir": str(state_dir),
        "records_path": str(root / manifest),
        "triage_evidence_dir": str(root),
        "preparation": preparation,
    }


def verify_evidence(context, finding_ids):
    path = Path(context["records_path"])
    try:
        records = json.loads(read_artifact(path.parent, path.name))
        for identifier in finding_ids:
            read_artifact(path.parent, records[identifier])
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise NeedsAttention(
            "Private publication evidence is unavailable or modified"
        ) from error


def publish_due(config, store, destination, current, report, attempted):
    changed = set()
    due = [
        decision for decision in store.due() if decision["topic"]["id"] not in attempted
    ]
    if not due:
        return changed
    batches = {
        batch["id"]: batch
        for batch in store.batches(changed={row["batch"] for row in due})
    }
    retry_delay = config.get("publication_retry_seconds", 3600)
    maximum = config.get("publication_attempts", 3)
    for decision in due:
        topic = decision["topic"]
        attempted.add(topic["id"])
        batch = batches[decision["batch"]]
        context = batch["context"] | {"triage_issue": batch["summary"]}
        status, error = "published", None
        if set(topic["finding_ids"]) - current:
            store.supersede(set(topic["finding_ids"]) - current)
            if decision["ever_attempted"]:
                status = "needs_attention"
                error = "Evidence was superseded after a publication attempt. Reconcile any existing writes before reassigning findings."
            else:
                status = "superseded"
                store.release(decision)
        else:
            store.start_attempt(decision)
            try:
                verify_evidence(context, topic["finding_ids"])
                for effect in destination.effects(topic):
                    if effect not in decision["receipts"]:
                        receipt = destination.publish(effect, topic, context)
                        store.record_effect(decision, effect, receipt)
            except Exception as exc:
                error = redact(str(exc))[:600]
                status = (
                    "needs_attention"
                    if isinstance(exc, NeedsAttention)
                    or decision["attempts"] >= maximum
                    or store.now - decision["created"] >= 14 * DAY
                    else "pending"
                )
        store.record_attempt(
            decision,
            status,
            delay=retry_delay * 2 ** max(0, decision["attempts"] - 1),
            error=error,
        )
        report["topics"].append(decision)
        changed.add(decision["batch"])
    return changed


def update_summaries(config, store, destination, changed, report):
    refreshed = False
    for batch in store.batches(changed=changed):
        if f"summary:{batch['id']}" in report["errors"]:
            continue
        if batch["summary_attempted"] and store.now - batch[
            "summary_attempted"
        ] < config.get("publication_retry_seconds", 3600):
            continue
        decisions = list(store.decisions("batch=?", (batch["id"],)))
        fingerprint = hashlib.sha256(
            encode([(row["status"], row["receipts"]) for row in decisions]).encode()
        ).hexdigest()
        if batch["summarized"] == fingerprint:
            continue
        try:
            receipt = destination.summarize(
                batch,
                decisions,
                lambda receipt, batch=batch: store.update_summary(batch, receipt),
            )
            store.update_summary(batch, receipt, fingerprint=fingerprint)
            refreshed = True
        except Exception as error:
            store.update_summary(batch, failed=True)
            report["errors"][f"summary:{batch['id']}"] = redact(str(error))[:600]
    return refreshed
