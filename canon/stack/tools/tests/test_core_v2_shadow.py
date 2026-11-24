"""Exercise the real tap and settle wiring with explicit shadow fault inputs."""

import json
import unittest
from argparse import Namespace
from collections.abc import Callable, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import override

from frostline_adapters import shadow_sink
from frostline_adapters.tap_shadow import (
    MAGIC,
    MAX_SAMPLES,
    PRESENT,
    DisplayClock,
    LegacySession,
    LegacyTapShadow,
    PresentRecord,
    create,
    present_record,
)
from frostline_commands.host import Host
from frostline_commands.tap import TapArgs, tap_point
from frostline_domain import settle
from frostline_domain.model import DeviceMode, MonotonicNS, WaitMode
from frostline_service.fakes import ManualClock
from test_settle import F

RECORD = {"id": "generation-a", "state": "ready"}
MS = 1_000_000
BASE = bytes(402 * 874 * 4)
CHANGED = bytes([1]) * len(BASE)


def rows(path: Path) -> list[dict[str, object]]:
    return [
        {str(key): value for key, value in entry.items()}
        for line in (path / "tap-shadow.jsonl").read_text().splitlines()
        if isinstance(entry := json.loads(line), dict)
    ]


class Probe(LegacyTapShadow):
    def __init__(self, path: Path, clock: ManualClock, fault: str = "") -> None:
        self.clock_source = clock
        self.fault = fault
        super().__init__(
            "d1",
            path,
            mode=DeviceMode.CONTROL,
            wait=WaitMode.SETTLE,
            read_session=self.live,
            read_epoch=lambda session: 100,
            display_clock=lambda session: DisplayClock(1, None),
            monotonic_ns=clock.now,
        )

    def live(self) -> LegacySession:
        if self.fault == "report":
            raise RuntimeError("recheck failed")
        return RECORD

    @override
    def present(self) -> PresentRecord | None:
        if self.fault == "present_record":
            raise RuntimeError("header failed")
        now = self.clock_source.now()
        return (now, now)

    @override
    def sample(
        self,
        before: PresentRecord | None,
        after: PresentRecord | None,
        tiles: Sequence[int] | None,
        bounds: Callable[[Sequence[int]], list[int] | None],
        previous_tiles: Sequence[int] | None = None,
        moved_tiles: Sequence[int] | None = None,
    ) -> None:
        if self.fault == "sample":
            raise RuntimeError("sample failed")
        super().sample(before, after, tiles, bounds, previous_tiles, moved_tiles)


class QuietLegacySettle(F.Settle):
    @override
    def tree(self) -> tuple[int, list[object]]:
        return 1, []


