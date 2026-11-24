"""Settle delivered taps from a continuous window of post-action evidence."""

from dataclasses import dataclass
from enum import Enum, auto

from frostline_domain.budget import exhausted, wall_duration
from frostline_domain.machine import IllegalTransition, index_transitions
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
    Rect,
    SessionKey,
    Snapshot,
    TileDamage,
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
    LOCALIZED_LOOP = auto()
    DEADLINE_MOVING = auto()
    DEADLINE_UNCERTAIN = auto()
    QUEUED_RECEIPT = auto()
    NEW_GENERATION = auto()


TRANSITIONS = (
    (Phase.SAMPLING, Signal.CONTINUE, Phase.SAMPLING),
    (Phase.SAMPLING, Signal.QUIET_WINDOW, Phase.SETTLED),
    (Phase.SAMPLING, Signal.LOCALIZED_LOOP, Phase.SETTLED),
    (Phase.SAMPLING, Signal.DEADLINE_MOVING, Phase.MOVING_AT_DEADLINE),
    (Phase.SAMPLING, Signal.DEADLINE_UNCERTAIN, Phase.EVIDENCE_UNAVAILABLE),
    (Phase.SAMPLING, Signal.QUEUED_RECEIPT, Phase.NOT_DELIVERED),
    (Phase.SAMPLING, Signal.NEW_GENERATION, Phase.INVALIDATED),
)

TRANSITION_INDEX = index_transitions(TRANSITIONS)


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
class LoopPolicy:
    max_share: float
    hold: HostDurationNS

    def __post_init__(self) -> None:
        require(0 < self.max_share < 1 and self.hold > 0, "localized motion policy")


@dataclass(frozen=True, slots=True)
class LocalizedMotion:
    region: Rect
    since: MonotonicNS
    last: MonotonicNS
    tiles: TileDamage | None = None

    def __post_init__(self) -> None:
        require(0 <= self.since <= self.last, "localized motion window")


@dataclass(frozen=True, slots=True)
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
    last_moving: Presented | None = None
    loop: LoopPolicy | None = None
    localized: LocalizedMotion | None = None
    first_sample_at: MonotonicNS | None = None
    last_outside_at: MonotonicNS | None = None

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
        require(
            self.localized is None
            or (
                self.loop is not None
                and self.last_moving is not None
                and self.receipt.at <= self.localized.since
                and self.localized.last == self.last_moving.sample.at
            ),
            "localized motion requires current scoped movement",
        )
        for at in (self.first_sample_at, self.last_outside_at):
            require(
                at is None or self.receipt.at <= at <= self.last_now,
                "scoped motion time",
            )
        for observation in (self.baseline, self.previous, self.last_moving):
            if observation is not None:
                sample = observation.sample
                require(
                    (sample.session_key, sample.app_epoch)
                    == (self.receipt.session_key, self.receipt.app_epoch)
                    and sample.at <= self.last_now,
                    "tracked sample identity and time",
                )


@dataclass(frozen=True, slots=True)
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


@dataclass(frozen=True, slots=True)
class ObserveAt:
    at: MonotonicNS


@dataclass(frozen=True)
class Settled:
    observation: Presented
    localized_motion: Rect | None = None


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


def _merge_region(left: Rect, right: Rect) -> Rect:
    x, y = min(left.x, right.x), min(left.y, right.y)
    width = max(left.x + left.width, right.x + right.width) - x
    height = max(left.y + left.height, right.y + right.height) - y
    return Rect(x, y, width, height, right.space)


def _small(
    state: Sampling, region: Rect, policy: LoopPolicy, tiles: TileDamage | None
) -> bool:
    width, height = state.geometry.bounds(region.space)
    if not (
        0 <= region.x
        and region.x + region.width <= width
        and 0 <= region.y
        and region.y + region.height <= height
    ):
        return False
    if tiles is not None:
        return len(tiles.tiles) <= policy.max_share * tiles.total
    return region.width * region.height <= policy.max_share * width * height


def _localized(
    state: Sampling, observation: Presented, first_at: MonotonicNS
) -> tuple[LocalizedMotion | None, MonotonicNS | None]:
    policy = state.loop
    at = observation.sample.at
    if policy is None:
        return None, None
    damage = None
    tiles = None
    for item in observation.evidence:
        if isinstance(item, Activity):
            damage = item.damage
        elif isinstance(item, PixelDiff) and damage is None:
            damage, tiles = item.changed, item.tile_damage
    if damage is None or not _small(state, damage, policy, tiles):
        return None, at

    prior = state.localized
    outside = state.last_outside_at
    if prior is not None:
        if prior.region.space is damage.space:
            region = _merge_region(prior.region, damage)
            merged = None
            if (
                tiles is not None
                and prior.tiles is not None
                and tiles.total == prior.tiles.total
            ):
                merged = TileDamage(prior.tiles.tiles | tiles.tiles, tiles.total)
            if _small(state, region, policy, merged):
                return LocalizedMotion(region, prior.since, at, merged), outside
        outside = prior.last
    since = min(outside if outside is not None else first_at, at)
    return LocalizedMotion(damage, since, at, tiles), outside


