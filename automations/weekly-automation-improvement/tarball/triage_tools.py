from threading import Lock
from typing import Literal

from common import encode, redact
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

readers = {}


class DiscoveryReadAction(Action):
    section: Literal["catalog", "finding", "current", "runs", "spans", "span"]
    reference: str = Field(
        max_length=200,
        description="Empty for catalog. Use f1-style refs for finding, current, spans, and span. Use an automation ID from finding details for runs.",
    )
    offset: int = Field(ge=0, le=10_000_000, description="Page offset. Start at zero.")
    part: str = Field(
        max_length=64,
        description="Span ID for a span or a run classification. Otherwise empty.",
    )
    field: Literal["", "input", "output"]


class DiscoveryReadObservation(Observation):
    pass


class DiscoveryReadExecutor(ToolExecutor):
    def __init__(self, read):
        self.read = read
        self.lock = Lock()

    def __call__(self, action, conversation=None):
        try:
            with self.lock:
                result = self.read(
                    action.section,
                    action.reference,
                    action.offset,
                    action.part,
                    action.field,
                )
            return DiscoveryReadObservation.from_text(encode(redact(result)))
        except KeyError:
            return DiscoveryReadObservation.from_text(
                "Reference is outside the prepared catalog", is_error=True
            )
        except (ValueError, OSError) as error:
            return DiscoveryReadObservation.from_text(
                redact(str(error))[:300], is_error=True
            )


class DiscoveryReadTool(ToolDefinition[DiscoveryReadAction, DiscoveryReadObservation]):
    name = "read_evidence"

    @classmethod
    def create(cls, conv_state=None, *, reader_id):
        return [
            cls(
                action_type=DiscoveryReadAction,
                observation_type=DiscoveryReadObservation,
                description="Page the finding catalog, inspect selected findings, or check current source revisions. Use empty strings for unused reference, part, and field.",
                executor=DiscoveryReadExecutor(readers[reader_id]),
            )
        ]


register_tool(DiscoveryReadTool.name, DiscoveryReadTool)
