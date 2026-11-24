"""Validated values shared by the coordinate tap state machines."""

from dataclasses import dataclass
from enum import Enum, auto
from math import isfinite
from typing import Literal, NewType

MonotonicNS = NewType("MonotonicNS", int)
HostDurationNS = NewType("HostDurationNS", int)
AppMilliseconds = NewType("AppMilliseconds", int)
MAX_APP_MS = 2**32 - 1  # The legacy input-plan duration field is unsigned 32-bit.


class InvalidValue(ValueError):
    """A value at the domain boundary is invalid."""


def require(condition: bool, field: str) -> None:
    if not condition:
        raise InvalidValue(field)


@dataclass(frozen=True)
class SessionKey:
    device_id: str
    generation: int

    def __post_init__(self) -> None:
        require(bool(self.device_id) and self.generation >= 0, "session key")


class SessionPhase(Enum):
    CLAIMED = auto()
    BOOTING = auto()
    READY = auto()
    STOPPING = auto()
    FAILED = auto()
    CLEANING = auto()
    ENDED = auto()
    CLEANED = auto()


@dataclass(frozen=True)
class Snapshot:
    revision: int
    session_key: SessionKey
    owner: str
    phase: SessionPhase
    app_epoch: int
    time_scale: int

    def __post_init__(self) -> None:
        require(
            self.revision >= 0 and self.app_epoch >= 0, "snapshot revision and epoch"
        )
        require(1 <= self.time_scale <= 1000, "time scale")
        require(
            isinstance(self.phase, SessionPhase) and bool(self.owner),
            "session phase and owner",
        )


class Space(Enum):
    INTERFACE = auto()
    DISPLAY = auto()


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    space: Space

    def __post_init__(self) -> None:
        try:
            finite = isfinite(self.x) and isfinite(self.y)
        except OverflowError as error:
            raise InvalidValue("finite coordinates") from error
        require(finite, "finite coordinates")


class Orientation(Enum):
    PORTRAIT = 1
    UPSIDE_DOWN = 2
    LANDSCAPE_RIGHT = 3
    LANDSCAPE_LEFT = 4


@dataclass(frozen=True)
class Geometry:
    width: int
    height: int
    orientation: Orientation

    def __post_init__(self) -> None:
        require(self.width > 0 and self.height > 0, "display geometry")

    def bounds(self, space: Space) -> tuple[int, int]:
        if space is Space.INTERFACE and self.orientation in (
            Orientation.LANDSCAPE_RIGHT,
            Orientation.LANDSCAPE_LEFT,
        ):
            return self.height, self.width
        return self.width, self.height


class Expectation(Enum):
    NONE = auto()
    VISIBLE = auto()
    GONE = auto()
    CHANGE = auto()
    NAVIGATED = auto()


@dataclass(frozen=True)
class CompositeExpectation:
    requirements: frozenset[Expectation]

    def __post_init__(self) -> None:
        require(
            len(self.requirements) >= 2 and Expectation.NONE not in self.requirements,
            "composite expectation",
        )


Expected = Expectation | CompositeExpectation


class WaitMode(Enum):
    SETTLE = auto()
    IMMEDIATE = auto()


class DeviceMode(Enum):
    CONTROL = auto()
    MAILBOX = auto()
    FRAME_STEP = auto()


class Route(Enum):
    CONTROL = auto()
    MAILBOX = auto()


@dataclass(frozen=True)
class TapArgs:
    point: Point
    hold: AppMilliseconds
    expectation: Expected = Expectation.NONE
    wait: WaitMode = WaitMode.SETTLE

    def __post_init__(self) -> None:
        require(0 <= self.hold <= MAX_APP_MS, "tap hold duration")


@dataclass(frozen=True)
class InputPlan:
    session_key: SessionKey
    app_epoch: int
    point: Point
    hold: AppMilliseconds
    route: Route
    wait: WaitMode
    expectation: Expected

    def __post_init__(self) -> None:
        require(
            self.app_epoch >= 0 and self.point.space is Space.DISPLAY, "input target"
        )
        require(0 <= self.hold <= MAX_APP_MS, "plan hold duration")


@dataclass(frozen=True)
class CommandError:
    code: Literal[
        "usage",
        "denied",
        "stale-session",
        "busy",
        "deadline",
        "evidence-unavailable",
        "device-failure",
        "outcome-unknown",
    ]
    phase: Literal["plan", "inject", "settle"]
    effect: Literal["none", "queued", "delivered", "unknown"]
    reason: str


