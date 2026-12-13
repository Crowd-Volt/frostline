"""The session store's client (frostline_sessions.py): compare-and-set merges, the fail-closed read, and the supervisor's write buffer
while the core is down (root ruling 1). The store is tests/session_store_fake.py, which has the core's exact merge semantics.

Run: cd canon/stack/tools/tests && PYTHONPATH=.. python3 -m unittest test_session_merge
"""

import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ["FROSTLINE_HOME"] = str(HERE.parent)
os.environ["FROSTLINE_STATE"] = scratch_dir(prefix="fl-sessions-")
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_sessions as SS  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from session_store_fake import session_store  # noqa: E402


class Merge(unittest.TestCase):
    def test_repin_survives_stale_parent_write(self) -> None:
        with session_store() as store:
            stale = dict(id="s", cpus=[0, 1, 2, 3], cpu_budget={"slots": 1})
            SS.write("d1", stale)
            self.assertTrue(
                SS.merge(
                    "d1",
                    dict(stale, cpus=[0, 1], cpu_budget={"slots": 2}),
                    ("cpus", "cpu_budget"),
                )
            )
            self.assertTrue(
                SS.merge("d1", dict(stale, supervisor_pid=123), ("supervisor_pid",))
            )
            self.assertEqual(
                store.get("d1"),
                dict(id="s", cpus=[0, 1], cpu_budget={"slots": 2}, supervisor_pid=123),
            )

    def test_expect_mismatch_writes_nothing(self) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s", state="relaunching", relaunch_t0=1))
            self.assertFalse(
                SS.merge(
                    "d1",
                    dict(id="s", state="ready"),
                    ("state",),
                    {"state": "relaunching", "relaunch_t0": 2},
                )
            )
            self.assertEqual((store.get("d1") or {})["state"], "relaunching")
            self.assertTrue(
                SS.merge(
                    "d1",
                    dict(id="s", state="ready"),
                    ("state",),
                    {"state": "relaunching", "relaunch_t0": 1},
                )
            )
            self.assertEqual((store.get("d1") or {})["state"], "ready")

    def test_another_session_or_no_row_is_not_written(self) -> None:
        with session_store() as store:
            self.assertFalse(SS.merge("d1", dict(id="s", state="ready"), ("state",)))
            SS.write("d1", dict(id="next", state="launching"))
            self.assertFalse(SS.merge("d1", dict(id="s", state="ended"), ("state",)))
            self.assertEqual(store.get("d1"), dict(id="next", state="launching"))

    def test_the_first_stop_asked_is_kept(self) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s"))
            SS.merge("d1", dict(id="s", stop_by={"who": "a"}), ("stop_by",))
            SS.merge("d1", dict(id="s", stop_by={"who": "b"}), ("stop_by",))
            self.assertEqual((store.get("d1") or {})["stop_by"], {"who": "a"})

    def test_two_writers_one_expect_only_one_wins(self) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s", state="standby"))

            def claim(who: str) -> bool:
                return SS.merge(
                    "d1",
                    dict(id="s", state="launching", owner=who),
                    ("state", "owner"),
                    {"state": "standby"},
                )

            self.assertEqual([claim("a"), claim("b")], [True, False])
            self.assertEqual((store.get("d1") or {})["owner"], "a")

    def test_write_session_is_the_compare_and_set(self) -> None:
        with session_store() as store:
            on_device(self, "d1")
            F.write_session(dict(id="s", state="relaunching", relaunch_t0=1))
            self.assertFalse(
                F.write_session(
                    dict(id="s", state="ready"),
                    fields=("state",),
                    expect={"relaunch_t0": 9},
                )
            )
            self.assertTrue(
                F.write_session(
                    dict(id="s", state="ready"),
                    fields=("state",),
                    expect={"relaunch_t0": 1},
                )
            )
            self.assertEqual((store.get("d1") or {})["state"], "ready")
            self.assertTrue((store.get("d1") or {})["boot_id"] or F._boot_id() is None)


def on_device(test: unittest.TestCase, name: str) -> None:
    """F.set_device(NAME) for this test only: the next module of the same process gets the core's device as it was"""
    patch = mock.patch.multiple(F, DEVICE=F.DEVICE, STATE=F.STATE, LAUNCH_LOCK=F.LAUNCH_LOCK)
    patch.start()
    test.addCleanup(patch.stop)
    F.set_device(name)


