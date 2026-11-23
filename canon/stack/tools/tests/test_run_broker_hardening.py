"""Broker teardown, budgets, framing and scope requirements."""

import contextlib
import json
import os
import random
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_run as RUN  # noqa: E402 - test imports from the tools directory


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.jpath = Path(self.td.name) / "journal.jsonl"
        env = mock.patch.dict(
            os.environ,
            {"XDG_STATE_HOME": self.td.name, "FROSTLINE_JOURNAL": str(self.jpath)},
        )
        env.start()
        self.addCleanup(env.stop)
        self.no_pol = Path(self.td.name) / "no-policy"

    def journal(self) -> list[dict[str, Any]]:
        return (
            [json.loads(line) for line in self.jpath.read_text().splitlines()]
            if self.jpath.exists()
            else []
        )


class FakeDevice:
    """a fake `frostline` client: records every inner call; recordings start and stop like the real verbs"""

    def __init__(self, stop_ok: bool = True) -> None:
        self.calls, self.stop_ok, self.lock = [], stop_ok, threading.Lock()

    def __call__(self, argv: list[str], run_id: str) -> dict[str, Any]:
        with self.lock:
            self.calls.append(list(argv))
        if "record" in argv and "--background" in argv:
            return {"ok": True, "out": f"/take/{len(self.calls)}"}
        if "record" in argv and "--stop" in argv:
            return (
                {"ok": True, "summary": "stopped"}
                if self.stop_ok
                else {"ok": False, "error": "busy", "message": "would not stop"}
            )
        return {"ok": True, "rows": []}

    def stops(self) -> list[tuple[list[str], str]]:
        return [c[-1] for c in self.calls if "--stop" in c]


class BrokerHasNoHostServices(Base):
    def test_service_start_and_stop_are_not_in_the_allowlist(self) -> None:
        cli = FakeDevice()
        for act in ("up", "down", "restart"):
            b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
            res = b.handle({"op": "svc", "args": {"action": act, "name": "web"}})
            self.assertEqual((res["ok"], res["error"]), (False, "usage"), act)
        self.assertEqual(cli.calls, [])  # nothing reached the host
        self.assertEqual(RUN.SVC_ACTIONS, ("status", "logs"))
        b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
        self.assertTrue(
            b.handle({"op": "svc", "args": {"action": "status"}})["ok"]
        )  # read-only verbs stay
        self.assertEqual(cli.calls[-1][-2:], ["svc", "status"])

    def test_a_recording_is_always_bounded_and_at_most_two_run_at_once(self) -> None:
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
        self.assertTrue(b.handle({"op": "take", "args": {"action": "start"}})["ok"])
        self.assertEqual(
            cli.calls[-1][cli.calls[-1].index("--seconds") + 1], str(RUN.DEFAULT_TAKE_S)
        )
        self.assertTrue(
            b.handle({"op": "take", "args": {"action": "start", "seconds": 500}})[
                "error"
            ]
            == "usage"
        )  # past MAX_TAKE_S
        b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
        for _ in range(RUN.MAX_OPEN_TAKES):
            self.assertTrue(
                b.handle({"op": "take", "args": {"action": "start", "seconds": 5}})[
                    "ok"
                ]
            )
        third = b.handle({"op": "take", "args": {"action": "start", "seconds": 5}})
        self.assertEqual(third["error"], "usage")


