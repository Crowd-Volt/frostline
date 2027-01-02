"""Real stop decisions, bounded owned workers, no native runtime or unrelated signals."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import frostline_record as R
from _recording import completed  # noqa: E402
from _scratch import run_folder_tmp
from test_flow_maestro import F

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class Identity(unittest.TestCase):
    def setUp(self) -> None:
        # the recorder child processes run against the shared fake session store
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "FL_FAKE_SESSIONS": os.path.join(
                        self.enterContext(tempfile.TemporaryDirectory()),
                        "fake-sessions.json",
                    ),
                    "PYTHONPATH": str(Path(__file__).resolve().parent / "fake_core"),
                },
            )
        )

    @contextmanager
    def worker(self, out, marker=False):
        code = """import json,os,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[2])
import frostline_record as R
out=Path(sys.argv[1]); ident={'session':'original','run':'/original/run','frames':'/original/frames'}
(out/'session.json').write_text(json.dumps(ident))
(out/'recorder.pid').write_text(str(os.getpid()))
R.publish_identity(out,ident)
(out/'ready').touch()
end=time.monotonic()+15
while time.monotonic()<end:
 if sys.argv[3]=='True' and (out/'stop').exists():
  (out/'summary.json').write_text(json.dumps({'kept':1,'session':'original'}))
  R.complete_identity(out)
  break
 time.sleep(.01)
