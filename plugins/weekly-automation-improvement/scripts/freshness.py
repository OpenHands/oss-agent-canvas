from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

from common import encode, redact

readers = {}


class CheckCurrentAction(Action):
    references: list[str] = Field(
        min_length=1, max_length=3, description="Finding references such as f1."
    )


class CheckCurrentObservation(Observation):
    pass


class CheckCurrentExecutor(ToolExecutor):
    def __init__(self, read):
        self.read = read

    def __call__(self, action, conversation=None):
        try:
            return CheckCurrentObservation.from_text(
                encode(self.read(action.references))
            )
        except KeyError:
            return CheckCurrentObservation.from_text(
                "Use prepared finding references.", is_error=True
            )
        except (ValueError, OSError) as error:
            return CheckCurrentObservation.from_text(
                redact(str(error))[:300], is_error=True
            )


class CheckCurrentTool(ToolDefinition[CheckCurrentAction, CheckCurrentObservation]):
    name = "check_current_findings"

    @classmethod
    def create(cls, conv_state=None, *, reader_id):
        return [
            cls(
                action_type=CheckCurrentAction,
                observation_type=CheckCurrentObservation,
                description="Check whether the latest source results still support the selected findings.",
                executor=CheckCurrentExecutor(readers[reader_id]),
            )
        ]


register_tool(CheckCurrentTool.name, CheckCurrentTool)
