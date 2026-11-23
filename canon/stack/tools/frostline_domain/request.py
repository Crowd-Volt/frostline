"""Request delivery through durable intent and generation-scoped receipts."""

from dataclasses import dataclass
from enum import Enum, auto

from frostline_domain.machine import IllegalTransition, next_state
from frostline_domain.model import (
    CommandError,
    DeliveredReceipt,
    InputPlan,
    QueuedReceipt,
    require,
)


class Phase(Enum):
    ADMITTED = auto()
    INTENT_RECORDED = auto()
    INJECTED = auto()
    QUEUED = auto()
    DELIVERED = auto()
    REJECTED = auto()
    OUTCOME_UNKNOWN = auto()


@dataclass(frozen=True)
class Operation:
    owner: str
    request_id: str
    plan: InputPlan

    def __post_init__(self) -> None:
        require(
            bool(self.owner) and 0 < len(self.request_id) <= 128, "request identity"
        )


@dataclass(frozen=True)
class Admitted:
    operation: Operation


@dataclass(frozen=True)
class IntentRecorded:
    operation: Operation


@dataclass(frozen=True)
class Injected:
    operation: Operation


@dataclass(frozen=True)
class Queued:
    operation: Operation
    receipt: QueuedReceipt


@dataclass(frozen=True)
class Delivered:
    operation: Operation
    receipt: DeliveredReceipt


@dataclass(frozen=True)
class Rejected:
    operation: Operation
    error: CommandError


@dataclass(frozen=True)
class OutcomeUnknown:
    operation: Operation


State = (
    Admitted
    | IntentRecorded
    | Injected
    | Queued
    | Delivered
    | Rejected
    | OutcomeUnknown
)


@dataclass(frozen=True)
class Persist:
    """Request the durable intent record."""


@dataclass(frozen=True)
class BeginInjection:
    """Start one injection after the intent is durable."""


@dataclass(frozen=True)
class InjectionRejected:
    error: CommandError

    def __post_init__(self) -> None:
        require(self.error.effect == "none", "injection rejection requires no effect")


@dataclass(frozen=True)
class LostReceipt:
    """Delivery cannot be determined from the available receipts."""


Event = (
    Persist
    | BeginInjection
    | QueuedReceipt
    | DeliveredReceipt
    | InjectionRejected
    | LostReceipt
)

TRANSITIONS = (
    (Phase.ADMITTED, Persist, Phase.INTENT_RECORDED),
    (Phase.ADMITTED, InjectionRejected, Phase.REJECTED),
    (Phase.INTENT_RECORDED, BeginInjection, Phase.INJECTED),
    (Phase.INTENT_RECORDED, InjectionRejected, Phase.REJECTED),
    (Phase.INJECTED, QueuedReceipt, Phase.QUEUED),
    (Phase.INJECTED, DeliveredReceipt, Phase.DELIVERED),
    (Phase.INJECTED, InjectionRejected, Phase.REJECTED),
    (Phase.INJECTED, LostReceipt, Phase.OUTCOME_UNKNOWN),
    (Phase.QUEUED, DeliveredReceipt, Phase.DELIVERED),
    (Phase.QUEUED, LostReceipt, Phase.OUTCOME_UNKNOWN),
)


@dataclass(frozen=True)
class RecordIntent:
    state: IntentRecorded


@dataclass(frozen=True)
class Inject:
    state: Injected


@dataclass(frozen=True)
class RecordResult:
    state: Queued | Delivered | Rejected | OutcomeUnknown


Effect = RecordIntent | Inject | RecordResult


def phase_of(state: State) -> Phase:
    match state:
        case Admitted():
            return Phase.ADMITTED
        case IntentRecorded():
            return Phase.INTENT_RECORDED
        case Injected():
            return Phase.INJECTED
        case Queued():
            return Phase.QUEUED
        case Delivered():
            return Phase.DELIVERED
        case Rejected():
            return Phase.REJECTED
        case OutcomeUnknown():
            return Phase.OUTCOME_UNKNOWN


def transition(state: State, event: Event) -> tuple[State, tuple[Effect, ...]]:
    phase = phase_of(state)
    target = next_state(TRANSITIONS, phase, type(event))
    operation = state.operation
    if isinstance(event, (QueuedReceipt, DeliveredReceipt)):
        if (event.session_key, event.app_epoch, event.request_id) != (
            operation.plan.session_key,
            operation.plan.app_epoch,
            operation.request_id,
        ):
            raise IllegalTransition(phase, type(event))
        if isinstance(state, Queued) and event.at < state.receipt.at:
            raise IllegalTransition(phase, type(event))

    match target:
        case Phase.INTENT_RECORDED:
            intent = IntentRecorded(operation)
            return intent, (RecordIntent(intent),)
        case Phase.INJECTED:
            injected = Injected(operation)
            # Persist Injected before interpreting this effect. Recovery can
            # distinguish an unsent durable intent from a possibly delivered tap.
            return injected, (Inject(injected),)
        case Phase.QUEUED:
            assert isinstance(event, QueuedReceipt)
            result = Queued(operation, event)
        case Phase.DELIVERED:
            assert isinstance(event, DeliveredReceipt)
            result = Delivered(operation, event)
        case Phase.REJECTED:
            assert isinstance(event, InjectionRejected)
            result = Rejected(operation, event.error)
        case Phase.OUTCOME_UNKNOWN:
            result = OutcomeUnknown(operation)
        case Phase.ADMITTED:
            raise IllegalTransition(phase, type(event))
    return result, (RecordResult(result),)
