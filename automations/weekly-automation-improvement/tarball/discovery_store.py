import json
import os
import sqlite3
import time

from common import encode, read_json, redact

DAY = 86400


class DiscoveryStore:
    def __init__(self, path, *, dry_run=False, now=None):
        self.now = time.time() if now is None else now
        if not dry_run:
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(":memory:" if dry_run else path)
        self.db.row_factory = sqlite3.Row
        if dry_run and path.exists():
            from contextlib import closing

            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as original:
                original.backup(self.db)
        if not dry_run and path.stat().st_mode & 0o077:
            self.db.close()
            raise ValueError("Discovery state must be owner-only")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS findings (
                id TEXT PRIMARY KEY, payload TEXT, cohort TEXT, first_seen REAL NOT NULL,
                status TEXT NOT NULL, reason TEXT, next_at REAL, decision TEXT, defer_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS finding_queue ON findings(status, next_at, first_seen);
            CREATE TABLE IF NOT EXISTS batches (
                id TEXT PRIMARY KEY, created REAL NOT NULL, document TEXT NOT NULL,
                summary TEXT, summarized TEXT, summary_attempted REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS decisions (
                id TEXT PRIMARY KEY, batch TEXT NOT NULL, position INTEGER NOT NULL,
                created REAL NOT NULL, document TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
                receipts TEXT NOT NULL DEFAULT '{}', error TEXT, ever_attempted INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS decision_queue ON decisions(status, next_at, created);
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)

    def close(self):
        self.db.close()

    def get(self, key, default=None):
        row = self.db.execute(
            "SELECT value FROM metadata WHERE key=?", (key,)
        ).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?, ?)", (key, encode(value))
            )

    def migrate(self, path, convert):
        if self.get("legacy_imported") or not path.exists():
            return
        previous = read_json(path, 32_000_000)
        if previous.get("pending_publication"):
            raise ValueError(
                "Reconcile pending publication with the previous workflow before upgrading this state directory"
            )
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO findings(id, status, first_seen) VALUES (?, 'handled', ?)",
                ((identifier, self.now) for identifier in previous.get("events", {})),
            )
            findings = [
                item
                for record in previous.get("backlog", {}).values()
                if (item := convert(record)) is not None
            ]
            self.ingest(findings)
            self.put("legacy_imported", True)

    def ingest(self, findings):
        with self.db:
            new_groups = set()
            for item in findings:
                created = self.db.execute(
                    "INSERT OR IGNORE INTO findings(id, payload, cohort, first_seen, status) VALUES (?, ?, ?, ?, 'ready')",
                    (item["id"], encode(item), item["group"], self.now),
                ).rowcount
                if created:
                    new_groups.add(item["group"])
            self.db.executemany(
                "UPDATE findings SET status='ready', next_at=NULL WHERE status='deferred' AND next_at IS NULL AND cohort=?",
                [(group,) for group in new_groups],
            )
            self.db.execute(
                "UPDATE findings SET status='expired', payload=NULL WHERE status IN ('ready', 'deferred') AND first_seen < ?",
                (self.now - 45 * DAY,),
            )
            self.db.execute(
                "UPDATE findings SET status='ready', next_at=NULL WHERE status='deferred' AND next_at <= ?",
                (self.now,),
            )

    def active(self):
        return [
            json.loads(row["payload"])
            for row in self.db.execute(
                "SELECT payload FROM findings WHERE status IN ('ready', 'deferred', 'queued') ORDER BY first_seen, id"
            )
        ]

    def ready(self, limit, includes):
        rows = self.db.execute(
            "SELECT payload FROM findings WHERE status='ready' ORDER BY first_seen, id"
        )
        findings = []
        for row in rows:
            item = json.loads(row["payload"])
            if includes(item):
                findings.append(item)
                if len(findings) == limit:
                    break
        return findings

    def supersede(self, ids):
        with self.db:
            self.db.executemany(
                """UPDATE findings SET status='superseded', payload=NULL
                   WHERE id=? AND status IN ('ready', 'deferred', 'queued')""",
                [(identifier,) for identifier in ids],
            )

    def save_plan(self, batch, decisions, dispositions):
        with self.db:
            if decisions:
                self.db.execute(
                    "INSERT INTO batches(id, created, document) VALUES (?, ?, ?)",
                    (batch["id"], self.now, encode(batch)),
                )
            for position, decision in enumerate(decisions):
                self.db.execute(
                    "INSERT INTO decisions(id, batch, position, created, document, status) VALUES (?, ?, ?, ?, ?, 'pending')",
                    (decision["id"], batch["id"], position, self.now, encode(decision)),
                )
                self.db.executemany(
                    "UPDATE findings SET status='queued', decision=? WHERE id=? AND status='ready'",
                    [
                        (decision["id"], identifier)
                        for identifier in decision["finding_ids"]
                    ],
                )
            for disposition in dispositions:
                reason = redact(disposition["reason"])
                for identifier in disposition["finding_ids"]:
                    if disposition["status"] == "declined":
                        self.db.execute(
                            "UPDATE findings SET status='declined', reason=?, payload=NULL WHERE id=?",
                            (reason, identifier),
                        )
                    else:
                        wake = (
                            self.now + 7 * DAY
                            if disposition["reconsider"] == "next_week"
                            else None
                        )
                        self.db.execute(
                            """UPDATE findings SET status='deferred', reason=?,
                               next_at=CASE WHEN defer_count=0 THEN ? ELSE NULL END,
                               defer_count=defer_count+1 WHERE id=?""",
                            (reason, wake, identifier),
                        )

    def decisions(self, where="1", params=()):
        for row in self.db.execute(
            f"SELECT * FROM decisions WHERE {where} ORDER BY created, position", params
        ).fetchall():
            yield {
                "topic": json.loads(row["document"]),
                "batch": row["batch"],
                "status": row["status"],
                "receipts": json.loads(row["receipts"]),
                "error": row["error"],
                "attempts": row["attempts"],
                "ever_attempted": bool(row["ever_attempted"]),
                "created": row["created"],
            }

    def due(self):
        return self.decisions("status='pending' AND next_at <= ?", (self.now,))

    def reopen(self, identifier):
        with self.db:
            changed = self.db.execute(
                "UPDATE decisions SET status='pending', attempts=0, next_at=0, created=? WHERE id=? AND status='needs_attention'",
                (self.now, identifier),
            ).rowcount
            if not changed:
                raise ValueError("Decision is not awaiting attention in this scope")
            self.db.execute(
                "UPDATE findings SET status='queued' WHERE decision=? AND status='needs_attention'",
                (identifier,),
            )

    def record_effect(self, decision, effect, receipt):
        decision["receipts"][effect] = receipt
        with self.db:
            self.db.execute(
                "UPDATE decisions SET receipts=? WHERE id=?",
                (encode(decision["receipts"]), decision["topic"]["id"]),
            )

    def start_attempt(self, decision):
        decision["attempts"] += 1
        decision["ever_attempted"] = True
        with self.db:
            self.db.execute(
                "UPDATE decisions SET attempts=?, ever_attempted=1 WHERE id=?",
                (decision["attempts"], decision["topic"]["id"]),
            )

    def release(self, decision):
        with self.db:
            self.db.execute(
                "UPDATE findings SET status='ready', decision=NULL WHERE decision=? AND status='queued'",
                (decision["topic"]["id"],),
            )

    def record_attempt(self, decision, status, *, delay=0, error=None):
        key = decision["topic"]["id"]
        decision.update(status=status, error=error)
        with self.db:
            self.db.execute(
                "UPDATE decisions SET status=?, attempts=?, next_at=?, error=? WHERE id=?",
                (status, decision["attempts"], self.now + delay, error, key),
            )
            if status in ("published", "needs_attention"):
                self.db.execute(
                    """UPDATE findings SET status=?, payload=CASE WHEN ?='handled' THEN NULL ELSE payload END
                       WHERE decision=? AND status='queued'""",
                    (
                        "handled" if status == "published" else status,
                        "handled" if status == "published" else status,
                        key,
                    ),
                )

    def batches(self, *, changed=None):
        if changed is None:
            rows = self.db.execute("SELECT * FROM batches ORDER BY created").fetchall()
        else:
            keys = sorted(changed)
            placeholders = ",".join("?" for _ in keys)
            rows = self.db.execute(
                f"SELECT * FROM batches WHERE summarized IS NULL OR id IN ({placeholders}) ORDER BY created",
                keys,
            ).fetchall()
        for row in rows:
            document = json.loads(row["document"])
            document["summary"] = json.loads(row["summary"]) if row["summary"] else None
            yield document | {
                "summarized": row["summarized"],
                "summary_attempted": row["summary_attempted"],
            }

    def update_summary(self, batch, receipt=None, *, fingerprint=None, failed=False):
        with self.db:
            if receipt is not None:
                batch["summary"] = receipt
            self.db.execute(
                "UPDATE batches SET summary=?, summarized=?, summary_attempted=? WHERE id=?",
                (
                    encode(batch["summary"]) if batch["summary"] is not None else None,
                    fingerprint if not failed else None,
                    self.now if failed else 0,
                    batch["id"],
                ),
            )

    def latest_summary(self):
        row = self.db.execute(
            "SELECT summary FROM batches WHERE summary IS NOT NULL ORDER BY created DESC LIMIT 1"
        ).fetchone()
        return json.loads(row["summary"]) if row else None

    def recent(self):
        return [
            {"title": row["topic"]["title"], "status": row["status"]}
            for row in self.decisions(
                "created IN (SELECT created FROM decisions ORDER BY created DESC LIMIT 20)"
            )
        ][:20]

    def linked(self):
        rows = self.db.execute(
            "SELECT receipts FROM decisions WHERE receipts != '{}' ORDER BY created DESC LIMIT 100"
        )
        return [
            receipt for row in rows for receipt in json.loads(row["receipts"]).values()
        ]

    def attention(self):
        rows = self.db.execute(
            "SELECT id, attempts, error FROM decisions WHERE status='needs_attention' ORDER BY created DESC LIMIT 50"
        )
        return [dict(row) for row in rows]

    def counts(self):
        return dict(
            self.db.execute("SELECT status, count(*) FROM findings GROUP BY status")
        )