class Teardown(Base):
    def test_broker_teardown_stops_each_open_take_once_and_lists_failures(self) -> None:
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
        b.handle({"op": "take", "args": {"action": "start"}})
        b.handle({"op": "take", "args": {"action": "start"}})
        self.assertTrue(b.started_takes)
        stopped = sorted(b.started_takes)[0]
        Path(stopped).mkdir(parents=True)
        (Path(stopped) / "frames.json").write_text('{"frames": 1}')
        result = b.handle({"op": "take", "args": {"action": "stop", "dir": stopped}})
        self.assertTrue(result["ok"])
        self.assertEqual(result["artifact"]["kind"], "take")
        b.teardown()
        b.teardown()  # idempotent
        self.assertEqual(sorted(cli.stops()), sorted(b.started_takes))
        self.assertEqual(
            len(cli.stops()), 2
        )  # one stopped by the script, one by the teardown: each exactly once
        self.assertEqual(len(b.cleaned), 1)
        self.assertEqual(b.leftover, [])
        failing = FakeDevice(stop_ok=False)
        b = RUN.Broker(failing, run_id="r-t", device="d1", journal=False)
        b.handle({"op": "take", "args": {"action": "start"}})
        b.teardown()
        self.assertEqual([x["what"] for x in b.leftover], ["take"])
        self.assertEqual(b.leftover[0]["error"], "busy")

    def test_a_call_in_flight_when_the_run_ends_stops_its_own_take(self) -> None:
        gate, started = threading.Event(), threading.Event()
        cli = FakeDevice()

        def slow(argv: list[str], run_id: str) -> dict[str, Any]:
            if "--background" in argv:
                started.set()
                gate.wait(10)
            return cli(argv, run_id)

        b = RUN.Broker(slow, run_id="r-t", device=None, journal=False, cleanup_cli=cli)
        t = threading.Thread(
            target=lambda: b.handle({"op": "take", "args": {"action": "start"}})
        )
        t.start()
        self.assertTrue(started.wait(5))
        b.teardown()  # the run is over while the start is still running
        gate.set()
        t.join(5)
        # stopped by its registered folder at the teardown, and once more when the start came back after it
        self.assertEqual(len(cli.stops()), 2, cli.calls)
        self.assertEqual(set(cli.stops()), b.started_takes)

    def test_a_take_whose_start_reply_is_lost_is_still_stopped(self) -> None:
        """goru review finding 5: the folder is registered before the start call; a lost reply does not hide the take."""
        cli = FakeDevice()

        def lost(argv: list[str], run_id: str) -> dict[str, Any]:
            if "--background" in argv:
                cli(argv, run_id)  # the recorder started on the device ...
                return {
                    "ok": False,
                    "error": "timeout",
                    "message": "inner call reached the run deadline",
                }  # ... the reply did not come back
            return cli(argv, run_id)

        b = RUN.Broker(lost, run_id="r-t", device="d1", journal=False, cleanup_cli=cli)
        self.assertFalse(b.handle({"op": "take", "args": {"action": "start"}})["ok"])
        started = [c[c.index("record") + 1] for c in cli.calls if "--background" in c]
        b.teardown()
        self.assertEqual(cli.stops(), started)
        self.assertEqual(len(b.cleaned), 1)
        refused = FakeDevice()
        b = RUN.Broker(
            lambda argv, rid: (
                {"ok": False, "error": "usage", "message": "no"}
                if "--background" in argv
                else refused(argv, rid)
            ),
            run_id="r-t",
            device="d1",
            journal=False,
        )
        b.handle({"op": "take", "args": {"action": "start"}})
        b.teardown()
        self.assertEqual(
            (refused.stops(), b.leftover), ([], [])
        )  # refused outright: nothing to stop


