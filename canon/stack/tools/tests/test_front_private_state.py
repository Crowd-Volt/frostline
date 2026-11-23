"""The existing front keeps files private and scoped to the launch."""

import hashlib
import os
import runpy
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FRONT = Path(__file__).resolve().parents[2] / "harness" / "metro-ws-front.py"


class FrontPrivateState(unittest.TestCase):
    def test_output_and_cache_are_private_with_umask_002(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.umask(0o002)
            self.addCleanup(os.umask, previous)
            for name in ("first", "second"):
                run = Path(tmp) / name
                run.mkdir(mode=0o700)
                log = run / "front.log"
                env = {"FRONT_EVENTS_FILE": str(run / "events.jsonl")}
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(sys, "argv", [str(FRONT), "0", "8081", str(log)]),
                ):
                    front = runpy.run_path(str(FRONT))
                self.assertEqual(Path(front["GZ_CACHE"]).parent, run)
                front["event"]("info", name)
                body = name.encode()
                front["BUNDLE_SHA256"].add(hashlib.sha256(body).hexdigest())
                self.assertIsNotNone(front["gzip_body"](body)[0])
                self.assertIn(name, log.read_text())
                for path in run.rglob("*"):
                    self.assertEqual(
                        stat.S_IMODE(path.stat().st_mode),
                        0o700 if path.is_dir() else 0o600,
                    )