"""
        p = subprocess.Popen(
            [
                sys.executable,
                "-c",
                code,
                str(out),
                str(Path(R.__file__).parent),
                str(marker),
            ]
        )
        try:
            import time

            end = time.monotonic() + 5
            while not (out / "ready").exists() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue((out / "ready").exists())
            yield p
        finally:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=5)

    def test_the_receipt_names_the_process_by_its_inode(self) -> None:
        """what a stop knows it by where /proc hides it (the Go core's recording_linux.go)"""
        import frostline_sessions as SS

        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with self.worker(out) as p:
            receipt = json.loads((out / "recorder-identity.json").read_text())
            self.assertEqual(receipt["pid"], p.pid)
            self.assertEqual(receipt["ino"], SS.pidfs_inode(p.pid))

    def test_capture_and_encoding_publication_failures(self):
        import struct
        from types import SimpleNamespace

        update = R.Live.update

        def stop_at_a_picture(
            live: R.Live, state: str, frames: int, *a: object, **k: object
        ) -> None:
            update(live, state, frames, *a, **k)
            if frames:
                (live.path.parent / "stop").touch()

        for failure in ("identity", "encode", "complete", None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                frames = root / "frames"
                frames.mkdir()
                out = root / "take"
                (frames / "display.rgba").write_bytes(b"\0" * (40 * 30 * 4))
                present = bytearray(4096)
                struct.pack_into(
                    "<IIQQQddIIII",
                    present,
                    0,
                    R.MAGIC,
                    1,
                    0,
                    1,
                    0,
                    0.0,
                    0.0,
                    40,
                    30,
                    1,
                    0,
                )
                (frames / "display.present").write_bytes(present)
                args = SimpleNamespace(
                    stop=False,
                    region=None,
                    seconds=10,  # stopped at its first picture
                    scale="native",
                    out=str(out),
                    max_mb=1,
                    background=False,
                    raw=False,
                    video=True,
                    no_audio=True,
                    layers=False,
                    slowmo=None,
                    strip=False,
                )
                state = {
                    "id": "actual",
                    "run": str(root / "run"),
                    "frames": str(frames),
                }
                from contextlib import ExitStack

                with ExitStack() as stack:
                    stack.enter_context(
                        patch.object(R.Live, "update", stop_at_a_picture)
                    )
                    stack.enter_context(
                        patch.object(R, "ffmpeg", return_value="synthetic")
                    )
                    stack.enter_context(
                        patch.object(
                            R,
                            "encode",
                            side_effect=OSError("encode failed")
                            if failure == "encode"
                            else None,
                            return_value={"encode_status": "complete"},
                        )
                    )
                    if failure in ("identity", "complete"):
                        stack.enter_context(
                            patch.object(
                                R,
                                "publish_identity"
                                if failure == "identity"
                                else "complete_identity",
                                side_effect=OSError("publication failed"),
                            )
                        )
                    if failure:
                        with self.assertRaises(OSError):
                            F.cmd_record(args, session=state)
                    else:
                        F.cmd_record(args, session=state)
                if failure == "identity":
                    self.assertFalse((out / "summary.json").exists())
                    self.assertTrue((out / "session.json").exists())
                    before = {
                        p.name: p.read_bytes() for p in out.iterdir() if p.is_file()
                    }
                    with self.assertRaises(F.Fail):
                        F.cmd_record(args, session=dict(state, id="replacement"))
                    self.assertEqual(
                        before,
                        {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()},
                    )
                else:
                    self.assertTrue((out / "summary.json").exists())
                    self.assertEqual(completed(out), failure is None)
                    self.assertEqual(
                        json.loads((out / "recorder-identity.json").read_text())[
                            "session"
                        ]["session"],
                        "actual",
                    )

    def test_foreground_refuses_partial_and_legacy_evidence(self):
        from types import SimpleNamespace

        for name in (
            "recorder.pid",
            "session.json",
            "frames.raw",
            "recording-complete.json",
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                out = Path(d)
                (out / name).write_bytes(b"original evidence")
                args = SimpleNamespace(
                    stop=False,
                    region=None,
                    seconds=0.02,
                    scale="native",
                    out=str(out),
                    max_mb=1,
                    background=False,
                    raw=False,
                    video=False,
                    layers=False,
                    slowmo=None,
                    strip=False,
                )
                with self.assertRaises(F.Fail):
                    F.cmd_record(
                        args,
                        session={
                            "id": "replacement",
                            "run": "/new",
                            "frames": "/new/frames",
                        },
                    )
                self.assertEqual((out / name).read_bytes(), b"original evidence")
                self.assertEqual({p.name for p in out.iterdir()}, {name})

    def test_background_worker_publishes_own_identity(self):
        import struct
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            frames = root / "fb"
            frames.mkdir()
            out = root / "take"
            (frames / "display.rgba").write_bytes(bytes(40 * 30 * 4))
            present = bytearray(4096)
            struct.pack_into(
                "<IIQQQddIIII", present, 0, R.MAGIC, 1, 0, 1, 0, 0.0, 0.0, 40, 30, 1, 0
            )
            (frames / "display.present").write_bytes(present)
            args = SimpleNamespace(
                stop=False,
                region=None,
                seconds=5,
                scale="native",
                out=str(out),
                max_mb=1,
                background=True,
                raw=False,
                video=False,
                no_audio=True,
                layers=False,
                slowmo=None,
                strip=False,
                core_record_words=[],
            )
            state = {"id": "original", "run": str(root / "run"), "frames": str(frames)}
            code = """import sys,json
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
import frostline_core as F
F.cmd_record(SimpleNamespace(**json.loads(sys.argv[2])),session=json.loads(sys.argv[3]))
"""
            popen = subprocess.Popen
            children = []

            def launch(argv, **kw):
                child_args = dict(vars(args), background=False)
                child = popen(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        code,
                        str(Path(R.__file__).parent),
                        json.dumps(child_args),
                        json.dumps(state),
                    ],
                    **kw,
                )
                children.append(child)
                return child

            try:
                import time

                def wait_for(
                    what: str, cond: Callable[[], bool], seconds: float
                ) -> None:
                    deadline = time.monotonic() + seconds
                    while not cond():
                        self.assertIsNone(children[0].poll(), what)
                        self.assertLess(time.monotonic(), deadline, what)
                        time.sleep(0.01)

                with patch.object(F.subprocess, "Popen", side_effect=launch):
                    result = F.cmd_record(args, session=state)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["pid"], children[0].pid)
                # the worker's start (a Python process under a test runner's load) is not what this tests: 60 s bounds a hang only.
                # At 3 % of a CPU it ran past the 5 s the background parent waits before it answers (12-11: 3.4-5.0 s more), and the
                # parent then answers ok with the live worker's pid before the worker has published its identity.
                wait_for(
                    "the worker publishes its identity",
                    lambda: (out / "recorder-identity.json").exists(),
                    60,
                )
                self.assertEqual(
                    int((out / "recorder.pid").read_text()), children[0].pid
                )
                self.assertEqual(
                    json.loads((out / "recorder-identity.json").read_text())["pid"],
                    children[0].pid,
                )
                # A frames directory is created before capture. This case tests
                # normal capture, so wait for an actual frame before stopping.
                wait_for(
                    "the worker writes a frame",
                    lambda: bool(list((out / "frames").glob("*.png"))),
                    3,
                )
                # Retrieve after child exit: a parent is responsible for reaping
                # its own test child, unlike the orphaned production worker.
                (out / "stop").touch()
                self.assertEqual(children[0].wait(timeout=8), 0)
                self.assertTrue(completed(out))
                self.assertGreater(
                    json.loads((out / "summary.json").read_text())["kept"], 0
                )
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=5)

    def test_stop_before_capture_is_preserved_and_prevents_frames(self):
        import struct
        from types import SimpleNamespace

        for timing in ("before-start", "during-identity"):
            with self.subTest(timing=timing), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                frames = root / "fb"
                frames.mkdir()
                out = root / "take"
                out.mkdir()
                (frames / "display.rgba").write_bytes(bytes(40 * 30 * 4))
                present = bytearray(4096)
                struct.pack_into(
                    "<IIQQQddIIII",
                    present,
                    0,
                    R.MAGIC,
                    1,
                    0,
                    1,
                    0,
                    0.0,
                    0.0,
                    40,
                    30,
                    1,
                    0,
                )
                (frames / "display.present").write_bytes(present)
                args = SimpleNamespace(
                    stop=False,
                    region=None,
                    seconds=0.2,
                    scale="native",
                    out=str(out),
                    max_mb=1,
                    background=False,
                    raw=False,
                    video=False,
                    no_audio=True,
                    layers=False,
                    slowmo=None,
                    strip=False,
                )
                marker = out / "stop"
                publish = R.publish_identity

                def stopped(*a):
                    marker.write_text("requested before capture")
                    return publish(*a)

                if timing == "before-start":
                    marker.write_text("requested before capture")
                with patch.object(
                    R,
                    "publish_identity",
                    side_effect=stopped if timing == "during-identity" else publish,
                ):
                    result = F.cmd_record(
                        args,
                        session={
                            "id": "original",
                            "run": str(root / "run"),
                            "frames": str(frames),
                        },
                    )
                self.assertEqual(result["kept"], 0)
                self.assertFalse(result["ok"])
                self.assertEqual(marker.read_text(), "requested before capture")
                self.assertEqual(
                    json.loads((out / "frames.json").read_text())["frames"], []
                )
                self.assertTrue(completed(out))

    def test_session_schema(self):
        import frostline_audio as A

        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(A, "find", return_value=None),
        ):
            for state, expected in (
                ({"id": "actual", "session": "old"}, "actual"),
                ({"session": "legacy"}, "legacy"),
                ({}, None),
            ):
                self.assertEqual(F._record_identity(state, d)["session"], expected)


if __name__ == "__main__":
    unittest.main()