class AggregateBounds(Base):
    def test_scope_argv_carries_every_limit(self) -> None:
        argv = RUN.scope_argv("r-abc")
        self.assertEqual(argv[:4], [RUN.SYSTEMD_RUN, "--user", "--scope", "--quiet"])
        props = [argv[i + 1] for i, x in enumerate(argv) if x == "-p"]
        self.assertEqual(
            sorted(props),
            sorted(
                [
                    f"MemoryMax={RUN.SCOPE_MEMORY_MAX_BYTES}",
                    "MemorySwapMax=0",
                    "TasksMax=64",
                    "CPUQuota=100%",
                    "OOMPolicy=kill",
                ]
            ),
        )
        self.assertEqual(argv[-1], "--")
        self.assertIn("frostline-run-r-abc", argv)

    def test_a_real_scope_enforces_the_limits_MEASURED(self) -> None:
        probe = RUN.scope_probe()
        self.assertTrue(probe["ok"], probe)
        self.assertEqual(probe["limits"]["memory.max"], str(1 << 30))
        self.assertEqual(probe["limits"]["memory.swap.max"], "0")
        self.assertEqual(probe["limits"]["pids.max"], "64")
        self.assertEqual(probe["limits"]["cpu.max"], "100000 100000")

    def test_a_scope_that_does_not_take_the_limits_refuses(self) -> None:
        fake = Path(self.td.name) / "systemd-run"
        # starts "fine" and runs the probe with no limits applied: the read-back differs
        fake.write_text(
            '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n'
        )
        fake.chmod(0o755)
        with mock.patch.object(RUN, "SYSTEMD_RUN", str(fake)):
            probe = RUN.scope_probe()
        self.assertFalse(probe["ok"])
        self.assertIn("did not enforce", probe["error"])
        broken = Path(self.td.name) / "systemd-run2"
        broken.write_text(
            '#!/bin/sh\necho "Failed to connect to bus: No medium found" >&2\nexit 1\n'
        )
        broken.chmod(0o755)
        with mock.patch.object(RUN, "SYSTEMD_RUN", str(broken)):
            probe = RUN.scope_probe()
        self.assertFalse(probe["ok"])
        self.assertIn("Failed to connect to bus", probe["error"])

    def test_member_runs_are_capped_whatever_the_device_count(self) -> None:
        held = []
        for k in range(RUN.MAX_MEMBER_RUNS):
            locks, busy = RUN.acquire_run_locks(f"dev-{k}", 50, f"r-{k}")
            self.assertIsNotNone(locks, busy)
            held.append(locks)
        self.addCleanup(lambda: [h.release() for h in held])
        locks, busy = RUN.acquire_run_locks("dev-extra", 50, "r-x")
        self.assertIsNone(locks)
        self.assertEqual(busy, ("ceiling", RUN.MAX_MEMBER_RUNS))
        res = RUN.busy_result(
            "dev-extra", busy, lambda e, m, **d: dict(error=e, message=m, **d)
        )
        self.assertIn(
            f"at most {RUN.MAX_MEMBER_RUNS} concurrent runs per member",
            res["message"],
        )

    def test_run_capped_cuts_a_reply_by_size_and_by_time(self) -> None:
        out, rc, status = RUN.run_capped(
            [sys.executable, "-c", 'import sys; sys.stdout.write("x" * 5000)'],
            timeout=10,
            cap_bytes=1000,
        )
        self.assertEqual(status, "too-large")
        self.assertLessEqual(len(out), 1000)
        out, rc, status = RUN.run_capped(
            [sys.executable, "-c", 'import sys; sys.stdout.write("ok")'],
            timeout=10,
            cap_bytes=1000,
        )
        self.assertEqual((out, status, rc), (b"ok", "ok", 0))
        t0 = time.monotonic()
        out, rc, status = RUN.run_capped(
            [sys.executable, "-c", "import time; time.sleep(60)"], timeout=1
        )
        self.assertEqual(status, "timeout")
        self.assertLess(time.monotonic() - t0, 8)

    def test_a_reply_past_the_call_budget_is_a_failed_call_not_a_forward(self) -> None:
        def big(argv: list[str], rid: str) -> dict[str, Any]:
            return {"ok": True, "rows": ["x" * 1000] * 10, "pad": "y" * 100}

        with mock.patch.object(RUN, "MAX_CALL_REPLY_BYTES", 2000):
            b = RUN.Broker(big, run_id="r-t", journal=False)
            res = b.handle({"op": "rows"})
        self.assertEqual((res["ok"], res["error"]), (False, "budget"))
        self.assertIsNotNone(b.first_failure)

    def test_no_inner_call_starts_after_the_run_deadline(self) -> None:
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id="r-t", journal=False, deadline=time.monotonic() - 1)
        res = b.handle({"op": "rows"})
        self.assertEqual(res["error"], "timeout")
        self.assertEqual(cli.calls, [])

    def test_the_failure_lookup_is_charged_to_the_call_budget(self) -> None:
        def failing(argv: list[str], rid: str) -> dict[str, Any]:
            return (
                {"ok": False, "error": "not-found", "message": "no such label"}
                if "tap-label" in argv
                else {"ok": True, "rows": []}
            )

        b = RUN.Broker(failing, run_id="r-t", journal=False, max_calls=10)
        b.handle({"op": "tap", "args": {"label": "x"}})
        self.assertEqual(b.calls, 2)  # the call and the look it triggered