@dataclass(frozen=True)
class Receipt:
    session_key: SessionKey
    app_epoch: int
    request_id: str
    at: MonotonicNS

    def __post_init__(self) -> None:
        require(
            self.app_epoch >= 0 and self.at >= 0 and bool(self.request_id),
            "receipt identity",
        )


@dataclass(frozen=True)
class QueuedReceipt(Receipt):
    """The device accepted a queued gesture."""


@dataclass(frozen=True)
class DeliveredReceipt(Receipt):
    """The injector confirmed delivery."""


ActionReceipt = QueuedReceipt | DeliveredReceipt


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int
    space: Space

    def __post_init__(self) -> None:
        require(self.width > 0 and self.height > 0, "evidence rectangle")


@dataclass(frozen=True)
class Activity:
    count: int
    damage: Rect | None
    animation_pending: bool
    demand_served: str | None

    def __post_init__(self) -> None:
        require(self.count >= 0, "activity count")
        require(
            self.demand_served is None or bool(self.demand_served), "activity demand id"
        )


@dataclass(frozen=True)
class LayerHash:
    value: str
    pinned: bool

    def __post_init__(self) -> None:
        require(bool(self.value), "layer fingerprint")


@dataclass(frozen=True)
class LayerHashUnavailable:
    """Layer pinning or hashing failed closed."""


@dataclass(frozen=True)
class AX:
    target_present: bool
    hit: bool
    frame: Rect | None
    stable_reads: int
    screen_id: str | None = None
    # A composite visible/gone request can inspect two different targets.
    gone_target_present: bool | None = None

    def __post_init__(self) -> None:
        require(self.stable_reads >= 0, "AX read count")
        require(self.screen_id is None or bool(self.screen_id), "AX screen identity")
        require(not self.hit or self.target_present, "AX hit requires a target")
        require(self.frame is None or self.target_present, "AX frame requires a target")


@dataclass(frozen=True, slots=True)
class TileDamage:
    tiles: frozenset[int]
    total: int

    def __post_init__(self) -> None:
        require(bool(self.tiles) and self.total > 0, "tile damage")
        require(
            min(self.tiles) >= 0 and max(self.tiles) < self.total, "tile damage bounds"
        )


@dataclass(frozen=True, slots=True)
class PixelDiff:
    changed: Rect | None
    tile_damage: TileDamage | None = None

    def __post_init__(self) -> None:
        require(
            self.tile_damage is None or self.changed is not None,
            "tile damage needs bounds",
        )


Evidence = Activity | LayerHash | LayerHashUnavailable | AX | PixelDiff


@dataclass(frozen=True, slots=True)
class SampleIdentity:
    session_key: SessionKey
    app_epoch: int
    sequence: int
    at: MonotonicNS

    def __post_init__(self) -> None:
        require(min(self.app_epoch, self.sequence, self.at) >= 0, "sample identity")


@dataclass(frozen=True, slots=True)
class Presented:
    """A current observation of the presentation.

    presented_at is the last draw time, while sample.at is the capture time.
    Fresh AX plus activity can confirm a static presentation without a new draw.
    """

    sample: SampleIdentity
    presented_at: MonotonicNS
    evidence: tuple[Evidence, ...]

    def __post_init__(self) -> None:
        require(0 <= self.presented_at <= self.sample.at, "presentation timestamp")
        require(bool(self.evidence), "presentation evidence")
        if len(self.evidence) == 1:
            return
        require(
            len({type(item) for item in self.evidence}) == len(self.evidence),
            "duplicate evidence",
        )
        require(
            not (
                any(isinstance(item, LayerHash) for item in self.evidence)
                and any(
                    isinstance(item, LayerHashUnavailable) for item in self.evidence
                )
            ),
            "contradictory layer evidence",
        )


@dataclass(frozen=True)
class ModelOnly:
    sample: SampleIdentity
    evidence: AX


@dataclass(frozen=True)
class Stale:
    sample: SampleIdentity


@dataclass(frozen=True, slots=True)
class Missing:
    sample: SampleIdentity


Observation = Presented | ModelOnly | Stale | Missing


@dataclass(frozen=True)
class Budget:
    deadline: MonotonicNS

    def __post_init__(self) -> None:
        require(self.deadline >= 0, "host deadline")
