"""A session says why it is over. An app that ends by itself keeps its session for 60 s, so that it can be started again; nobody did,
the launch was taken down, and every command said "its --minutes (240) ran out" 48 minutes before they had.
Run: python3 -m unittest canon/stack/tools/tests/test_session_end_reason.py"""

import json
import os
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-end-"))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from frostline_commands import status as STATUS_STEP  # noqa: E402

NOW = 1798182415.0  # 2026-12-25 07:06:55 UTC
CRASH = {
    "pid": 70,
    "verified": True,
    "observed_at": "2026-12-25T07:05:48Z",
    "exit_signal": "SIGTRAP",
    "settled": True,
}


def session(**kw: object) -> dict[str, Any]:
    """the session of the run that showed it: up for 717 s of its 60 minutes, its app gone for 67 s, its frames gone too"""
    base = {
        "id": "s1",
        "state": "ready",
        "t_up": NOW - 717,
        "app_seconds": 3600,
        "bound_end": NOW + 2880,
        "frames": "/none",
        "app_exit": CRASH,
    }
    return {**base, **kw}


class EndReason(unittest.TestCase):
    def test_what_ended_the_session(self) -> None:
        again = [{"from_pid": 70, "pid": 71}]
        old = dict(CRASH, observed_at="2026-12-25T06:20:00Z")
        for name, s, want in (
            ("the app ended and nobody started it again", session(), FRU.APP_EXITED),
            (
                "it left by itself",
                session(app_exit={"pid": 70, "exit_status": 0}),
                FRU.APP_EXITED,
            ),
            (
                "an earlier app was started again, this one ended too",
                session(relaunches=[{"from_pid": 60, "pid": 70}]),
                FRU.APP_EXITED,
            ),
            (
                "it was started again, and something else ended the launch",
                session(relaunches=again),
                FRU.ENDED_EARLY,
            ),
            (
                "nothing says why, long before the limit",
                session(app_exit=None),
                FRU.ENDED_EARLY,
            ),
            ("the limit", session(app_exit=None, bound_end=NOW - 1), FRU.BOUND_REACHED),
            (
                "the limit, as far as the runner goes",
                session(app_exit=None, bound_end=NOW + 25),
                FRU.BOUND_REACHED,
            ),
            (
                "the limit, after a crash that was started again",
                session(relaunches=again, bound_end=NOW - 1),
                FRU.BOUND_REACHED,
            ),
            (
                "the limit, long after a crash the runner started again",
                session(app_exit=old, bound_end=NOW - 1),
                FRU.BOUND_REACHED,
            ),
            (
                "the app ended in the last minute",
                session(bound_end=NOW + 5),
                FRU.APP_EXITED,
            ),
            (
                "a record without its limit",
                session(app_exit=None, bound_end=None),
                FRU.ENDED_EARLY,
            ),
            ("a record that says nothing", {}, FRU.BOUND_REACHED),
        ):
            with self.subTest(name):
                self.assertEqual(FRU.end_reason(s, NOW), want)

    def test_an_app_that_was_started_again_is_not_the_one_that_ended(self) -> None:
        """a relaunch of an app that had ended by itself finds no process to name: its row says from_pid null"""
        crashed = NOW - 67
        again = [{"from_pid": None, "pid": 71, "t0": crashed + 5.2}]
        left = {"t0": crashed + 5.2, "phase": {}, "at": crashed + 60}
        last = [{"from_pid": None, "pid": 70, "t0": crashed - 9.5}]
        for name, s, want in (
            (
                "the limit, a minute after a crash that was relaunched",
                session(relaunches=again, bound_end=NOW - 1),
                FRU.BOUND_REACHED,
            ),
            (
                "something else ended the launch, long before its limit",
                session(relaunches=again),
                FRU.ENDED_EARLY,
            ),
            (
                "more relaunches since than the record keeps",
                session(
                    relaunches=[
                        {"from_pid": n, "pid": n + 1, "t0": crashed + n}
                        for n in range(80, 100)
                    ]
                ),
                FRU.ENDED_EARLY,
            ),
            (
                "the relaunch brought no app up",
                session(state="relaunching", relaunch_abandoned=left),
                FRU.RELAUNCH_LEFT,
            ),
            (
                "the app of the last relaunch ended",
                session(relaunches=last),
                FRU.APP_EXITED,
            ),
            (
                "it has the number of an app that was relaunched before",
                session(
                    relaunches=[
                        {"from_pid": 70, "pid": 71, "t0": crashed - 90},
                        {"from_pid": 71, "pid": 70, "t0": crashed - 9.5},
                    ]
                ),
                FRU.APP_EXITED,
            ),
            (
                "the app of the last relaunch ended, in the last minute",
                session(relaunches=last, bound_end=NOW + 5),
                FRU.APP_EXITED,
            ),
        ):
            with self.subTest(name):
                self.assertEqual(FRU.end_reason(s, NOW), want)

    def test_a_device_whose_server_died_says_so(self) -> None:
        """the app dies with it, and its record says that it ended: `look` blamed the app, and `status` the server"""
        died = {"pid": 5, "exit_signal": "SIGKILL", "t_run_s": 6.3, "generation": 1}
        for death, want in (
            (died, FRU.SERVER_DIED),
            (dict(died, teardown=True), FRU.APP_EXITED),
            (None, FRU.APP_EXITED),
        ):
            with self.subTest(death=death):
                run = Path(scratch_dir())
                (run / "result.json").write_text(json.dumps({"server_death": death}))
                with mock.patch.object(
                    FRU,
                    "read_guest_json",
                    side_effect=lambda p, *_: json.loads(Path(p).read_text()),
                ):
                    s = self.end(session(app={"display": "Hello"}, app_run=str(run)))
                self.assertEqual(s["reason"], want)
                message, extra = ERR.no_session(s, False)
                self.assertEqual(
                    (extra["why"], "nobody started it again" in message),
                    ("ended", False)
                    if want == FRU.SERVER_DIED
                    else ("app-ended", True),
                )

    def test_the_end_reads_the_relaunches_of_the_record(self) -> None:
        """the supervisor's own copy is from its last write: a relaunch since then is in the record alone"""
        s = session()
        now = dict(s, relaunches=[{"from_pid": None, "pid": 71, "t0": NOW - 60}])
        with mock.patch.object(F, "read_session_raw", return_value=now):
            self.assertEqual(self.end(s)["reason"], FRU.ENDED_EARLY)

    def end(self, s: dict[str, Any], stop: bool = False) -> dict[str, Any]:
        """the supervisor's own end of S, its launch already gone"""
        run = Path(scratch_dir())
        if stop:
            (run / "stop").write_text("")
        proc = mock.Mock()
        proc.poll.return_value = 0
        with (
            mock.patch.object(F, "_forward_dir", return_value=run),
            mock.patch.object(F, "reap_leftovers", return_value=([], [])),
            mock.patch.object(F, "release_dead_mounts"),
            mock.patch.object(F, "_frame_logs_finish", return_value={}),
            mock.patch.object(FRU, "unit_oom", return_value=False),
            mock.patch.object(F.time, "time", return_value=NOW),
        ):
            F._supervise_end(s, proc, run / "stop", lambda **kw: s.update(kw))
        return s

    def test_the_supervisor_writes_it_and_every_command_says_it(self) -> None:
        s = self.end(session(app={"display": "Hello"}))
        self.assertEqual(
            (s["state"], s["reason"], s["ended"]), ("ended", "app exited", NOW)
        )
        message, extra = ERR.no_session(s, False)
        self.assertIn(
            "Hello ended at 07:05:48 UTC (SIGTRAP); nobody started it again, and its device was put away 67 s later",
            message,
        )
        self.assertNotIn("--minutes", message)
        self.assertEqual(extra["why"], "app-ended")

    def test_a_down_and_a_reason_that_is_known_stay(self) -> None:
        self.assertEqual(self.end(session(), stop=True)["reason"], "down")
        self.assertEqual(
            self.end(session(reason=FRU.OOM_REASON))["reason"], FRU.OOM_REASON
        )

    def test_a_recording_says_in_words_why_its_session_is_over(self) -> None:
        """the words of the core's sessionWords (record.go)"""
        self.assertEqual(
            F.SESSION_END_WORDS,
            {
                "app exited": "the app had ended, and nobody started it again",
                "app bound reached": "its --minutes limit ran out",
                "bound": "its --minutes limit ran out",
                "down": "it was taken down (frostline down)",
            },
        )

    def test_the_words_are_the_ones_of_the_core(self) -> None:
        table = json.loads(
            (
                HERE.parent.parent / "go/domain/logs/testdata/after-its-app.json"
            ).read_text()
        )
        for case in table["cases"]:
            with self.subTest(case["name"]):
                device = case["device"] or None
                message, extra = ERR.no_session(case["record"], False, device)
                self.assertEqual(message, case["message"])
                said = {k: case[k] for k in ("next", "hint", "or")}
                self.assertEqual(extra["next"].said(device), said)
                self.assertEqual(
                    (extra["why"], extra["app_exit"]),
                    ("app-ended", case["record"]["app_exit"]),
                )

    def test_status_of_a_device_that_was_put_away(self) -> None:
        s = dict(
            session(app={"display": "Hello"}),
            state="ended",
            reason="app exited",
            ended=NOW,
            run=scratch_dir(),
        )
        with (
            mock.patch.object(F, "read_session", return_value=s),
            mock.patch.object(F, "supervisor_alive", return_value=False),
        ):
            out = STATUS_STEP.extras(
                F.CommandHost(vars(F))
            )  # the core answers from the record, and lays this over it
        self.assertNotIn(
            "state", out
        )  # it is `ended`, as the record says: an app that has gone from a session that is up is app-exited
        self.assertEqual(
            out["app_gone"],
            "the app (pid 70) exited while the session stayed up (SIGTRAP); nobody started it again, and its device was put away 67 s later",
        )
        said = ERR.settled(out, "d2")  # and no `relaunch`: it has nothing to start
        self.assertEqual(
            (said["next"], said["or"]),
            ("frostline --device d2 autopsy", ["frostline --device d2 up Hello"]),
        )

    def test_run_show_of_a_device_that_was_put_away(self) -> None:
        def show(**kw: object) -> dict[str, Any]:
            s = session(app={"display": "Hello"}, **kw)
            return dict(
                FRU.show(
                    scratch_dir(), s, "named", None, None, None, alive=False, now=NOW
                )
            )

        out = show(state="ended", reason="app exited", ended=NOW, runsh_exit=0)
        self.assertEqual(
            out["end"],
            {
                "cause": "the app (pid 70) exited while the session stayed up (SIGTRAP); nobody started it again, and its device was put away 67 s later",
                "why": "app-exited",
                "session_up": False,
                "launcher_exit": 0,
                "leftover": None,
                "reaped": None,
            },
        )
        self.assertEqual((out["state"], out["app_exit"]), ("ended", CRASH))
        self.assertNotIn("relaunch", str(out["next"].said(None)))
        self.assertEqual(
            show(state="ended", reason="down", ended=NOW)["end"]["cause"], "down"
        )

    def test_a_start_that_frostlines_own_check_ended_keeps_that_reason(self) -> None:
        """its launch is over some seconds later: neither did the app end by itself then, nor did nothing say why"""
        said = "Frostline ended it: its own check of the files a phone starts from failed: a file differs"
        for exit_ in (None, CRASH):
            with self.subTest(exit_):
                s = session(own_check="a file differs", app_exit=exit_)
                self.assertEqual(FRU.end_reason(s, NOW), said)
        ended = session(
            own_check="a file differs", state="ended", reason=said, ended=NOW
        )
        message, extra = ERR.no_session(ended, False)
        self.assertIn(said, message)
        self.assertEqual(extra["why"], "ended")
        again = session(own_check="a file differs", relaunches=[{"pid": 70}])
        self.assertEqual(FRU.end_reason(again, NOW), FRU.APP_EXITED)

    def test_an_app_that_frostlines_own_check_ended_after_its_start_is_told_so(
        self,
    ) -> None:
        """the check looks 20 s after a start, when `up` has long answered: `look`, `status` and `frostline review` said that the app had
        ended by itself"""
        s = session(app_exit=None, app_run="/none")
        written: dict[str, Any] = {}
        said = b'frostline-integrity revoked {"reason": "a file differs"}\nmore\n'
        ended = {"pid": 70, "exit_signal": "SIGTERM", "settled": True}
        with (
            mock.patch.object(F, "read_session_raw", return_value=s),
            mock.patch.object(F, "app_exit_scrubber", return_value=None),
            mock.patch.object(F, "controller_file", return_value=said) as controller,
            mock.patch.object(FRU, "app_exit", side_effect=lambda *a, **k: dict(ended)),
            mock.patch.object(FRU, "dead_app_pid", return_value=70),
            mock.patch.object(FRU, "pid_reaped", return_value=True),
        ):
            F._record_dead_app(s, lambda expect=None, **kw: written.update(kw))
            exit_ = dict(written["app_exit"])
            controller.return_value = b"an app that crashed\n"
            F._record_dead_app(s, lambda expect=None, **kw: written.update(kw))
        self.assertNotIn("killed_by", written["app_exit"])
        self.assertEqual(
            (exit_["killed_by"], exit_["own_check"]), ("own-check", "a file differs")
        )
        check = "Frostline ended it: its own check of the files a phone starts from failed: a file differs"
        gone = FRU.app_ended(70, exit_)
        self.assertEqual(
            gone["what"],
            "the app (pid 70) exited while the session stayed up (SIGTERM): " + check,
        )
        self.assertEqual((gone["why"], gone["killed_by"]), ("app-exited", "own-check"))
        self.assertEqual(gone["next"].said()["next"], "frostline doctor")
        self.assertEqual(FRU.end_reason(session(app_exit=exit_), NOW), check)
        # the runner's record of the device's host, which the check ended too, changes nothing
        for settled in (True, False):
            with (
                mock.patch.object(FRU, "stage_reap", return_value={"pid": 9}),
                mock.patch.object(FRU, "reap_is_watchdog", return_value=False),
            ):
                again = FRU.app_exit(
                    session(app_exit=dict(exit_, settled=settled), app_run="/none"), 70
                )
            self.assertEqual(again["killed_by"], "own-check")

    def test_status_says_who_ended_the_app_in_the_words_of_look_and_tap(self) -> None:
        """the table that Go's look, tap and wait are asked by (observeverbs.TestEveryReadSaysWhoEndedTheApp)"""
        table = HERE.parent.parent / "go/domain/observe/testdata/app-ends.json"
        ends = json.loads(table.read_text())
        self.assertGreaterEqual(len(ends), 4)
        for end in ends:
            with self.subTest(end["name"]):
                s = session(app_exit=dict(end["record"], settled=True), app_run="/none")
                with (
                    mock.patch.object(FRU, "dead_app_pid", return_value=70),
                    mock.patch.object(FRU, "app_exit", return_value=s["app_exit"]),
                ):
                    gone = FRU.app_gone(s)
                self.assertEqual(gone["why"], "app-exited")
                self.assertEqual(gone.get("killed_by", ""), end["killed_by"])
                self.assertIn(end["says"], gone["what"])
                if not end["killed_by"]:
                    self.assertNotIn("Frostline", gone["what"])
                self.assertEqual(gone["next"].said()["next"], end["next"])

    def test_the_time_of_a_record_is_read_as_utc(self) -> None:
        with mock.patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
            time.tzset()
            try:
                self.assertEqual(FRU.put_away_s(session(ended=NOW)), 67)
            finally:
                os.environ.pop("TZ")
                time.tzset()
        self.assertIsNone(FRU.put_away_s({"app_exit": CRASH, "ended": NOW - 600}))
        self.assertIsNone(
            FRU.put_away_s({"app_exit": {"observed_at": "yesterday"}, "ended": NOW})
        )


if __name__ == "__main__":
    unittest.main()