def _junk(rng: random.Random, depth: int = 0) -> object:
    kind = rng.randrange(14)
    if kind == 0:
        return rng.choice([10**400, -(10**400), 10**308, 2**64, -1, 0, 1, 2**31])
    if kind == 1:
        return rng.choice(
            [float("nan"), float("inf"), -float("inf"), 1e308, -0.0, 0.5, 1e-320]
        )
    if kind == 2:
        return rng.choice(
            [
                "\ud800",
                "a\udfffb",
                "x\x00y",
                "\x1b[2J",
                "é" * 300,
                "",
                " ",
                "-x",
                "../../etc",
                "\u2028",
                "a" * 70000,
            ]
        )
    if kind == 3:
        return rng.choice([True, False, None])
    if kind == 4 and depth < 4:
        return [_junk(rng, depth + 1) for _ in range(rng.randrange(4))]
    if kind == 5 and depth < 4:
        return {
            rng.choice(
                [
                    "x",
                    "y",
                    "label",
                    "text",
                    "ref",
                    "name",
                    "only",
                    "seconds",
                    "dir",
                    "env",
                    "ms",
                    "hold",
                    "action",
                    "query",
                    "tail",
                ]
            ): _junk(rng, depth + 1)
            for _ in range(rng.randrange(4))
        }
    return rng.choice(
        [
            "tap",
            "type",
            "swipe",
            "key",
            "rows",
            "tree",
            "look",
            "locate",
            "recipe",
            "svc",
            "take",
            "wait",
            "back",
            "@e1~s1",
            "all",
            "buttons",
            "start",
            "stop",
            "status",
            "logs",
            "a b",
            "Ω",
            "7",
        ]
    )


def _guest_envelope(rng: random.Random) -> object:
    ops = [
        "tap",
        "type",
        "swipe",
        "key",
        "back",
        "wait",
        "rows",
        "tree",
        "look",
        "locate",
        "recipe",
        "svc",
        "take",
        "exec",
        "add",
        7,
        None,
        [],
        "",
    ]
    if rng.random() < 0.15:
        return _junk(rng)  # not an envelope at all
    env = {"op": rng.choice(ops)}
    if rng.random() < 0.9:
        env["args"] = {
            rng.choice(
                (
                    "x",
                    "y",
                    "x1",
                    "y1",
                    "x2",
                    "y2",
                    "ms",
                    "label",
                    "text",
                    "ref",
                    "name",
                    "only",
                    "seconds",
                    "hold",
                    "count",
                    "timeout",
                    "wait",
                    "index",
                    "hold_ms",
                    "action",
                    "dir",
                    "env",
                    "query",
                    "tail",
                    "target",
                    "submit",
                    "via",
                    "labels",
                    "image",
                    "diff",
                    "all",
                    "compact",
                    "video",
                    "still",
                    "gone",
                    "contains",
                    "replace",
                )
            ): _junk(rng)
            for _ in range(rng.randrange(5))
        }
    if rng.random() < 0.1:
        env[rng.choice(("x", "status", "ok", "next"))] = _junk(rng)
    return env