class ShadowTest(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.clock = ManualClock(MonotonicNS(100 * MS))

    def plan(self, shadow: LegacyTapShadow) -> None:
        shadow.plan(RECORD, (200, 100), (200, 100), (402, 874), 1, 80, True, 1)
        shadow.sent()
        shadow.receipt(4, "done", "control")

    def watch(self, probe: Probe) -> dict[str, object]:
        self.plan(probe)
        action = QuietLegacySettle(RECORD, Namespace(cmd="tap"))
        action.base = F.tile_hashes(BASE, size=(402, 874))

        def watcher(
            session: LegacySession,
            quiet: float,
            limit: float,
            *,
            base: list[int] | None,
            no_change_s: float,
            shadow: LegacyTapShadow,
        ) -> dict[str, object]:
            def read_frame(record: LegacySession) -> bytes:
                return CHANGED if self.clock.now() >= 200 * MS else BASE

            def advance(seconds: float) -> None:
                self.clock.wait_until(
                    MonotonicNS(self.clock.now() + round(seconds * 1e9))
                )

            result = F.watch_screen(
                session,
                quiet,
                limit,
                base=base,
                no_change_s=no_change_s,
                shadow=shadow,
                read_frame=read_frame,
                read_time=lambda: self.clock.now() / 1e9,
                wait=advance,
                read_monotonic_ns=self.clock.now,
            )
            assert isinstance(result, dict)
            return {str(key): value for key, value in result.items()}

        result = action.finish(
            {"ok": True, "x": 200, "y": 100}, shadow=probe, watcher=watcher
        )
        assert isinstance(result, dict)
        output: dict[str, object] = {}
        for key, value in result.items():
            output[str(key)] = value
        probe.finish(output)
        return output

    def test_wired_settle_returns_legacy_and_agreeing_shadow_evidence(self) -> None:
        probe = Probe(self.state, self.clock)
        result = self.watch(probe)
        self.assertTrue(result["settled"])
        entry = rows(self.state)[-1]
        self.assertEqual(entry["shadow_settle"], "Settled")
        self.assertTrue(entry["settle_agrees"])

    def test_wired_watch_and_report_faults_leave_legacy_settle_unchanged(self) -> None:
        for fault in ("present_record", "sample", "report"):
            with self.subTest(fault=fault), TemporaryDirectory() as scratch:
                probe = Probe(Path(scratch), ManualClock(MonotonicNS(100 * MS)), fault)
                self.clock = probe.clock_source
                result = self.watch(probe)
                self.assertTrue(result["settled"])
                self.assertEqual(rows(Path(scratch))[-1]["hook"], fault)

    def test_main_flag_and_coordinate_gate_and_failing_creation(self) -> None:
        probe = Probe(self.state, self.clock)
        a = Namespace(cmd="tap", x=10.0, y=20.0, text=None, locate=None)
        self.assertIsNone(F.tap_shadow_for(a, "0", False, True, factory=lambda: probe))
        self.assertIs(
            F.tap_shadow_for(a, "1", False, True, factory=lambda: probe), probe
        )
        ref = Namespace(cmd="tap", x="@e1", y=None, text=None, locate=None)
        self.assertIsNone(
            F.tap_shadow_for(ref, "1", False, True, factory=lambda: probe)
        )

        def fail() -> LegacyTapShadow:
            raise RuntimeError("shadow unavailable")

        self.assertIsNone(create(self.state, fail, 0))
        self.assertEqual(rows(self.state)[-1]["hook"], "init")

    def test_tap_mailbox_fallback_and_raising_post_injection_receipt(self) -> None:
        for orientation, number, fault in ((1, "", "receipt"), (99, 4, "plan")):
            with self.subTest(fault=fault), TemporaryDirectory() as scratch:
                self.check_mailbox_fallback(Path(scratch), orientation, number, fault)

    def check_mailbox_fallback(
        self, path: Path, orientation: int, number: int | str, fault: str
    ) -> None:
        calls: list[str] = []
        probe = Probe(path, self.clock)

        def control(
            session: LegacySession,
            method: str,
            *,
            x: float,
            y: float,
            hold_ms: int,
        ) -> None:
            calls.append("control offered")

        def mailbox(
            session: LegacySession, plan: object
        ) -> tuple[int | str, dict[str, str]]:
            calls.append("mailbox injected")
            return number, {"status": "done"}

        host = Host(
            {
                "live_session": lambda: RECORD,
                "screen_size": lambda session: (402, 874),
                "action_point": lambda session, args, verb: (
                    args.x,
                    args.y,
                    {},
                ),
                "scene_orientation": lambda session: orientation,
                "interface_size": lambda orientation, size: size,
                "point_check": lambda w, h, xy: None,
                "to_display": lambda orientation, x, y, size: (x, y),
                "FRAME": SimpleNamespace(frame_step_hold=lambda cli, session: False),
                "_frame_cli": lambda: object(),
                "_control_socket_call": control,
                "send_plan": mailbox,
                "plan_tap": lambda x, y, hold: (x, y, hold),
                "session_time_scale": lambda session: 1,
            },
            tap_shadow=probe,
        )
        result = tap_point(TapArgs(x=200, y=100), host)
        self.assertEqual(result["plan"], number)
        self.assertEqual(result["injector"], "done")
        self.assertEqual(calls, ["control offered", "mailbox injected"])
        self.assertEqual(rows(path)[-1]["hook"], fault)

    def test_sample_cap_generation_change_and_no_synthetic_sample(self) -> None:
        live = dict(RECORD)
        probe = LegacyTapShadow(
            "d1",
            self.state,
            mode=DeviceMode.CONTROL,
            wait=WaitMode.SETTLE,
            read_session=lambda: live,
            read_epoch=lambda session: 100,
            display_clock=lambda session: DisplayClock(1, None),
            monotonic_ns=self.clock.now,
        )
        self.plan(probe)
        probe.begin(self.clock.now(), 60, 0.05, 0.25, 0.7, None, None, 1)
        self.clock.wait_until(MonotonicNS(150 * MS))
        metadata = (2, 140 * MS)
        probe.sample(metadata, metadata, [0], lambda indices: None)
        for _ in range(MAX_SAMPLES + 3):
            self.clock.wait_until(MonotonicNS(self.clock.now() + 50 * MS))
            probe.sample(None, None, None, lambda indices: None)
        self.assertEqual(probe.samples, MAX_SAMPLES)
        self.clock.wait_until(MonotonicNS(99_000 * MS))
        result = probe.report({"settled": True})
        self.assertEqual(result["shadow_settle"], "legacy-returned-while-sampling")
        self.assertFalse(probe.report({"settled": False})["settle_agrees"])
        live.update(id="generation-b")
        self.assertEqual(
            probe.report({"settled": True})["shadow_settle"], "Invalidated"
        )

    def test_torn_frame_cannot_remove_damage_from_next_coherent_sample(self) -> None:
        probe = Probe(self.state, self.clock)
        self.plan(probe)
        probe.begin(self.clock.now(), 1, 0.05, 0.25, 0.7, [0], None, 1)

        def bounds(indices: Sequence[int]) -> list[int] | None:
            return [0, 0, 1, 1] if indices else None

        self.clock.wait_until(MonotonicNS(150 * MS))
        probe.sample((1, 150 * MS), (2, 150 * MS), [1], bounds)
        self.clock.wait_until(MonotonicNS(200 * MS))
        coherent = (2, 180 * MS)
        probe.sample(coherent, coherent, [1], bounds)
        self.assertIsInstance(probe.replay, settle.Sampling)
        assert isinstance(probe.replay, settle.Sampling)
        self.assertTrue(probe.replay.changed)

    def test_scaled_present_time_and_nofollow(self) -> None:
        self.assertEqual(DisplayClock(4, 100).host_time(110), 140)
        self.assertIsNone(DisplayClock(4, None).host_time(110))
        raw = self.state / "actual"
        raw.write_bytes(PRESENT.pack(MAGIC, 1, 4, 2, 150 * MS))
        with raw.open("rb") as stream:
            self.assertEqual(present_record(stream.fileno()), (4, 150 * MS))
        (self.state / "display.present").symlink_to(raw)
        probe = Probe(self.state, self.clock)
        probe.plan(
            dict(RECORD, frames=str(self.state)),
            (1, 1),
            (1, 1),
            (402, 874),
            1,
            80,
            True,
            1,
        )
        probe.call("sent", probe.sent)
        probe.receipt(4, "done", "mailbox")
        probe.call(
            "begin", probe.begin, self.clock.now(), 1, 0.05, 0.25, 0.7, None, None, 1
        )
        self.assertEqual(rows(self.state)[-1]["hook"], "sent")

    def test_service_sink_is_private_bounded_and_rate_limited(self) -> None:
        path = self.state / "tap-shadow.jsonl"
        shadow_sink.record(self.state, {"event": "shadow-sample"})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        entry = b'{"at_ns":100}\n'
        path.write_bytes(entry)
        shadow_sink._append(path, 101, entry)
        self.assertEqual(path.read_bytes(), entry)
        path.write_bytes(entry * (shadow_sink.MAX_BYTES // len(entry)))
        shadow_sink._append(path, 999_000_000, entry)
        self.assertEqual(path.read_bytes(), entry)
        self.assertLessEqual(
            path.with_suffix(".jsonl.1").stat().st_size, shadow_sink.MAX_BYTES
        )
        path.unlink()
        target = self.state / "untouched"
        target.write_text("keep")
        path.symlink_to(target)
        shadow_sink.record(self.state, {"event": "shadow-sample"})
        self.assertEqual(target.read_text(), "keep")

    def test_static_presentation_is_distinct_from_an_incomplete_quiet_window(
        self,
    ) -> None:
        probe = Probe(self.state, self.clock)
        self.plan(probe)
        probe.begin(self.clock.now(), 1, 0.05, 0.25, 0.7, [0], None, 1)
        self.clock.wait_until(MonotonicNS(800 * MS))
        previous = (2, 90 * MS)
        probe.sample(previous, previous, [0], lambda indices: None)
        result = probe.report({"settled": True})
        self.assertEqual(result["shadow_settle"], "no-post-receipt-present")
        self.assertFalse(result["settle_agrees"])

    def test_frame_drawn_during_hold_uses_preinjection_reference(self) -> None:
        probe = Probe(self.state, self.clock)
        probe.plan(RECORD, (200, 100), (200, 100), (402, 874), 1, 80, True, 1)
        probe.sent()
        self.clock.wait_until(MonotonicNS(180 * MS))
        probe.receipt(4, "done", "mailbox")
        probe.begin(self.clock.now(), 1, 0.05, 0.25, 0.7, [0], None, 1)
        self.clock.wait_until(MonotonicNS(240 * MS))
        during_hold = (4, 145 * MS)
        probe.sample(during_hold, during_hold, [1], lambda indices: [0, 0, 1, 1])
        self.assertEqual(probe.post_receipt_present, 1)

    def test_sink_recovers_corrupt_and_incomplete_tail(self) -> None:
        path = self.state / "tap-shadow.jsonl"
        last_good = b'{"at_ns":100}\n'
        entry = b'{"at_ns":999000000}\n'
        for trailing in (b"\n", b"broken\n", b'{"at_ns":'):
            with self.subTest(trailing=trailing):
                path.write_bytes(last_good + trailing)
                shadow_sink._append(path, 999_000_000, entry)
                self.assertEqual(path.read_bytes(), last_good + entry)