class FailClosed(unittest.TestCase):
    def test_a_core_that_does_not_answer_is_an_error_not_no_session(self) -> None:
        with session_store() as store:
            store.fail = True
            for call in (
                lambda: SS.read("d1"),
                SS.list_all,
                lambda: SS.write("d1", {"id": "s"}),
                lambda: SS.merge("d1", {"id": "s"}, ()),
            ):
                with self.assertRaises(SS.SessionStoreError):
                    call()
            on_device(self, "d1")
            with self.assertRaises(SS.SessionStoreError):
                F.read_session()

    def test_read_session_synthesises_an_orphan_without_writing_it(self) -> None:
        with session_store() as store:
            on_device(self, "d1")
            doc = dict(
                id="s",
                state="ready",
                supervisor_pid=2**22 + 7,
                boot_id=F._boot_id(),
                t_up=time.time() - 60,
            )
            SS.write("d1", doc)
            before = len(store.calls)
            s = F.read_session()
            self.assertEqual(
                (s["state"], s["orphaned"], s["previous_state"]),
                ("failed", True, "ready"),
            )
            self.assertEqual(
                store.get("d1"), doc
            )  # a read never mutates: the core's start reconcile records the verdict once
            self.assertEqual([c[0] for c in store.calls[before:]], ["get"])


