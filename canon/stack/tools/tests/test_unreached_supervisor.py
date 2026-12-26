"""A phone that no core can reach is never given to anybody, and a start that Frostline's own check ended says so.

MEASURED 2026-12-25 on a lab: the core was started again while a kept phone was starting. The supervisor's control channel was on its way
to the core that stopped, so nobody held it any more. The next `up` took that phone and said ok after 5 s; look, tap and the live view
answered "nothing serves this device's observer socket" from then on."""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS / "tests")]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-unreached-"))

import frostline_core as F  # noqa: E402
import frostline_guard as G  # noqa: E402
import test_warm_pool_r2 as R2  # noqa: E402
import test_warm_pool_review as REVIEW  # noqa: E402


def channel(test: unittest.TestCase) -> tuple[socket.socket, socket.socket]:
    """a control channel whose supervisor's end is this process's: (the core's end, the supervisor's)"""
    core, mine = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    test.addCleanup(core.close)
    test.addCleanup(mine.close)
    test.addCleanup(lambda: G._CTRL.clear())
    assert G.adopt_channel(str(mine.fileno())) == mine.fileno()
    return core, mine


class TheChannel(unittest.TestCase):
    def test_a_held_channel_is_not_lost_whoever_holds_it(self) -> None:
        core, _mine = channel(self)
        self.assertFalse(G.channel_lost())
        core.send(b"A")  # a message nobody has read yet is no end
        self.assertFalse(G.channel_lost())
        kept = os.dup(core.fileno())  # the unit's descriptor store, over a restart
        core.close()
        self.assertFalse(G.channel_lost())
        os.close(kept)
        self.assertTrue(G.channel_lost())

    def test_the_end_on_its_way_to_a_core_that_stops_is_lost(self) -> None:
        core, _mine = channel(self)
        to_core, step = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(step.close)
        socket.send_fds(step, [b"{}"], [core.fileno()])
        core.close()  # the step keeps no end
        self.assertFalse(G.channel_lost())  # the core may still take it
        to_core.close()  # it stopped before it did
        self.assertTrue(G.channel_lost())

    def test_a_supervisor_no_core_step_started_has_none_to_lose(self) -> None:
        self.assertIsNone(G.channel_fd())
        self.assertFalse(G.channel_lost())


class ALostSupervisor(unittest.TestCase):
    def started(self) -> tuple[list[dict[str, Any]], Path]:
        """cmd_supervise on a booting record: the record's updates, and the tracer's stop file"""
        box = REVIEW.T.Box(self)
        trace = box.root / "trace.stop"
        box.put(
            {
                "id": "sb-1",
                "state": "booting",
                "run": str(box.root / "run"),
                "standby": {"pool": {}},
                "readahead_trace_stop": str(trace),
            }
        )
        updates: list[dict[str, Any]] = []
        ns = REVIEW.box_ns(
            self,
            box,
            supervisor_merge=lambda _sid, _s, kw: updates.append(kw),
            _trace_abort=F._trace_abort,
        )
        ns["cmd_supervise"]("sb-1")
        return updates, trace

    def test_it_ends_before_anything_starts(self) -> None:
        core, _mine = channel(self)
        core.close()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        secrets = folder / "launch.json"
        secrets.write_text("{}")
        with mock.patch.dict(os.environ, FROSTLINE_LAUNCH_SECRETS=str(secrets)):
            updates, trace = self.started()
        self.assertFalse(secrets.exists())  # no runner comes to read and delete it
        self.assertEqual(
            [(u.get("state"), u.get("reason")) for u in updates],
            [("ended", G.CHANNEL_LOST)],
        )
        self.assertTrue(Path(str(trace) + ".abort").exists())  # its tracer ends too

    def standby(
        self, ready: bool, **record: object
    ) -> tuple[Any, list[dict[str, Any]], bool]:
        """the supervisor's standby phase of a phone whose core goes while it waits, or while it still boots"""
        core, _mine = channel(self)
        box = R2.Box(self)
        box.session.update(record)
        if ready:
            (box.ctl / "standby.ready").write_text(json.dumps({"processes": 7}))
        updates: list[dict[str, Any]] = []

        def update(expect: object = None, **kw: object) -> None:
            updates.append(kw)
            box.session.update(kw)

        lose = threading.Timer(0.3, core.close)
        lose.start()
        self.addCleanup(lose.join)
        began = time.monotonic()
        ends = lambda: time.monotonic() - began > 12  # noqa: E731  never the reason: the test's own end
        got = box.ns()["_supervise_standby"](
            dict(box.session), R2.FakeProc(ends), box.root / "stop", update
        )
        self.assertLess(time.monotonic() - began, 10)
        return box, updates, got

    def test_a_kept_phone_that_loses_its_core_is_ended(self) -> None:
        for ready, record in ((True, {}), (False, {"state": "booting"})):
            with self.subTest(ready=ready):
                box, _updates, got = self.standby(ready, **record)
                self.assertFalse(got)
                self.assertEqual(
                    (box.session["state"], box.session["reason"]),
                    ("stopping", "standby " + G.CHANNEL_LOST),
                )
                self.assertEqual(box.stopped, ["agent-1"])


