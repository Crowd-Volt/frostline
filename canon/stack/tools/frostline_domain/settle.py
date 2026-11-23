"""Settle delivered taps from a continuous window of post-action evidence."""

from dataclasses import dataclass, replace
from enum import Enum, auto

from frostline_domain.budget import exhausted, wall_duration
from frostline_domain.machine import IllegalTransition, next_state
from frostline_domain.model import (
    AX,
    ActionReceipt,
    Activity,
    AppMilliseconds,
    Budget,
    CompositeExpectation,
    Expectation,
    Expected,
    Geometry,
    HostDurationNS,
    LayerHash,
    MonotonicNS,
    Observation,
    PixelDiff,
    Presented,
    QueuedReceipt,
    SessionKey,
    Snapshot,
    require,
)


class Phase(Enum):
    SAMPLING = auto()
    SETTLED = auto()
    MOVING_AT_DEADLINE = auto()
    EVIDENCE_UNAVAILABLE = auto()
    NOT_DELIVERED = auto()
    INVALIDATED = auto()


class Signal(Enum):
    CONTINUE = auto()
    QUIET_WINDOW = auto()
    DEADLINE_MOVING = auto()
    DEADLINE_UNCERTAIN = auto()
    QUEUED_RECEIPT = auto()
    NEW_GENERATION = auto()


TRANSITIONS = (
    (Phase.SAMPLING, Signal.CONTINUE, Phase.SAMPLING),
    (Phase.SAMPLING, Signal.QUIET_WINDOW, Phase.SETTLED),
    (Phase.SAMPLING, Signal.DEADLINE_MOVING, Phase.MOVING_AT_DEADLINE),
    (Phase.SAMPLING, Signal.DEADLINE_UNCERTAIN, Phase.EVIDENCE_UNAVAILABLE),
    (Phase.SAMPLING, Signal.QUEUED_RECEIPT, Phase.NOT_DELIVERED),
    (Phase.SAMPLING, Signal.NEW_GENERATION, Phase.INVALIDATED),
)


@dataclass(frozen=True)
class Windows:
    interval: HostDurationNS
    quiet: HostDurationNS
    unchanged: HostDurationNS

    def __post_init__(self) -> None:
        require(
            min(self.interval, self.quiet, self.unchanged) > 0,
            "positive settle windows",
        )

    @classmethod
    def from_app(
        cls,
        snapshot: Snapshot,
        interval: AppMilliseconds,
        quiet: AppMilliseconds,
        unchanged: AppMilliseconds,
    ) -> "Windows":
        scale = snapshot.time_scale
        return cls(
            wall_duration(interval, scale),
            wall_duration(quiet, scale),
            wall_duration(unchanged, scale),
        )


class Motion(Enum):
    UNKNOWN = auto()
    MOVING = auto()
    STILL = auto()


@dataclass(frozen=True)
class Sampling:
    receipt: ActionReceipt
    budget: Budget
    windows: Windows
    geometry: Geometry
    expectation: Expected = Expectation.NONE
    last_now: MonotonicNS = MonotonicNS(0)
    baseline: Presented | None = None
    previous: Presented | None = None
    quiet_since: MonotonicNS | None = None
    changed: bool = False
    motion: Motion = Motion.UNKNOWN

    def __post_init__(self) -> None:
        require(self.last_now >= 0, "settle monotonic instant")
        require(
            self.motion is Motion.UNKNOWN or self.previous is not None,
            "motion needs an observation",
        )
        require(
            self.quiet_since is None
            or (
                self.previous is not None
                and self.motion is Motion.STILL
                and self.receipt.at
                < self.quiet_since
                <= self.previous.sample.at
                <= self.last_now
            ),
            "quiet window must follow the receipt and end at a known sample",
        )
        for observation in (self.baseline, self.previous):
            if observation is not None:
                sample = observation.sample
                require(
                    (sample.session_key, sample.app_epoch)
                    == (self.receipt.session_key, self.receipt.app_epoch)
                    and sample.at <= self.last_now,
                    "tracked sample identity and time",
                )


@dataclass(frozen=True)
class Sample:
    now: MonotonicNS
    observation: Observation | None = None

    def __post_init__(self) -> None:
        require(self.now >= 0, "sample monotonic instant")