class BrokerFuzz(Base):
    def test_every_envelope_is_charged_valid_or_not(self) -> None:
        cli = FakeDevice()
        for bad in (
            [],
            "str",
            7,
            None,
            {"op": "rows", "extra": 1},
            {"args": {}},
            {"op": 7},
        ):
            b = RUN.Broker(cli, run_id="r-t", journal=False, max_calls=5)
            self.assertFalse(b.handle(bad)["ok"])
            self.assertEqual(b.calls, 1, bad)
            self.assertEqual(len(b.trace), 1)
        self.assertEqual(cli.calls, [])
        # and a guest that keeps sending after its run failed is cut off, never answered forever
        b = RUN.Broker(cli, run_id="r-t", journal=False, max_calls=10**6)
        for _ in range(RUN.MAX_AFTER_FAILURE + 5):
            b.handle([])
        self.assertTrue(b.hangup)
        self.assertEqual(b.calls, 1)

    def test_fuzzed_envelopes_never_raise_and_never_reach_the_backend_malformed(
        self,
    ) -> None:
        rng = random.Random(20261121)
        reached = []

        def cli(argv: list[str], rid: str) -> dict[str, Any]:
            reached.append(argv)
            return {"ok": True, "rows": []}

        outcomes = set()
        for _ in range(4000):
            b = RUN.Broker(cli, run_id="r-t", device="d1", journal=False)
            try:
                reply = b.handle(_guest_envelope(rng))
            except BaseException as error:  # noqa: BLE001
                self.fail(f"handle raised {error!r}")
            self.assertIsInstance(reply, dict)
            self.assertIn("ok", reply)
            self.assertGreaterEqual(b.calls, 1)  # every envelope is charged
            outcomes.add(reply.get("error") if not reply["ok"] else "ok")
        self.assertIn("usage", outcomes)
        self.assertIn("ok", outcomes)
        for (
            argv
        ) in reached:  # whatever got through is plain, encodable text without NUL
            self.assertTrue(all(isinstance(x, str) for x in argv), argv)
            for x in argv:
                x.encode("utf-8")
                self.assertNotIn("\0", x)

    def test_numeric_and_unicode_conversion_errors_are_usage_not_crashes(self) -> None:
        cli = FakeDevice()
        for op, args in (
            ("tap", {"x": 10**400, "y": 1}),
            ("swipe", {"x1": 0, "y1": 0, "x2": -(10**400), "y2": 1}),
            ("tap", {"x": float("nan"), "y": 1}),
            ("tap", {"label": "a\ud800b"}),
            ("type", {"text": "\udfff"}),
            ("locate", {"query": "q\ud83d"}),
            ("take", {"action": "start", "seconds": 10**400}),
            ("wait", {"label": "x", "timeout": float("inf")}),
            ("key", {"name": "a", "count": 10**400}),
        ):
            b = RUN.Broker(cli, run_id="r-t", journal=False)
            res = b.handle({"op": op, "args": args})
            self.assertEqual((res["ok"], res["error"]), (False, "usage"), (op, args))
        self.assertEqual(cli.calls, [])

    def test_frames_of_random_bytes_are_a_validation_error_or_a_clean_close(
        self,
    ) -> None:
        rng = random.Random(99)
        for k in range(300):
            a, b = socket.socketpair()
            with contextlib.closing(a), contextlib.closing(b):
                kind = k % 6
                if kind == 0:
                    body = bytes(
                        rng.randrange(256) for _ in range(rng.randrange(1, 200))
                    )
                elif kind == 1:
                    body = (
                        b'{"op": "rows", "args": '
                        + b"[" * rng.randrange(1000, 5000)
                        + b"}"
                    )
                elif kind == 2:
                    body = b'{"op":"tap","args":{"x":' + b"9" * 6000 + b"}}"
                elif kind == 3:
                    body = '{{"op":"type","args":{{"text":"{}"}}}}'.format("\\ud800")
                    body = body.encode()
                elif kind == 4:
                    body = b'\xff\xfe{"op"}'
                else:
                    body = b'{"op":"rows","args":{}}'
                a.sendall(struct.pack("!I", len(body)) + body)
                a.shutdown(socket.SHUT_WR)
                try:
                    frame = RUN.recv_frame(b)
                except ValueError:
                    continue  # a validation error: the loop turns it into a protocol failure
                if kind in (0, 1, 4):
                    self.assertTrue(
                        frame is None
                        or isinstance(frame, (dict, list, int, float, str, bool))
                    )
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.sendall(struct.pack("!I", RUN.MAX_REQ_BYTES + 1))
            with self.assertRaises(ValueError):
                RUN.recv_frame(b)
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.sendall(b"\x00\x00")
            a.close()
            with self.assertRaises(
                ValueError
            ):  # a truncated header is a broken stream, not a close (goru review finding 6)
                RUN.recv_frame(b)
        for partial in (b'\x00\x00\x00\x10{"op"', b"\x00\x00\x00\x10"):
            a, b = socket.socketpair()
            with contextlib.closing(a), contextlib.closing(b):
                a.sendall(partial)
                a.close()
                with self.assertRaises(ValueError):  # a truncated body likewise
                    RUN.recv_frame(b)
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.close()
            self.assertIsNone(
                RUN.recv_frame(b)
            )  # a close at a frame boundary is the clean end

    def test_terminal_control_characters_are_escaped_for_display(self) -> None:
        shown = RUN.format_run_human(
            {
                "ok": False,
                "stdout": "a\x1b]0;owned\x07b\x1b[2J\n",
                "error": "script-error",
                "message": "x\x9b31m",
                "trace": [{"verb": "tap", "target": "\x1b[31m", "ms": 1.0, "ok": True}],
            }
        )
        for ch in ("\x1b", "\x07", "\x9b"):
            self.assertNotIn(ch, shown)
        self.assertIn("\\x1b", shown)
        self.assertIn("\n", shown)


if __name__ == "__main__":
    unittest.main()
