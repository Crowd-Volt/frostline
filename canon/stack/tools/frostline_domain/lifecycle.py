"""Session lifecycle transitions and generation-scoped host effects."""

from dataclasses import dataclass, replace
from enum import Enum, auto

from frostline_domain.machine import IllegalTransition, next_state
from frostline_domain.model import SessionKey, SessionPhase, Snapshot, require


@dataclass(frozen=True)
class Vacant:
    device_id: str
    revision: int = 0
    generation: int = 0

    def __post_init__(self) -> None:
        require(
            bool(self.device_id) and min(self.revision, self.generation) >= 0,
            "vacant slot",
        )


@dataclass(frozen=True)
class Claim:
    owner: str
    time_scale: int

    def __post_init__(self) -> None:
        require(
            bool(self.owner) and 1 <= self.time_scale <= 1000,
            "claim owner and time scale",
        )


@dataclass(frozen=True)
class SessionEvent:
    session_key: SessionKey
    app_epoch: int

    def __post_init__(self) -> None:
        require(self.app_epoch >= 0, "lifecycle epoch")


class Start(SessionEvent):
    pass


class Relaunch(SessionEvent):
    pass


class BecameReady(SessionEvent):
    pass


class Stop(SessionEvent):
    pass


class Fault(SessionEvent):
    pass


class BeginCleanup(SessionEvent):
    pass


class FinishedCleanup(SessionEvent):
    pass


Event = (
    Claim
    | Start
    | Relaunch
    | BecameReady
    | Stop
    | Fault
    | BeginCleanup
    | FinishedCleanup
)
State = Vacant | Snapshot


class VacantPhase(Enum):
    UNCLAIMED = auto()


TRANSITIONS = (
    (VacantPhase.UNCLAIMED, Claim, SessionPhase.CLAIMED),
    (SessionPhase.CLAIMED, Start, SessionPhase.BOOTING),
    (SessionPhase.CLAIMED, Stop, SessionPhase.STOPPING),
    (SessionPhase.CLAIMED, Fault, SessionPhase.FAILED),
    (SessionPhase.BOOTING, BecameReady, SessionPhase.READY),
    (SessionPhase.BOOTING, Stop, SessionPhase.STOPPING),
    (SessionPhase.BOOTING, Fault, SessionPhase.FAILED),
    (SessionPhase.READY, Relaunch, SessionPhase.BOOTING),
    (SessionPhase.READY, Stop, SessionPhase.STOPPING),
    (SessionPhase.READY, Fault, SessionPhase.FAILED),
    (SessionPhase.STOPPING, FinishedCleanup, SessionPhase.ENDED),
    (SessionPhase.STOPPING, Fault, SessionPhase.FAILED),
    (SessionPhase.FAILED, BeginCleanup, SessionPhase.CLEANING),
    (SessionPhase.CLEANING, FinishedCleanup, SessionPhase.CLEANED),
)


class EffectKind(Enum):
    START_PROCESS = auto()
    RELAUNCH_PROCESS = auto()
    STOP_AND_CLEAN = auto()
    CLEAN_RESOURCES = auto()


@dataclass(frozen=True)
class Effect:
    kind: EffectKind
    session_key: SessionKey
    app_epoch: int


def vacant_after(snapshot: Snapshot) -> Vacant:
    """Open the device slot after its old generation has no remaining resources."""
    if snapshot.phase not in (SessionPhase.ENDED, SessionPhase.CLEANED):
        raise IllegalTransition(snapshot.phase, Claim)
    return Vacant(
        snapshot.session_key.device_id,
        snapshot.revision,
        snapshot.session_key.generation,
    )


def transition(state: State, event: Event) -> tuple[Snapshot, tuple[Effect, ...]]:
    phase = state.phase if isinstance(state, Snapshot) else VacantPhase.UNCLAIMED
    target = next_state(TRANSITIONS, phase, type(event))
    if isinstance(state, Vacant) and isinstance(event, Claim):
        key = SessionKey(state.device_id, state.generation + 1)
        return Snapshot(
            state.revision + 1, key, event.owner, target, 0, event.time_scale
        ), ()
    if isinstance(state, Vacant) or isinstance(event, Claim):
        raise IllegalTransition(phase, type(event))
    if (event.session_key, event.app_epoch) != (state.session_key, state.app_epoch):
        raise IllegalTransition(phase, type(event))

    epoch = state.app_epoch
    effect: tuple[Effect, ...] = ()
    if isinstance(event, (Start, Relaunch)):
        epoch += 1
        kind = (
            EffectKind.START_PROCESS
            if isinstance(event, Start)
            else EffectKind.RELAUNCH_PROCESS
        )
        effect = (Effect(kind, state.session_key, epoch),)
    elif isinstance(event, Stop):
        effect = (Effect(EffectKind.STOP_AND_CLEAN, state.session_key, epoch),)
    elif isinstance(event, BeginCleanup):
        effect = (Effect(EffectKind.CLEAN_RESOURCES, state.session_key, epoch),)
    return replace(
        state, phase=target, revision=state.revision + 1, app_epoch=epoch
    ), effect