class SupervisorBuffer(unittest.TestCase):
    def setUp(self) -> None:
        SS._buffer.clear()
        self.addCleanup(SS._buffer.clear)
        SS._held = None
        self.addCleanup(setattr, SS, "_held", None)

    def test_a_supervisor_keeps_reading_and_writing_while_the_core_is_down(
        self,
    ) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s", state="ready"))
            store.fail = True
            with self.assertRaises(SS.SessionStoreError):
                SS.read("d1")  # every other process fails closed
            store.fail = False
            SS.hold()
            self.assertEqual(SS.read("d1"), dict(id="s", state="ready"))
            store.fail = True
            self.assertEqual(SS.read("d1"), dict(id="s", state="ready"))
            SS.supervisor_merge("d1", "s", {"frames": 2})
            self.assertEqual(SS.read("d1"), dict(id="s", state="ready", frames=2))
            SS.boot_write("run1", {"a": 1})
            SS.boot_write("run1", {"a": 2})
            self.assertEqual([e[0] for e in SS._buffer], ["merge", "boot-put"])
            with self.assertRaises(SS.SessionStoreError):
                SS.read("never-read")
            store.fail = False
            self.assertEqual(SS.read("d1"), dict(id="s", state="ready", frames=2))
            self.assertEqual(SS._buffer, [])
            self.assertEqual(store.boots["run1"], {"a": 2})

    def test_writes_made_while_the_core_is_down_replay_in_order_at_the_next_write(
        self,
    ) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s", state="ready"))
            store.fail = True
            self.assertTrue(SS.supervisor_merge("d1", "s", {"frames": 1}))
            self.assertTrue(SS.supervisor_merge("d1", "s", {"frames": 2}))
            self.assertTrue(
                SS.supervisor_merge("d1", "s", {"state": "ended", "ended": 5})
            )
            self.assertEqual(store.get("d1"), dict(id="s", state="ready"))
            store.fail = False
            self.assertTrue(SS.supervisor_merge("d1", "s", {"frames": 3}))
            self.assertEqual(
                store.get("d1"), dict(id="s", state="ended", ended=5, frames=3)
            )
            self.assertEqual(SS._buffer, [])

    def test_a_replay_is_fenced_by_the_session_id(self) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="old", state="ready"))
            store.fail = True
            SS.supervisor_merge("d1", "old", {"state": "ended"})
            store.fail = False
            SS.write("d1", dict(id="new", state="launching"))
            self.assertFalse(SS.supervisor_merge("d1", "old", {"frames": 9}))
            self.assertEqual(store.get("d1"), dict(id="new", state="launching"))

    def test_a_refused_state_change_keeps_the_state_and_the_rest_and_never_blocks_the_queue(
        self,
    ) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s", state="ended"))
            with self.assertRaises(SS.TransitionRefused):
                SS.merge("d1", dict(id="s", state="ready"), ("state",))
            self.assertFalse(  # the state change was refused (reported); the rest is in
                SS.supervisor_merge("d1", "s", {"state": "failed", "reaped": 1})
            )
            store.fail = True
            SS.supervisor_merge("d1", "s", {"state": "stopping"})
            SS.supervisor_merge("d1", "s", {"frames": 4})
            store.fail = False
            self.assertTrue(SS.drain(1))
            self.assertEqual(
                store.get("d1"), dict(id="s", state="ended", reaped=1, frames=4)
            )

    def test_a_reexec_starts_from_the_workers_record_while_the_core_is_down(
        self,
    ) -> None:
        with session_store() as store:
            store.fail = True
            SS.hold("d1", dict(id="s", state="ready"), wait_s=0)
            self.assertEqual(SS.read("d1"), dict(id="s", state="ready"))
            SS.supervisor_merge("d1", "s", {"state": "ended"})
            self.assertFalse(SS.drain(0))
            self.assertTrue(SS._buffer)

    def test_a_step_that_cannot_reach_the_core_asks_to_be_retried(self) -> None:
        with session_store() as store:
            store.fail = True
            out = io.StringIO()
            with (
                mock.patch.object(SS.time, "monotonic", side_effect=[0, 61]),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(F._supervise_step("s", "app-exit"), 0)
            self.assertEqual(
                json.loads(out.getvalue()), {"event": "app-exit", "retry": True}
            )

    def test_an_app_exit_step_is_done_only_on_a_settled_end(self) -> None:
        # SEC-2578 I-b: a clean end read before the reap is not settled; the worker asks again when stderr.log changes (the real
        # receipt), and a settled end, failed or clean, ends the asking
        sid = f"s-step-done-{os.getpid()}"
        for app_exit, done in (
            ({"pid": 7, "exit_status": 0}, False),
            ({}, False),
            ({"pid": 7, "exit_status": 0, "settled": True}, True),
            ({"pid": 7, "exit_signal": "SIGSEGV", "settled": True}, True),
        ):
            out = io.StringIO()
            with (
                mock.patch.object(F.SS, "hold"),
                mock.patch.object(
                    F,
                    "read_session_raw",
                    side_effect=[
                        {"id": sid, "state": "ready"},
                        {"id": sid, "app_exit": app_exit},
                    ],
                ),
                mock.patch.object(F, "_record_dead_app") as record,
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(F._supervise_step(sid, "app-exit:7"), 0)
            self.assertEqual(record.call_args.kwargs, {"known_pid": 7})
            self.assertEqual(json.loads(out.getvalue()).get("done"), done, app_exit)

    def test_the_buffer_is_bounded_and_keeps_state_changes_over_progress(self) -> None:
        with session_store() as store:
            SS.write("d1", dict(id="s"))
            store.fail = True
            SS.supervisor_merge("d1", "s", {"state": "failed"})
            for n in range(SS.BUFFER_MAX * 2):
                SS.supervisor_merge("d1", "s", {"frames": n})
            self.assertEqual(len(SS._buffer), SS.BUFFER_MAX)
            self.assertIn("state", SS._buffer[0][2]["doc"])
            SS._buffer.clear()
            for _ in range(8):
                SS.supervisor_merge("d1", "s", {"blob": "x" * (SS.BUFFER_BYTES // 4)})
            self.assertLessEqual(len(SS._buffer), 4)

    def test_a_refused_write_is_dropped_and_the_session_still_ends(self) -> None:
        # REVIEW-1746 S1 (probe Q): a boot record buffered over an outage is then refused for good (too big, invalid).
        # It was retried for ever, every later write queued behind it, and the store kept `ready`.
        with session_store() as store:
            SS.write("d1", dict(id="s", state="ready"))
            SS.hold()
            SS.read("d1")
            store.fail = True
            self.assertTrue(SS.supervisor_merge("d1", "s", {"boot": {"big": 1}}))
            store.fail, store.refuse = False, ("boot", "usage")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertTrue(SS.supervisor_merge("d1", "s", {"state": "ended"}))
            self.assertIn("not written: boot", err.getvalue())
            self.assertEqual(store.get("d1"), dict(id="s", state="ended"))
            self.assertEqual((SS._buffer, SS.drain(0)), ([], True))
            self.assertEqual(SS.read("d1"), dict(id="s", state="ended"))

    def test_a_refused_field_reports_failure_and_the_rest_of_the_write_goes_in(
        self,
    ) -> None:
        nan = float("nan")
        for case, bad, refuse in (
            ("the store refuses it", {"boot": {"a": 1}}, ("boot", "usage")),
            ("not JSON", {"fps": nan}, None),
        ):
            for outage in (False, True):
                with self.subTest(case, outage=outage), session_store() as store:
                    SS.write("d1", dict(id="s", state="ready"))
                    store.fail, store.refuse = outage, refuse
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        wrote = SS.supervisor_merge(
                            "d1", "s", dict(bad, ended=5, state="ended")
                        )
                        self.assertEqual(wrote, outage)  # buffered, or refused now
                        store.fail = False
                        self.assertTrue(SS.drain(0))
                    self.assertEqual(
                        store.get("d1"), dict(id="s", state="ended", ended=5)
                    )
                    self.assertIn(f"not written: {next(iter(bad))}", err.getvalue())

    def test_a_core_that_is_full_or_restarting_is_waited_for(self) -> None:
        for code in ("busy", "deadline", "service_restarting"):
            with self.subTest(code), session_store() as store:
                SS.write("d1", dict(id="s", state="ready"))
                store.refuse = ("state", code)
                self.assertTrue(SS.supervisor_merge("d1", "s", {"state": "ended"}))
                self.assertEqual(len(SS._buffer), 1)
                store.refuse = None
                self.assertTrue(SS.drain(0))
                self.assertEqual((store.get("d1") or {})["state"], "ended")

    def test_a_boot_record_the_store_refuses_never_stops_the_supervisor(self) -> None:
        with session_store() as store:
            store.refuse = ("a", "usage")
            with self.assertRaises(SS.SessionRefused):
                SS.boot_write("run1", {"a": 1})  # everyone else is told
            SS.hold()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                SS.boot_write("run1", {"a": 1})
                store.fail = True
                SS.boot_write("run1", {"a": 2})
                store.fail = False
                self.assertTrue(SS.drain(0))
            self.assertEqual(SS._buffer, [])


class CoreCall(unittest.TestCase):
    def test_a_call_over_the_frame_limit_is_refused_not_an_outage(self) -> None:
        # the core hangs up on a longer call frame, which read as "did not answer": retried for ever
        with mock.patch.object(SSF.U, "CORE_SOCKET", "/nonexistent/core.sock"):
            for size, code in ((70_000, "usage"), (10, None)):
                with self.subTest(size), self.assertRaises(SSF.U.CoreCallError) as e:
                    SSF._core_call(
                        "_session", {"doc": "x" * size}, "the session store", "merge"
                    )
                self.assertEqual(
                    (e.exception.wire_code, e.exception.unreachable),
                    (code, code is None),
                )

    def test_the_live_callers_ask_the_store_for_live_records_only(self) -> None:
        # lab 5: 1,001 ended records, 0.2 s a full list, about 7 lists in every `up`: the store leaves them out
        replies = [{"sessions": {"a": {"id": "1", "state": "ready"}}, "next": "t1"}, {"sessions": {}}]
        with mock.patch.object(SSF.U, "core_call", side_effect=replies * 3) as call, \
                mock.patch.object(F, "supervisor_alive", return_value=True), mock.patch.object(F, "_boot_id", return_value=None):
            self.assertEqual([k for k, _ in F.live_sessions()], ["a"])
            self.assertEqual([k for k, _ in F._sessions_reserving()], ["a"])
            self.assertTrue(F._bg_fg_live())
        self.assertEqual([c.args[1]["action"] for c in call.call_args_list], ["live", "list"] * 3)

    def test_a_list_starts_over_when_its_snapshot_is_gone(self) -> None:
        replies = [
            {"sessions": {"a": {"id": "1"}}, "next": "t1"},
            {"expired": True},
            {"sessions": {"a": {"id": "2"}}, "next": "t2"},
            {"sessions": {"b": {"id": "3"}}},
        ]
        with mock.patch.object(SSF.U, "core_call", side_effect=replies) as call:
            self.assertEqual(SS.list_all(), {"a": {"id": "2"}, "b": {"id": "3"}})
        self.assertEqual(
            [c.args[1].get("device") for c in call.call_args_list],
            [None, "t1", None, "t2"],
        )


if __name__ == "__main__":
    unittest.main()
