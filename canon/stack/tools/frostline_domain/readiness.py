"""Evaluate scoped host facts before a lifecycle can publish ready."""

from dataclasses import dataclass
from enum import Enum, auto

from frostline_domain.machine import IllegalTransition, next_state
from frostline_domain.model import SessionKey, require


class Phase(Enum):
    WAITING = auto()
    READY = auto()
    FAILED = auto()


@dataclass(frozen=True)
class Identity:
    session_key: SessionKey
    app_epoch: int

    def __post_init__(self) -> None:
        require(self.app_epoch >= 0, "readiness epoch")


@dataclass(frozen=True)
class HostEvidence:
    identity: Identity
    app_alive: bool
    first_ui_presented: bool
    ax_present: bool
    extension_markers: frozenset[str]

    def __post_init__(self) -> None:
        require(all(self.extension_markers), "nonempty readiness markers")


@dataclass(frozen=True)
class Waiting:
    identity: Identity
    required_markers: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        require(all(self.required_markers), "nonempty required markers")


@dataclass(frozen=True)
class Ready:
    evidence: HostEvidence


@dataclass(frozen=True)
class Failed:
    identity: Identity


@dataclass(frozen=True)
class Deadline:
    identity: Identity


@dataclass(frozen=True)
class PublishReady:
    identity: Identity


@dataclass(frozen=True)
class CollectEvidence:
    identity: Identity


State = Waiting | Ready | Failed
Event = HostEvidence | Deadline
Effect = PublishReady | CollectEvidence


class Signal(Enum):
    INCOMPLETE = auto()
    VERIFIED = auto()
    DEADLINE = auto()


TRANSITIONS = (
    (Phase.WAITING, Signal.INCOMPLETE, Phase.WAITING),
    (Phase.WAITING, Signal.VERIFIED, Phase.READY),
    (Phase.WAITING, Signal.DEADLINE, Phase.FAILED),
)


def transition(state: State, event: Event) -> tuple[State, tuple[Effect, ...]]:
    if isinstance(state, Ready):
        raise IllegalTransition(Phase.READY, type(event))
    if isinstance(state, Failed):
        raise IllegalTransition(Phase.FAILED, type(event))
    if event.identity != state.identity:
        raise IllegalTransition(Phase.WAITING, type(event))
    if isinstance(event, Deadline):
        signal = Signal.DEADLINE
    elif (
        event.app_alive
        and event.first_ui_presented
        and event.ax_present
        and state.required_markers <= event.extension_markers
    ):
        signal = Signal.VERIFIED
    else:
        signal = Signal.INCOMPLETE
    match next_state(TRANSITIONS, Phase.WAITING, signal):
        case Phase.WAITING:
            return state, (CollectEvidence(state.identity),)
        case Phase.READY:
            assert isinstance(event, HostEvidence)
            return Ready(event), (PublishReady(state.identity),)
        case Phase.FAILED:
            return Failed(state.identity), ()
