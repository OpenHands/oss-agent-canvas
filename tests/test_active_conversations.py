import importlib.util
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

SCRIPT = (
    Path(__file__).resolve().parents[1] / "plugins/active-conversations/scripts/main.py"
)
spec = importlib.util.spec_from_file_location("active_conversations", SCRIPT)
active = importlib.util.module_from_spec(spec)
spec.loader.exec_module(active)


def activation(cid, now, oid, stream="github-pr-reviewer-events"):
    return {
        "id": oid,
        "stream_name": stream,
        "effective_at": now.isoformat(),
        "value": {
            "conversation_id": cid,
            "repository": "OpenHands/OpenHands",
            "pr_number": 42,
        },
    }


# A controlled API double keeps state across runs; all collector logic is real.
class CollectorFixture:
    run_id = str(UUID(int=1000))

    def __init__(self):
        self.state = {}
        self.events = []
        self.running = set()
        self.polled = []
        self.snapshots = []
        self.error = False

    def load(self):
        return deepcopy(self.state), "version"

    def save(self, state, _condition):
        self.state = deepcopy(state)

    def activations(self, since, until):
        return [
            row
            for row in self.events
            if since <= active.utc(row["effective_at"]) < until
        ]

    def statuses(self, ids):
        self.polled = ids
        if self.error:
            raise OSError("Agent Server unavailable")
        return {cid: "running" if cid in self.running else "idle" for cid in ids}

    def publish(self, snapshot, _now):
        self.snapshots.append(snapshot)


class ActiveConversationsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        self.cid = str(UUID(int=1))
        self.api = CollectorFixture()

    def test_completed_conversations_leave_kv_and_only_new_activation_can_restore_them(
        self,
    ):
        self.api.events.append(activation(self.cid, self.now, "start"))
        self.api.running.add(self.cid)
        active.collect(self.api, self.now + timedelta(minutes=1))
        self.assertEqual(self.api.snapshots[-1]["total_rows"], 1)
        item = self.api.snapshots[-1]["rows"][0]
        self.assertEqual(
            item[2]["href"], "https://github.com/OpenHands/OpenHands/pull/42"
        )
        self.assertEqual(item[4]["href"], f"/conversations/{self.cid}")
        self.assertEqual(item[5], "Requested PR reviewer")
        self.api.running.clear()
        active.collect(self.api, self.now + timedelta(minutes=2))
        self.assertEqual(self.api.state["watched"], {})
        self.assertEqual(self.api.snapshots[-1], {"rows": [], "total_rows": 0})
        self.api.running.add(self.cid)
        active.collect(self.api, self.now + timedelta(minutes=3))
        self.assertEqual(self.api.polled, [])
        self.assertEqual(len(self.api.snapshots), 2)
        self.api.events.append(
            activation(self.cid, self.now + timedelta(minutes=3), "resume")
        )
        active.collect(self.api, self.now + timedelta(minutes=4))
        self.assertEqual(self.api.snapshots[-1]["total_rows"], 1)

    def test_failure_preserves_the_snapshot_and_checkpoint(self):
        self.api.events.append(activation(self.cid, self.now, "start"))
        self.api.running.add(self.cid)
        active.collect(self.api, self.now + timedelta(minutes=1))
        previous = deepcopy(self.api.state)
        self.api.error = True
        with self.assertRaises(OSError):
            active.collect(self.api, self.now + timedelta(minutes=2))
        self.assertEqual(self.api.state, previous)
        self.assertEqual(len(self.api.snapshots), 1)

    def test_newly_activated_idle_conversation_gets_a_startup_grace_period(self):
        self.api.events.append(activation(self.cid, self.now, "start"))
        active.collect(self.api, self.now + timedelta(minutes=1))
        self.assertIn(self.cid, self.api.state["watched"])
        self.assertEqual(self.api.snapshots[-1]["total_rows"], 0)
        active.collect(self.api, self.now + timedelta(minutes=2))
        self.assertNotIn(self.cid, self.api.state["watched"])
        self.assertEqual(len(self.api.snapshots), 1)

    def test_watch_list_and_headline_count_are_not_limited_to_visible_rows(self):
        for i in range(1, 25):
            cid = str(UUID(int=i))
            self.api.events.append(
                activation(cid, self.now + timedelta(seconds=i), str(i))
            )
            self.api.running.add(cid)
        manual = str(UUID(int=123))
        self.api.running.add(manual)
        self.api.events.append(
            activation(manual, self.now, "unrelated", stream="unrelated")
        )
        active.collect(self.api, self.now + timedelta(minutes=1))
        self.assertNotIn(manual, self.api.polled)
        self.assertEqual(len(self.api.state["watched"]), 24)
        self.assertEqual(self.api.snapshots[-1]["total_rows"], 24)
        self.assertEqual(len(self.api.snapshots[-1]["rows"]), 20)
        self.assertEqual(
            self.api.snapshots[-1]["rows"][0][4]["href"],
            f"/conversations/{UUID(int=24)}",
        )

    def test_unchanged_table_only_writes_a_heartbeat(self):
        active.collect(self.api, self.now)
        active.collect(self.api, self.now + timedelta(minutes=1))
        self.assertEqual(len(self.api.snapshots), 1)
        active.collect(self.api, self.now + active.HEARTBEAT)
        self.assertEqual(len(self.api.snapshots), 2)
