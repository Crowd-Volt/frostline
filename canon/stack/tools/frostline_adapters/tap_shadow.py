"""Replay passive legacy tap observations without access to an injector."""

import os
import stat
import struct
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from hashlib import sha256
from pathlib import Path
from typing import ParamSpec, TypeVar

from frostline_domain import settle
from frostline_domain.model import (
    ActionReceipt,
    AppMilliseconds,
    Budget,
    CommandError,
    DeliveredReceipt,
    DeviceMode,
    Geometry,
    HostDurationNS,
    Missing,
    MonotonicNS,
    Orientation,
    PixelDiff,
    Point,
    Presented,
    QueuedReceipt,
    Rect,
    Route,
    SampleIdentity,
    SessionKey,
    SessionPhase,
    Snapshot,
    Space,
    TapArgs,
    TileDamage,
    WaitMode,
)
from frostline_domain.tap import plan_tap

from frostline_adapters.shadow_sink import record

MAX_SAMPLES = 128
PRESENT = struct.Struct("<IIQQQ")
MAGIC = int.from_bytes(b"FLPR", "little")
LegacySession = Mapping[str, object]
P = ParamSpec("P")
T = TypeVar("T")


PresentRecord = tuple[int, int]


def present_record(fd: int) -> PresentRecord | None:
    raw = os.pread(fd, PRESENT.size, 0)
    if len(raw) != PRESENT.size:
        return None
    magic, version, seq, count, at = PRESENT.unpack(raw)
    if magic != MAGIC or version != 1 or seq & 1 or not count or not at:
        return None
    return int(seq), int(at)


@dataclass(frozen=True)
class DisplayClock:
    scale: int
    epoch: int | None
    app: int | None = (
        None  # live frame step: the device time at host time epoch, when they differ
    )

    def host_time(self, at: int) -> int | None:
        if self.scale == 1 and self.app is None:
            return at
        if self.epoch is None:
            return None
        return (
            self.epoch
            + (at - (self.epoch if self.app is None else self.app)) * self.scale
        )


class Health(Enum):
    RUNNING = auto()
    FAILED = auto()


@dataclass(frozen=True)
class Plan:
    snapshot: Snapshot
    geometry: Geometry
    route_agrees: bool
    point_agrees: bool


def _key(session: LegacySession | None, device: str) -> SessionKey | None:
    if session is None or session.get("state") != "ready":
        return None
    sid = session.get("id")
    if not isinstance(sid, str):
        return None
    return SessionKey(device, int.from_bytes(sha256(sid.encode()).digest(), "big"))


def _fail(state: Path, hook: str) -> None:
    try:
        record(state, {"event": "frostline-tap-shadow-error", "hook": hook})
    except Exception:
        # A diagnostic must never replace the tap result.
        pass


