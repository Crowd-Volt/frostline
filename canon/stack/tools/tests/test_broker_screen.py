"""Account for the images Code Mode's look attaches, and never persist one."""

import base64
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_run as run  # noqa: E402


class ScreenReadAccounting(unittest.TestCase):
    def test_scoped_repeated_reads_and_image_exhaustion_never_persist_a_png(
        self,
    ) -> None:
        root = Path(
            self.enterContext(
                tempfile.TemporaryDirectory(prefix="fl-screen-accounting-")
            )
        )
        state = root / "state"
        session = root / "run"
        spool = root / "token-spool"
        for folder in (state, session, spool):
            folder.mkdir()
        prior = root / "existing-look.png"
        prior.write_bytes(b"preserve")
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(64)).decode()
        commands = []

        def cli(argv: list[str], _rid: str) -> dict[str, Any]:
            commands.append(list(argv))
            # The core's broker reply, as Code Mode's look gets it from the front.
            reply: dict[str, Any] = {
                "ok": True,
                "cmd": "look",
                "state": "ready",
                "w": 4,
                "h": 4,
                "verdict": "ok",
            }
            if "--only" in argv:
                return dict(reply, rows=[], gen=1, rows_total=0)
            reply["labels"] = [
                {"label": "Status", "x": 1, "y": 1},
                {"label": "Details", "x": 2, "y": 2},
            ]
            if "--inline-png" in argv:
                reply["png_b64"] = png
            return dict(reply, labels_total=2)

        broker = run.Broker(
            cli,
            run_id="r-screen",
            device="d2",
            journal=False,
            capture_images=True,
            token_policy={
                "scopes": ["drive"],
                "devices": ["d2"],
                "name": "screen",
                "hash": "5" * 64,
            },
        )
        for _ in range(10):
            for operation in ("rows", "look"):
                self.assertTrue(broker.handle({"op": operation})["ok"])
        self.assertFalse([call for call in commands if "--inline-png" in call])
        attached = [
            broker.handle({"op": "look", "args": {"image": True}}) for _ in range(4)
        ]
        self.assertEqual(
            [x.get("image_attached", x.get("error")) for x in attached],
            [True, True, True, "image-budget"],
        )
        self.assertTrue(broker.handle({"op": "look"})["ok"])
        self.assertEqual(len([call for call in commands if "--inline-png" in call]), 3)
        self.assertEqual(prior.read_bytes(), b"preserve")
        self.assertEqual(len(commands), 24)
        self.assertTrue(all("--broker-frame" in call for call in commands))
        self.assertEqual(list(session.glob("**/*")), [])
        self.assertEqual(list(spool.glob("**/*")), [])
        self.assertEqual(list(state.glob("**/*")), [])
