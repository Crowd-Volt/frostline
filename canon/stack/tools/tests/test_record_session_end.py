"""The founder's agent (11-19): its session ended (the --minutes limit) just after a background record started. The recorder
kept saying "recording" with presented 0, and every later `record --stop` ended in "Service failed; output stage retained" with
an empty folder. Now a take notices that its session is over, ends with the frames it has and says why; a recorder that died
without a summary is answered from what is on disk; a failed stop carries the service's own reason.
Run: python3 -m unittest canon/stack/tools/tests/test_record_session_end.py"""

import contextlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-rse-"))
sys.dont_write_bytecode = True
import frostline_record as REC  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from test_record import FakeCompositor  # noqa: E402
from test_record_live import FakeDisplayHost, shot  # noqa: E402

GONE = {"state": "ended", "reason": "its --minutes limit ran out", "ended_unix": 1234.5}


class EndsWhenTheSessionDoes(unittest.TestCase):
    def after(self, seconds):
        t0 = time.monotonic()
        return lambda: GONE if time.monotonic() - t0 >= seconds else None

    def test_the_composed_recorder_ends_with_its_frames(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / "frames", Path(d) / "out"
            fr.mkdir()
            FakeCompositor(fr, 400, 0.01).start()
            t0 = time.monotonic()
            summ = REC.Recorder(fr, out, 60.0, ended=self.after(1.2)).run()
            self.assertLess(time.monotonic() - t0, 8)  # not the 60 s it was asked for
            self.assertEqual(
                (summ["ended_by"], summ["session_ended"]), ("session-ended", GONE)
            )
            self.assertGreater(summ["frames"], 1)
            self.assertEqual(
                len(list((out / "frames").glob("*.png"))), summ["frames"]
            )  # the frames it had are kept
            live = json.loads((out / "live.json").read_text())
            self.assertEqual(
                (live["state"], live["session_ended"]), ("session-ended", GONE)
            )

    def test_the_native_recorder_ends_with_its_frames(self):
        saved, REC.ffmpeg = REC.ffmpeg, lambda: None
        self.addCleanup(lambda: setattr(REC, "ffmpeg", saved))
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / "frames", Path(d) / "host", Path(d) / "out"
            fr.mkdir()
            FakeDisplayHost(fr, 300, 0.1).start()
            t0 = time.monotonic()
            summ = REC.NativeRecorder(
                fr, host, out, 60.0, first_frame=shot, ended=self.after(1.5)
            ).run()
            self.assertLess(time.monotonic() - t0, 12)
            self.assertEqual(
                (summ["ended_by"], summ["session_ended"]), ("session-ended", GONE)
            )
            self.assertGreaterEqual(summ["frames"], 1)
            self.assertEqual(
                json.loads((out / "live.json").read_text())["state"], "session-ended"
            )

    def test_no_frame_at_all_is_a_plain_statement_not_a_still_screen(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / "frames", Path(d) / "host", Path(d) / "out"
            fr.mkdir()
            FakeDisplayHost(fr, 0, 0)
            with self.assertRaises(REC.SessionEndedEmpty) as e:
                REC.NativeRecorder(fr, host, out, 30.0, ended=self.after(0.0)).run()
            self.assertEqual(e.exception.info, GONE)

    def test_a_check_that_raises_never_ends_a_take(self):
        def broken():
            raise OSError("session file unreadable")

        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / "frames", Path(d) / "out"
            fr.mkdir()
            FakeCompositor(fr, 20, 0.01).start()
            summ = REC.Recorder(fr, out, 0.5, ended=broken).run()
            self.assertNotIn("session_ended", summ)


class Cli(unittest.TestCase):
    def setUp(self):
        import frostline_core as F

        self.F = F

    def sessions(self, rows, alive=True):
        for i, row in enumerate(rows):
            SSF.STORE.put("s%d" % i, row)
        return contextlib.nullcontext(), mock.patch.object(
            self.F, "supervisor_alive", lambda s: alive
        )

    def test_session_end_info(self):
        F = self.F
        for rows, alive, want in (
            ([{"id": "a", "state": "ready"}], True, None),
            (
                [
                    {
                        "id": "a",
                        "state": "ended",
                        "reason": "app bound reached",
                        "ended": 5.0,
                    }
                ],
                False,
                ("ended", "its --minutes limit ran out"),
            ),
            (
                [{"id": "a", "state": "ended", "reason": "down"}],
                False,
                ("ended", "it was taken down (frostline down)"),
            ),
            (
                [{"id": "a", "state": "ready"}],
                False,
                ("orphaned", "its supervisor stopped"),
            ),
            ([{"id": "other", "state": "ready"}], True, None),
        ):  # a session no file holds cannot be watched
            with self.subTest(rows=rows, alive=alive):
                p1, p2 = self.sessions(rows, alive)
                with p1, p2:
                    got = F.session_end_info("a")
                if want is None:
                    self.assertIsNone(got)
                else:
                    self.assertEqual(got["state"], want[0])
                    if want[1]:
                        self.assertEqual(got["reason"], want[1])
        self.assertIsNone(F.session_end_info(None))

    def test_a_dead_app_ends_the_take_with_its_cause(self) -> None:
        """dj-field B14: the session stayed up but its app was killed (our render watchdog): the take stops and says so"""
        F = self.F
        gone = {
            "why": "app-exited",
            "killed_by": "render-watchdog",
            "what": "the app (pid 5) exited: Frostline's render watchdog killed it",
            "next": "x",
        }
        p1, p2 = self.sessions([{"id": "a", "state": "ready"}], True)
        import frostline_runs as FRU

        with p1, p2, mock.patch.object(FRU, "app_gone", return_value=gone):
            got = F.session_end_info("a")
        self.assertEqual(
            (got["state"], got["killed_by"]), ("app-exited", "render-watchdog")
        )
        self.assertIn("render watchdog", got["reason"])
        p1, p2 = self.sessions([{"id": "a", "state": "ready"}], True)
        with p1, p2, mock.patch.object(FRU, "app_gone", return_value=None):
            self.assertIsNone(F.session_end_info("a"))

    def test_the_take_note_names_a_dead_app(self) -> None:
        import frostline_record as REC

        n = REC.session_ended_note(
            {
                "seconds": 12.25,
                "frames": 300,
                "session_ended": {
                    "state": "app-exited",
                    "reason": "Frostline's render watchdog killed it",
                    "killed_by": "render-watchdog",
                },
            }
        )
        self.assertTrue(
            n["note"].startswith(
                "the app stopped after 12.2 app s (Frostline's render watchdog killed it): the take stopped"
            )
        )
        self.assertEqual(n["killed_by"], "render-watchdog")
        n = REC.session_ended_note(
            {
                "seconds": 3,
                "frames": 2,
                "session_ended": {"state": "ended", "reason": "down"},
            }
        )
        self.assertTrue(
            n["note"].startswith("the device session ended after 3.0 app s (down)")
        )
        self.assertNotIn("killed_by", n)

    def test_a_device_started_again_or_removed_ends_the_watch(self):
        F = self.F
        SSF.STORE.put("d1", {"id": "a", "state": "ready"})
        with mock.patch.object(F, "supervisor_alive", lambda s: True):
            watch = F.session_watch("a")
            self.assertIsNone(watch())
            SSF.STORE.put(
                "d1", {"id": "b", "state": "ready"}
            )  # another up on the same device
            self.assertEqual(watch()["state"], "gone")
            SSF.STORE.docs.pop("d1")  # the record removed
            self.assertEqual(watch()["state"], "gone")
            self.assertIsNone(F.session_watch("never-held")())

    def test_a_core_that_cannot_be_reached_never_ends_a_take(self) -> None:
        # REVIEW-1746 S3 (ruling 1): during a core restart the end check read "the record is gone" and ended the take
        # of a device that was still up. Only the store's answer ends one.
        F = self.F
        SSF.STORE.put("d1", {"id": "a", "state": "ready"})
        with mock.patch.object(F, "supervisor_alive", lambda s: True):
            watch = F.session_watch("a")
            SSF.STORE.fail = True
            self.assertIsNone(watch())
            self.assertIsNone(F.session_end_info("a"))  # the record's home unknown too
            SSF.STORE.fail = False
            self.assertIsNone(watch())
            SSF.STORE.put("d1", {"id": "a", "state": "ended", "reason": "down"})
            self.assertEqual(watch()["state"], "ended")

    def authority(self, **host: object) -> tuple:
        from frostline_commands import capture

        F = self.F
        SSF.STORE.put("d1", {"id": "a", "state": "ready"})
        F.set_device("d1")
        base: dict[str, object] = dict(
            SS=F.SS,
            DEVICE="d1",
            Fail=F.Fail,
            USERS=SimpleNamespace(multi_user=lambda: True),
            require_read=lambda s, device: s,
            read_session_raw=F.read_session_raw,
        )
        base.update(host)
        fake: Any = SimpleNamespace(**base)  # the parts of Host the check uses
        check = capture._take_authority(fake, {"id": "a"}, None)
        return check, F

    def test_a_take_keeps_recording_while_the_stores_cannot_be_reached(self) -> None:
        # ... and so did the take's own per-frame authorization: both stores raised through it and aborted the take
        owners = SSF.U.OwnerStoreError(5, "the ownership store did not answer")
        up = [False]

        def require_read(session: dict, device: str) -> dict:
            if not up[0]:
                raise owners
            return session

        check, F = self.authority(require_read=require_read)
        SSF.STORE.fail = True
        check()  # mid-take: no answer is not a refusal
        up[0] = True
        check()
        SSF.STORE.fail, SSF.STORE.fail_for = False, 3
        with mock.patch.object(F.SS.time, "sleep") as slept:
            check(wait=True)  # the start and the end of a take need a real answer
        self.assertEqual(slept.call_count, 3)
        SSF.STORE.put("d1", {"id": "b", "state": "ready"})
        with self.assertRaises(F.Fail):  # the store's answer still ends it
            check()

    def test_a_take_gives_up_on_a_core_that_stays_down_past_the_bound(self) -> None:
        check, F = self.authority()
        SSF.STORE.fail = True
        clock = [100.0]
        with mock.patch.object(F.SS.time, "monotonic", lambda: clock[0]):
            check()
            clock[0] += F.SS.RESUME_WAIT_S - 1
            check()
            clock[0] += 2
            with self.assertRaises(F.Fail) as failed:
                check()
        self.assertEqual(failed.exception.kind, "session")
        refused = SSF.U.OwnerStoreError(5, "the ownership store refused get run")
        refused.wire_code = "denied"

        def deny(session: dict, device: str) -> dict:
            raise refused

        check, F = self.authority(require_read=deny)
        with self.assertRaises(SSF.U.OwnerStoreError):  # a refusal is an answer
            check()

    def test_the_clients_failure_carries_the_services_reason(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "frostline_client_rse", HERE / "frostline_client_main.py"
        )
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        data = b'{"ok": false, "cmd": "record", "error": "ownership", "message": "stop timed out after 60 s (the recorder said recording, 1 frames written, 534.0 host s); retain recording"}\n'
        self.assertIn(
            "(ownership: stop timed out after 60 s (the recorder said recording",
            client.service_reason(data),
        )
        self.assertEqual(client.service_reason(b"plain text\n"), "")
        self.assertEqual(client.service_reason(b'{"ok": true}\n'), "")


if __name__ == "__main__":
    unittest.main()
