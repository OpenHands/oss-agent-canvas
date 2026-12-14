import uuid
from types import SimpleNamespace

import pytest
from common import encode
from finding_source import LaminarFindingSource
from raw_evidence import population
from test_weekly import PROJECT, SIGNAL, inventory, record

OWNER = str(uuid.UUID(int=1))
SPAN = str(uuid.UUID(int=3))
EVENT = str(uuid.UUID(int=4))


def test_span_reads_stay_inside_the_prepared_finding(tmp_path):
    queries = []
    observed = record()
    trace = observed["event"]["trace_id"]
    frame = tmp_path / "inventory.json"
    frame.write_text(encode(inventory([observed])))

    class Client:
        def query(self, sql):
            queries.append(sql)
            return [
                {
                    "span_id": SPAN,
                    "total_chars": 25000,
                    "content": "Original omitted detail",
                }
            ]

    source = LaminarFindingSource(
        {
            "input": str(frame),
            "project_id": PROJECT,
            "signal_id": SIGNAL,
            "laminar_base_url": "https://example.test",
        },
        {},
    )
    source.collect()
    source.client = Client()
    result = source.read("span", "f1", 12000, SPAN, "output")
    assert result["next_offset"] == 24000
    assert result["content"] == "Original omitted detail"
    assert "substringUTF8(output,12001,12000)" in queries[-1]
    assert f"WHERE trace_id='{trace}'" in queries[-1]
    with pytest.raises(KeyError):
        source.read("spans", trace, 0, "", "")
    with pytest.raises(ValueError, match="Invalid trace field"):
        source.read("span", "f1", 0, SPAN, "api_key")
    assert len(queries) == 1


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
    rows = population(client, {"latest_runs": runs}, {OWNER})
    controls = [row for row in rows if row["classification"] == "non_negative"]
    assert len(controls) == 1
    assert controls[0]["conversation_id"] == str(uuid.UUID(int=4))
    assert len([row for row in rows if row["classification"] == "negative"]) == 1
