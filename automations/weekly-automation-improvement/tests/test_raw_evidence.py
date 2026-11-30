import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tarball"))
from raw_evidence import EvidenceReader, population


OWNER = str(uuid.UUID(int=1))
TRACE = str(uuid.UUID(int=2))
SPAN = str(uuid.UUID(int=3))
EVENT = str(uuid.UUID(int=4))


def test_raw_evidence_requires_ownership_and_retains_paged_originals(tmp_path):
    queries = []

    class Client:
        def query(self, sql):
            queries.append(sql)
            if "SELECT DISTINCT" in sql:
                return [{"automation_id": OWNER}]
            return [
                {
                    "span_id": SPAN,
                    "total_chars": 25000,
                    "content": "Original omitted detail",
                }
            ]

    reader = EvidenceReader(Client(), OWNER, {}, tmp_path)
    result = reader.execute(
        "read_trace",
        {"trace_id": TRACE, "span_id": SPAN, "field": "output", "offset": 12000},
    )
    assert result["next_offset"] == 24000
    assert result["content"] == "Original omitted detail"
    assert "substringUTF8(output,12001,12000)" in queries[-1]
    assert json.loads((tmp_path / "read-001.json").read_text())["result"] == result
    reader.client.query = lambda sql: [{"automation_id": str(uuid.UUID(int=99))}]
    with pytest.raises(ValueError, match="outside this automation"):
        reader.execute("list_spans", {"trace_id": TRACE, "offset": 0})
    with pytest.raises(ValueError):
        reader.execute(
            "read_trace",
            {"trace_id": TRACE, "span_id": SPAN, "field": "api_key", "offset": 0},
        )


def test_non_negative_frame_excludes_unscored_and_mixed_conversations():
    owners, runs = [], []
    for number, status, event, tokens, conversation in [
        (1, "COMPLETED", None, 10, 1),
        (2, "COMPLETED", EVENT, 10, 1),
        (3, "FAILED", None, 10, 2),
        (4, "COMPLETED", None, 0, 3),
        (5, "COMPLETED", None, 10, 4),
    ]:
        trace = str(uuid.UUID(int=100 + number))
        owners.append(
            {
                "trace_id": trace,
                "automation_id": OWNER,
                "conversation_id": str(uuid.UUID(int=conversation)),
                "run_id": str(uuid.UUID(int=200 + number)),
                "automation_name": "Triage",
            }
        )
        runs.append(
            {
                "trace_id": trace,
                "status": status,
                "event_id": event,
                "input_tokens": tokens,
                "output_tokens": 0,
            }
        )
    client = SimpleNamespace(query=lambda sql: owners)
    rows = population(client, {"latest_runs": runs}, OWNER)
    controls = [row for row in rows if row["classification"] == "non_negative"]
    assert len(controls) == 1
    assert controls[0]["conversation_id"] == str(uuid.UUID(int=4))
    assert len([row for row in rows if row["classification"] == "negative"]) == 1