@dataclass(frozen=True)
class SessionChanged:
    now: MonotonicNS
    session_key: SessionKey
    app_epoch: int

    def __post_init__(self) -> None:
        require(self.now >= 0 and self.app_epoch >= 0, "session recheck identity")


Event = Sample | SessionChanged


@dataclass(frozen=True)
class ObserveAt:
    at: MonotonicNS


@dataclass(frozen=True)
class Settled:
    observation: Presented


@dataclass(frozen=True)
class MovingAtDeadline:
    last_moving: Presented


@dataclass(frozen=True)
class EvidenceUnavailable:
    """The wait expired without a complete quiet or moving observation."""


@dataclass(frozen=True)
class NotDelivered:
    receipt: QueuedReceipt


@dataclass(frozen=True)
class Invalidated:
    session_key: SessionKey
    app_epoch: int


Outcome = Settled | MovingAtDeadline | EvidenceUnavailable | NotDelivered | Invalidated
State = Sampling | Outcome
Decision = ObserveAt | Outcome


def _phase(state: State) -> Phase:
    match state:
        case Sampling():
            return Phase.SAMPLING
        case Settled():
            return Phase.SETTLED
        case MovingAtDeadline():
            return Phase.MOVING_AT_DEADLINE
        case EvidenceUnavailable():
            return Phase.EVIDENCE_UNAVAILABLE
        case NotDelivered():
            return Phase.NOT_DELIVERED
        case Invalidated():
            return Phase.INVALIDATED


def _ax(observation: Presented | None) -> AX | None:
    if observation is not None:
        for evidence in observation.evidence:
            if isinstance(evidence, AX):
                return evidence
    return None


def _meets(expectation: Expectation, state: Sampling, ax: AX | None) -> bool:
    match expectation:
        case Expectation.NONE:
            return True
        case Expectation.CHANGE:
            return state.changed
        case Expectation.VISIBLE:
            if (
                ax is None
                or not ax.target_present
                or not ax.hit
                or ax.frame is None
                or ax.stable_reads < 2
            ):
                return False
            frame = ax.frame
            width, height = state.geometry.bounds(frame.space)
            return (
                0 <= frame.x + frame.width / 2 < width
                and 0 <= frame.y + frame.height / 2 < height
            )
        case Expectation.GONE:
            if ax is None or ax.stable_reads < 2:
                return False
            present = (
                ax.target_present
                if ax.gone_target_present is None
                else ax.gone_target_present
            )
            return not present
        case Expectation.NAVIGATED:
            baseline = _ax(state.baseline)
            return (
                ax is not None
                and ax.stable_reads >= 2
                and ax.screen_id is not None
                and baseline is not None
                and baseline.screen_id is not None
                and ax.screen_id != baseline.screen_id
            )


def _expectation_met(state: Sampling, current: Presented) -> bool:
    ax = _ax(current)
    expected = state.expectation
    if isinstance(expected, CompositeExpectation):
        return all(
            _meets(requirement, state, ax) for requirement in expected.requirements
        )
    return _meets(expected, state, ax)


def _motion(state: Sampling, current: Presented) -> Motion:
    previous = state.previous or state.baseline
    relevant = previous.evidence if previous is not None else ()
    if current.presented_at > state.receipt.at:
        for item in current.evidence:
            if isinstance(item, LayerHash) and item.pinned:
                for prior in relevant:
                    if isinstance(prior, LayerHash) and prior.pinned:
                        return (
                            Motion.STILL if prior.value == item.value else Motion.MOVING
                        )
    for item in current.evidence:
        if isinstance(item, Activity):
            for prior in relevant:
                if isinstance(prior, Activity):
                    if item.count < prior.count:
                        return Motion.UNKNOWN
                    return (
                        Motion.MOVING
                        if item.count > prior.count and item.damage is not None
                        else Motion.STILL
                    )
    if current.presented_at > state.receipt.at:
        for item in current.evidence:
            if isinstance(item, PixelDiff):
                return Motion.STILL if item.changed is None else Motion.MOVING
    return Motion.UNKNOWN