def _unverified(
    state: Sampling, now: MonotonicNS, baseline: Presented | None
) -> Sampling:
    return Sampling(
        state.receipt,
        state.budget,
        state.windows,
        state.geometry,
        state.expectation,
        now,
        baseline,
        state.previous,
        None,
        state.changed,
        Motion.UNKNOWN,
        state.last_moving,
        state.loop,
        state.localized,
        state.first_sample_at or (now if now >= state.receipt.at else None),
        state.last_outside_at,
    )


def _track(state: Sampling, event: Sample) -> Sampling:
    observation = event.observation
    if not isinstance(observation, Presented):
        return _unverified(state, event.now, state.baseline)
    stamp, receipt = observation.sample, state.receipt
    if (stamp.session_key, stamp.app_epoch) != (
        receipt.session_key,
        receipt.app_epoch,
    ) or stamp.at > event.now:
        return _unverified(state, event.now, state.baseline)
    previous = state.previous or state.baseline
    if previous is not None and (
        stamp.sequence <= previous.sample.sequence or stamp.at <= previous.sample.at
    ):
        return _unverified(state, event.now, state.baseline)
    if stamp.at <= receipt.at:
        return _unverified(
            state, event.now, observation if state.previous is None else state.baseline
        )

    activity = None
    if not (
        len(observation.evidence) == 1
        and isinstance(observation.evidence[0], PixelDiff)
    ):
        for item in observation.evidence:
            if isinstance(item, Activity):
                activity = item
                break
    if observation.presented_at <= receipt.at and (
        activity is None or _ax(observation) is None
    ):
        return _unverified(state, event.now, state.baseline)

    visual_motion = _motion(state, observation)
    motion = (
        Motion.MOVING
        if activity is not None and activity.animation_pending
        else visual_motion
    )
    changed = state.changed or visual_motion is Motion.MOVING
    first = state.first_sample_at or stamp.at
    moving, localized, outside = (
        state.last_moving,
        state.localized,
        state.last_outside_at,
    )
    quiet_since = None
    if motion is Motion.MOVING:
        moving = observation
        localized, outside = _localized(state, observation, first)
    elif motion is Motion.STILL and _expectation_met(state, observation):
        # A still sample corroborates quiet since the previous moving capture.
        anchor = (
            moving.sample.at
            if moving is not None and state.previous is moving
            else stamp.at
        )
        quiet_since = state.quiet_since or anchor
    return Sampling(
        state.receipt,
        state.budget,
        state.windows,
        state.geometry,
        state.expectation,
        event.now,
        state.baseline,
        observation,
        quiet_since,
        changed,
        motion,
        moving,
        state.loop,
        localized,
        first,
        outside,
    )


def _classify(state: Sampling, event: Event) -> tuple[Signal, Sampling]:
    if event.now < max(state.last_now, state.receipt.at):
        raise IllegalTransition(Phase.SAMPLING, type(event))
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
    else:
        state = _unverified(state, event.now, state.baseline)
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
    region, loop = state.localized, state.loop
    if (
        isinstance(event, Sample)
        and state.motion is not Motion.UNKNOWN
        and latest is not None
        and region is not None
        and loop is not None
        and latest.sample.at - region.last <= state.windows.quiet
        and latest.sample.at - region.since >= loop.hold
        and _expectation_met(state, latest)
    ):
        return Signal.LOCALIZED_LOOP, state
    if exhausted(state.budget, event.now):
        moving = state.last_moving
        recent = (
            moving is not None and event.now - moving.sample.at <= state.windows.quiet
        )
        return (Signal.DEADLINE_MOVING if recent else Signal.DEADLINE_UNCERTAIN), state
    return Signal.CONTINUE, state


def transition(state: State, event: Event) -> tuple[State, Decision]:
    """Use actual sample times, anchoring quiet at the last corroborated movement."""
    if not isinstance(state, Sampling):
        raise IllegalTransition(_phase(state), type(event))
    signal, state = _classify(state, event)
    outcome: Outcome
    match TRANSITION_INDEX[(Phase.SAMPLING, signal)]:
        case Phase.SAMPLING:
            at = min(state.budget.deadline, event.now + state.windows.interval)
            return state, ObserveAt(MonotonicNS(at))
        case Phase.SETTLED:
            assert state.previous is not None
            movement = state.localized if signal is Signal.LOCALIZED_LOOP else None
            outcome = Settled(
                state.previous, movement.region if movement is not None else None
            )
        case Phase.MOVING_AT_DEADLINE:
            assert state.last_moving is not None
            outcome = MovingAtDeadline(state.last_moving)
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
