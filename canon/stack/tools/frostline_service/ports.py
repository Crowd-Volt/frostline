"""Application boundaries for device operations and host effects."""

from dataclasses import dataclass
from enum import Enum, auto
from typing import NewType, Protocol

from frostline_domain.model import (
    ActionReceipt,
    Budget,
    CommandError,
    InputPlan,
    MonotonicNS,
    Observation,
    SessionKey,
    Snapshot,
    require,
)
from frostline_domain.request import State as OperationState

ProcessHandle = NewType("ProcessHandle", str)
ArtifactHandle = NewType("ArtifactHandle", str)


class Channel(Enum):
    ACTIVITY = auto()
    LAYER_HASH = auto()
    AX = auto()
    PIXEL_DIFF = auto()


class RenderPolicy(Enum):
    NO_RENDER = auto()
    ON_DEMAND = auto()


@dataclass(frozen=True)
class EvidenceRequest:
    session_key: SessionKey
    app_epoch: int
    channels: frozenset[Channel]
    render: RenderPolicy

    def __post_init__(self) -> None:
        require(self.app_epoch >= 0 and bool(self.channels), "evidence request")


@dataclass(frozen=True)
class OperationKey:
    owner: str
    session: SessionKey
    request_id: str

    def __post_init__(self) -> None:
        require(bool(self.owner) and 0 < len(self.request_id) <= 128, "operation key")


@dataclass(frozen=True)
class Artifact:
    handle: ArtifactHandle
    format: str
    max_bytes: int

    def __post_init__(self) -> None:
        require(
            bool(self.handle) and bool(self.format) and self.max_bytes > 0, "artifact"
        )


class Device(Protocol):
    def observe(
        self, request: EvidenceRequest, budget: Budget
    ) -> Observation | CommandError: ...

    def inject(
        self, plan: InputPlan, request_id: str, budget: Budget
    ) -> ActionReceipt | CommandError: ...


class StateStore(Protocol):
    def load(self, device_id: str) -> Snapshot | None: ...

    def compare_and_swap(
        self, expected: Snapshot | None, replacement: Snapshot
    ) -> bool: ...

    def operation(self, key: OperationKey) -> OperationState | None: ...

    def compare_and_swap_operation(
        self, expected: OperationState | None, replacement: OperationState
    ) -> bool: ...


class Clock(Protocol):
    def now(self) -> MonotonicNS: ...
    def wait_until(self, at: MonotonicNS) -> None: ...


class ArtifactStore(Protocol):
    def publish(self, session: SessionKey, artifact: Artifact) -> ArtifactHandle: ...


class ProcessHost(Protocol):
    def start(self, session: SessionKey, argv: tuple[str, ...]) -> ProcessHandle: ...
    def stop(self, session: SessionKey, process: ProcessHandle) -> None: ...
    def wait(
        self, session: SessionKey, process: ProcessHandle, budget: Budget
    ) -> int | None: ...


class ServiceHandoff(Protocol):
    def open(self, owner: str, device_id: str) -> Device | CommandError: ...