def _track(state: Sampling, event: Sample) -> Sampling:
    observation = event.observation
    if not isinstance(observation, Presented):
        return replace(state, quiet_since=None, motion=Motion.UNKNOWN)
    stamp = observation.sample
    key = state.receipt.session_key
    epoch = state.receipt.app_epoch
    if (stamp.session_key, stamp.app_epoch) != (key, epoch) or stamp.at > event.now:
        return replace(state, quiet_since=None, motion=Motion.UNKNOWN)
    previous = state.previous or state.baseline
    if previous is not None and (
        stamp.sequence <= previous.sample.sequence or stamp.at <= previous.sample.at
    ):
        return replace(state, quiet_since=None, motion=Motion.UNKNOWN)
    if stamp.at <= state.receipt.at:
        if state.previous is None:
            return replace(state, baseline=observation)
        return replace(state, quiet_since=None, motion=Motion.UNKNOWN)
    activity = next(
        (item for item in observation.evidence if isinstance(item, Activity)), None
    )
    if observation.presented_at <= state.receipt.at and (
        activity is None or _ax(observation) is None
    ):
        # An old draw can only inform settlement when a fresh capture also
        # verifies the current AX view and the compositor's activity counter.
        return replace(state, quiet_since=None, motion=Motion.UNKNOWN)
    visual_motion = _motion(state, observation)
    motion = (
        Motion.MOVING
        if activity is not None and activity.animation_pending
        else visual_motion
    )
    changed = state.changed or visual_motion is Motion.MOVING
    updated = replace(
        state, previous=observation, quiet_since=None, changed=changed, motion=motion
    )
    if motion is Motion.STILL and _expectation_met(updated, observation):
        return replace(updated, quiet_since=state.quiet_since or stamp.at)
    return updated


def _classify(state: Sampling, event: Event) -> tuple[Signal, Sampling]:
    if event.now < max(state.last_now, state.receipt.at):
        raise IllegalTransition(Phase.SAMPLING, type(event))
    state = replace(state, last_now=event.now)
    receipt = state.receipt
    if isinstance(event, SessionChanged) and (event.session_key, event.app_epoch) != (
        receipt.session_key,
        receipt.app_epoch,
    ):
        return Signal.NEW_GENERATION, state
    if isinstance(receipt, QueuedReceipt):
        return Signal.QUEUED_RECEIPT, state
    if isinstance(event, Sample):
        state = _track(state, event)
    quiet_since = state.quiet_since
    latest = state.previous
    if (
        isinstance(event, Sample)
        and quiet_since is not None
        and latest is not None
        and latest.sample.at - quiet_since >= state.windows.quiet
        and (state.changed or latest.sample.at - receipt.at >= state.windows.unchanged)
    ):
        return Signal.QUIET_WINDOW, state
    if exhausted(state.budget, event.now):
        signal = (
            Signal.DEADLINE_MOVING
            if state.motion is Motion.MOVING
            else Signal.DEADLINE_UNCERTAIN
        )
        return signal, state
    return Signal.CONTINUE, state


def transition(state: State, event: Event) -> tuple[State, Decision]:
    if not isinstance(state, Sampling):
        raise IllegalTransition(_phase(state), type(event))
    signal, state = _classify(state, event)
    outcome: Outcome
    match next_state(TRANSITIONS, Phase.SAMPLING, signal):
        case Phase.SAMPLING:
            at = min(state.budget.deadline, event.now + state.windows.interval)
            return state, ObserveAt(MonotonicNS(at))
        case Phase.SETTLED:
            assert state.previous is not None
            outcome = Settled(state.previous)
        case Phase.MOVING_AT_DEADLINE:
            assert state.previous is not None
            outcome = MovingAtDeadline(state.previous)
        case Phase.EVIDENCE_UNAVAILABLE:
            outcome = EvidenceUnavailable()
        case Phase.NOT_DELIVERED:
            assert isinstance(state.receipt, QueuedReceipt)
            outcome = NotDelivered(state.receipt)
        case Phase.INVALIDATED:
            assert isinstance(event, SessionChanged)
            outcome = Invalidated(event.session_key, event.app_epoch)
    return outcome, outcome


advance = transition