class LegacyTapShadow:
    """Collect at most MAX_SAMPLES and isolate ordinary capture failures."""

    def __init__(
        self,
        device: str,
        state: Path,
        *,
        mode: DeviceMode,
        wait: WaitMode,
        read_session: Callable[[], LegacySession | None],
        read_epoch: Callable[[LegacySession], int | None],
        display_clock: Callable[[LegacySession], DisplayClock],
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
        initial_ns: int = 0,
    ) -> None:
        self.device = device
        self.state_dir = state
        self.mode = mode
        self.wait = wait
        self.read_session = read_session
        self.read_epoch = read_epoch
        self.display_clock = display_clock
        self.monotonic_ns = monotonic_ns
        self.health = Health.RUNNING
        self.work_ns = initial_ns
        self.plan_record: Plan | None = None
        self.plan_error: str | None = None
        self.action: ActionReceipt | None = None
        self.route: str | None = None
        self.initial: settle.Sampling | None = None
        self.replay: settle.State | None = None
        self.samples = 0
        self.post_receipt_present = 0
        self.valid_tiles: Sequence[int] | None = None
        self.last_present: PresentRecord | None = None
        self.present_path: Path | None = None
        self.present_fd: int | None = None
        self.clock: DisplayClock | None = None
        self.sent_at: MonotonicNS | None = None
        self.pre_injection: PresentRecord | None = None
        self.frame_meta: tuple[PresentRecord | None, PresentRecord | None] = (
            None,
            None,
        )
        self.full_damage: PixelDiff | None = None
        self.unchanged = PixelDiff(None)

    def call(
        self, name: str, hook: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T | None:
        if self.health is Health.FAILED:
            return None
        started = time.perf_counter_ns()
        try:
            return hook(*args, **kwargs)
        except Exception:
            self.health = Health.FAILED
            _fail(self.state_dir, name)
            return None
        finally:
            self.work_ns += time.perf_counter_ns() - started

    def plan(
        self,
        session: LegacySession,
        point: tuple[float, float],
        display: tuple[float, float],
        size: tuple[int, int],
        orientation: int,
        hold: int,
        control_eligible: bool,
        time_scale: int,
    ) -> None:
        key = _key(session, self.device)
        epoch = self.read_epoch(session)
        if key is None or epoch is None:
            self.plan_error = "session-evidence-unavailable"
            return
        snapshot = Snapshot(
            0, key, "legacy-service", SessionPhase.READY, epoch, time_scale
        )
        args = TapArgs(
            Point(*point, Space.INTERFACE), AppMilliseconds(hold), wait=self.wait
        )
        geometry = Geometry(*size, Orientation(orientation))
        planned = plan_tap(args, snapshot, geometry, self.mode)
        if isinstance(planned, CommandError):
            self.plan_error = planned.code
            return
        self.plan_record = Plan(
            snapshot,
            geometry,
            (planned.route is Route.CONTROL) == control_eligible,
            (planned.point.x, planned.point.y) == display,
        )
        frames = session.get("frames")
        if isinstance(frames, str):
            self.present_path = Path(frames) / "display.present"
        self.clock = self.display_clock(session)
        self.full_damage = PixelDiff(
            Rect(0, 0, geometry.width, geometry.height, Space.DISPLAY)
        )

    def sent(self) -> None:
        """Capture the presentation barrier before the legacy route can send."""
        if (
            self.present_fd is None
            and self.present_path is not None
            and self.wait is WaitMode.SETTLE
        ):
            try:
                fd = os.open(
                    self.present_path,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                )
            except FileNotFoundError:
                fd = None
            if fd is not None:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    os.close(fd)
                    raise OSError("presentation record is not a file")
                self.present_fd = fd
        self.pre_injection = (
            present_record(self.present_fd) if self.present_fd is not None else None
        )
        self.sent_at = MonotonicNS(self.monotonic_ns())

    def receipt(self, number: int, status: object, route: str) -> None:
        self.route = route
        planned = self.plan_record
        if planned is None or self.sent_at is None or status not in ("done", "queued"):
            return
        receipt = DeliveredReceipt if status == "done" else QueuedReceipt
        self.action = receipt(
            planned.snapshot.session_key,
            planned.snapshot.app_epoch,
            str(number),
            self.sent_at,
        )

    def begin(
        self,
        started: int,
        limit_s: float,
        interval_s: float,
        quiet_s: float,
        unchanged_s: float,
        base: Sequence[int] | None,
        loop_share: float | None,
        loop_hold_s: float,
    ) -> None:
        planned = self.plan_record
        if self.initial is not None or planned is None or self.action is None:
            return
        scale = planned.snapshot.time_scale
        self.valid_tiles = base
        budget = Budget(MonotonicNS(started + round(limit_s * scale * 1e9)))
        windows = settle.Windows(
            HostDurationNS(round(interval_s * 1e9)),
            HostDurationNS(round(quiet_s * scale * 1e9)),
            HostDurationNS(round(unchanged_s * scale * 1e9)),
        )
        loop = (
            None
            if loop_share is None
            else settle.LoopPolicy(
                loop_share, HostDurationNS(round(loop_hold_s * scale * 1e9))
            )
        )
        self.initial = settle.Sampling(
            self.action, budget, windows, planned.geometry, loop=loop
        )
        self.replay = self.initial

    def present(self) -> PresentRecord | None:
        if (
            self.present_fd is None
            or self.samples >= MAX_SAMPLES
            or not isinstance(self.replay, settle.Sampling)
        ):
            return None
        return present_record(self.present_fd)

    def grab(
        self,
        read_frame: Callable[[LegacySession], bytes | None],
        session: LegacySession,
    ) -> bytes | None:
        """Read passive metadata around the legacy frame read without catching its faults."""
        self.frame_meta = (None, None)
        if self.health is Health.FAILED or not isinstance(self.replay, settle.Sampling):
            return read_frame(session)
        started = time.perf_counter_ns()
        try:
            before = self.present()
        except Exception:
            self.health = Health.FAILED
            _fail(self.state_dir, "present_record")
            before = None
        self.work_ns += time.perf_counter_ns() - started
        raw = read_frame(session)
        if before is not None and raw is not None:
            started = time.perf_counter_ns()
            try:
                self.frame_meta = before, self.present()
            except Exception:
                self.health = Health.FAILED
                _fail(self.state_dir, "present_record")
            finally:
                self.work_ns += time.perf_counter_ns() - started
        return raw

    def capture(
        self,
        previous: Sequence[int] | None,
        moved: Sequence[int],
        tiles: Sequence[int] | None,
        bounds: Callable[[Sequence[int]], list[int] | None],
    ) -> None:
        if isinstance(self.replay, settle.Sampling) and self.samples < MAX_SAMPLES:
            self.call(
                "sample", self.sample, *self.frame_meta, tiles, bounds, previous, moved
            )

    def sample(
        self,
        before: PresentRecord | None,
        after: PresentRecord | None,
        tiles: Sequence[int] | None,
        bounds: Callable[[Sequence[int]], list[int] | None],
        previous_tiles: Sequence[int] | None = None,
        moved_tiles: Sequence[int] | None = None,
    ) -> None:
        if not isinstance(self.replay, settle.Sampling) or self.samples >= MAX_SAMPLES:
            return
        if self.action is None or self.clock is None:
            return
        now = MonotonicNS(self.monotonic_ns())
        stamp = SampleIdentity(
            self.action.session_key, self.action.app_epoch, self.samples, now
        )
        at = self.clock.host_time(before[1]) if before is not None else None
        if tiles is None or before != after or at is None or not 0 < at <= now:
            observation: Presented | Missing = Missing(stamp)
        else:
            old = self.valid_tiles
            moved: Sequence[int] = ()
            if old is not None:
                if old is previous_tiles and moved_tiles is not None:
                    moved = moved_tiles
                elif before != self.last_present or old != tiles:
                    moved = [
                        i
                        for i, (left, right) in enumerate(zip(old, tiles, strict=False))
                        if left != right
                    ]
            self.valid_tiles, self.last_present = tiles, before
            policy = self.replay.loop
            damage = self.unchanged
            if moved:
                if policy is None or len(moved) > policy.max_share * len(tiles):
                    damage = self.full_damage or self.unchanged
                else:
                    bounds_rect = bounds(moved)
                    if bounds_rect is not None:
                        damage = PixelDiff(
                            Rect(*bounds_rect, Space.DISPLAY),
                            TileDamage(frozenset(moved), len(tiles)),
                        )
            if before == self.pre_injection:
                at = min(at, self.action.at)
            observation = Presented(stamp, MonotonicNS(at), (damage,))
            self.post_receipt_present += at > self.action.at
        self.samples += 1
        self.replay, _ = settle.transition(self.replay, settle.Sample(now, observation))

    def _current(self, state: settle.State) -> settle.State | None:
        if self.initial is None:
            return state
        initial = self.initial
        live = self.read_session()
        key = _key(live, self.device)
        epoch = self.read_epoch(live) if live is not None else None
        if (key, epoch) != (initial.receipt.session_key, initial.receipt.app_epoch):
            now = MonotonicNS(self.monotonic_ns())
            checked, _ = settle.transition(
                initial,
                settle.SessionChanged(
                    now, key or SessionKey(self.device, 0), epoch or 0
                ),
            )
            return checked
        if self.present_fd is not None and self.present_path is not None:
            current = self.present_path.stat(follow_symlinks=False)
            pinned = os.fstat(self.present_fd)
            if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                return None
        return state

    def report(self, legacy: Mapping[str, object]) -> dict[str, object]:
        result: dict[str, object] = {
            "event": "frostline-tap-shadow",
            "route": self.route,
        }
        if self.plan_error is not None:
            result["plan_error"] = self.plan_error
        planned = self.plan_record
        if planned is not None:
            result.update(
                route_agrees=planned.route_agrees, point_agrees=planned.point_agrees
            )
        settled, state = legacy.get("settled"), self.replay
        if isinstance(settled, bool) and state is not None:
            state = self._current(state)
            outcome = (
                "presentation-source-changed"
                if state is None
                else "no-post-receipt-present"
                if self.post_receipt_present == 0
                and isinstance(state, (settle.Sampling, settle.EvidenceUnavailable))
                else "legacy-returned-while-sampling"
                if isinstance(state, settle.Sampling)
                else type(state).__name__
            )
            result.update(
                shadow_settle=outcome,
                legacy_settled=settled,
                settle_agrees=(
                    isinstance(state, settle.Settled)
                    if settled
                    else isinstance(state, settle.MovingAtDeadline)
                ),
                samples=self.samples,
                post_receipt_present=self.post_receipt_present,
                localized_motion=isinstance(state, settle.Settled)
                and state.localized_motion is not None,
            )
        return result

    def finish(self, legacy: Mapping[str, object]) -> None:
        fields = self.call("report", self.report, legacy)
        if fields is not None:
            self.call(
                "sink", record, self.state_dir, {**fields, "shadow_ns": self.work_ns}
            )

    def close(self) -> None:
        if self.present_fd is not None:
            try:
                os.close(self.present_fd)
            except OSError:
                pass
            self.present_fd = None


def create(
    state: Path, factory: Callable[[], LegacyTapShadow], started: int
) -> LegacyTapShadow | None:
    try:
        capture = factory()
        capture.work_ns += time.perf_counter_ns() - started
        return capture
    except Exception:
        _fail(state, "init")
        return None