class ACheckThatEndsAStart(unittest.TestCase):
    REASON = "resource view generation differs from its build identity"

    def said(self, stderr: str | None) -> str | None:
        raw = None if stderr is None else stderr.encode()
        with mock.patch.object(F, "controller_file", return_value=raw) as read:
            got = F.own_check_reason({"unit": "ios-linux-app-0123456789ab"})
        self.assertEqual(read.call_args.args[1], "app.stderr")
        self.assertTrue(read.call_args.kwargs["tail"])
        return got

    def test_its_words_are_read_from_the_runners_own_output(self) -> None:
        line = "frostline-integrity revoked " + json.dumps({"reason": self.REASON})
        self.assertEqual(
            self.said("starting\n" + line + "\nthe app ended\n"), self.REASON
        )
        self.assertIsNone(self.said("frostline-integrity resource-view {}\n"))
        self.assertIsNone(self.said("frostline-integrity revoked {\n"))
        self.assertIsNone(self.said(""))
        self.assertIsNone(self.said(None))  # no such file

    def words(self, own: str | None, **record: object) -> dict[str, Any]:
        with (
            mock.patch.object(F, "own_check_reason", return_value=own),
            mock.patch.object(F, "early_exit_loader_line", return_value=(None, None)),
        ):
            return F.no_picture_why({"ui_timeout": 60, **record})

    def test_the_record_names_the_check(self) -> None:
        got = self.words(self.REASON, app_exited_before_ui=1.0)
        self.assertEqual(got["own_check"], self.REASON)
        self.assertEqual(
            got["reason_ui"],
            "app exited before first UI: Frostline ended it: its own check of the files a phone starts from failed: "
            + self.REASON,
        )

    def test_the_app_is_not_said_to_have_ended_by_itself(self) -> None:
        # its process is gone too: without the check's words that would read as a crash of the app
        ended = {"app_exit": {"pid": 7, "exit_signal": 9}, "reason_ui": "the app ended"}
        with mock.patch.object(F, "_ended_before_picture", return_value=ended):
            self.assertNotIn(
                "app_exit", self.words(self.REASON, app_exited_before_ui=1.0)
            )
            self.assertEqual(self.words(None, app_exited_before_ui=1.0), ended)

    def ended_after_a_picture(self, own: str | None) -> dict[str, Any]:
        """the record of a start whose app was gone after its first picture and before the start was finished"""
        update = mock.Mock()
        exit_ = {"pid": 7, "exit_signal": "SIGTERM"}
        with (
            mock.patch.object(F, "own_check_reason", return_value=own),
            mock.patch.object(F, "_how_app_ended", return_value=exit_),
            mock.patch.object(F, "_keep_last_picture", return_value=None),
            mock.patch.object(F, "boot_breakdown", return_value={}),
            mock.patch.object(F, "phases", return_value={}),
            mock.patch.object(F.SS, "boot_write"),
            mock.patch.object(F, "supervise_tail", return_value=0),
        ):
            s = {"id": "s1", "app_seconds": 60, "app_run": "/none"}
            F._app_ended_at_start(
                s, mock.Mock(), Path("/none/stop"), update, Path("/none/s1"), 7
            )
        return dict(update.call_args.kwargs)

    def test_the_check_is_named_after_a_first_picture_too(self) -> None:
        # the check runs beside the start: on an idle machine the first picture comes before its answer
        got = self.ended_after_a_picture(self.REASON)
        self.assertEqual(got["own_check"], self.REASON)
        self.assertNotIn("app_exit", got)
        self.assertEqual(
            got["reason_ui"],
            "app exited right after its first picture: Frostline ended it: its own check of the files a phone starts from failed: "
            + self.REASON,
        )
        got = self.ended_after_a_picture(None)
        self.assertNotIn("own_check", got)
        self.assertEqual(got["app_exit"]["exit_signal"], "SIGTERM")

    def test_every_other_end_reads_as_before(self) -> None:
        self.assertEqual(
            self.words(None, app_exited_before_ui=1.0),
            {"reason_ui": "app exited before first UI"},
        )
        self.assertEqual(
            self.words(None, app_exited_before_ui=1.0, runner_error="it broke"),
            {"reason_ui": "app exited before first UI: runner: it broke"},
        )
        self.assertEqual(self.words(None), {"reason_ui": "no first UI within 60 s"})


if __name__ == "__main__":
    unittest.main()
