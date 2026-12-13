from collections.abc import Callable
from pathlib import Path
from typing import NotRequired, Protocol, TypedDict


class Finding(TypedDict):
    id: str
    unit: str
    group: str
    observed_at: str
    severity: int
    automations: list[str]
    automation_names: list[str]
    conversations: list[str]
    attribution: str
    detail: dict[str, str]
    source: dict


class Collection(TypedDict):
    findings: list[Finding]
    health: dict
    collection_errors: list
    attribution_warnings: list


class WorkEntry(TypedDict):
    card: dict
    target: dict
    finding_keys: NotRequired[list[str]]


class EvidenceAccess(Protocol):
    def read(
        self, section: str, reference: str, offset: int, part: str, field: str
    ) -> dict: ...


class FindingSource(Protocol):
    key: str

    def collect(self) -> Collection: ...
    def current(
        self, findings: list[Finding], state_dir: Path, *, dry_run: bool
    ) -> set[str]: ...
    def in_batch(self, finding: Finding) -> bool: ...
    def reader(self, findings: dict[str, Finding], output: Path) -> EvidenceAccess: ...


class WorkDestination(Protocol):
    key: str

    def discover(self) -> dict[str, WorkEntry]: ...
    def detail(self, target: dict, offset: int) -> dict: ...
    def guidance(self, offset: int) -> dict: ...
    def effects(self, decision: dict) -> list[str]: ...
    def publish(self, effect: str, decision: dict, context: dict) -> dict: ...
    def summarize(
        self, batch: dict, decisions: list, checkpoint: Callable[[dict], None]
    ) -> dict: ...
    def refresh_index(self, recent: list, latest: dict | None) -> dict: ...


class NeedsAttention(ValueError):
    pass
