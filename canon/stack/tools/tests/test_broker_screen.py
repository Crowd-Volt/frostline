"""Account for the images Code Mode's look attaches, and never persist one."""

import base64
import random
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

    def test_scale_reaches_the_core_and_a_native_frame_is_attached_whole(self) -> None:
        # 3.5 MiB: over the 512 KiB of a 1x picture, and over 4 MiB once it is base64 in the core's reply.
        native = b"\x89PNG\r\n\x1a\n" + bytes(7 << 19)
        commands: list[list[str]] = []

        def cli(argv: list[str], _rid: str) -> dict[str, Any]:
            commands.append(list(argv))
            reply: dict[str, Any] = {
                "ok": True,
                "cmd": "look",
                "verdict": "ok",
                "labels": [{}, {}],
                "labels_total": 2,
            }
            if "--inline-png" in argv:
                reply.update(png_b64=base64.b64encode(native).decode(), image_scale=3)
            return reply

        def look(broker: run.Broker, **args: object) -> dict[str, Any]:
            return broker.handle({"op": "look", "args": args})

        broker = run.Broker(cli, run_id="r-native", journal=False, capture_images=True)
        reply = look(broker, image=True, scale="native")
        self.assertEqual(
            (reply["ok"], reply["image_attached"], reply["image_scale"]),
            (True, True, 3),
        )
        self.assertNotIn("png_b64", reply)
        self.assertIn("--scale=native", commands[-1])
        self.assertEqual(base64.b64decode(broker.images[0]["data"]), native)
        self.assertEqual(broker.image_reasons, [])
        self.assertTrue(look(broker, image=True, scale=1)["ok"])
        self.assertIn("--scale=1", commands[-1])
        # A frame over what an image API takes is shrunk, and the run says so: it is no longer at the scale asked for.
        import frostline_mcpimg as pictures

        native = pictures.REC.png(
            random.Random(1).randbytes(1206 * 2622 * 4), 1206, 2622, 1
        )
        reply = look(
            run.Broker(cli, run_id="r-big", journal=False, capture_images=True),
            image=True,
            scale="native",
        )
        self.assertTrue(reply["image_attached"])
        big = run.Broker(cli, run_id="r-big2", journal=False, capture_images=True)
        look(big, image=True, scale="native")
        self.assertEqual(
            big.image_reasons, [{"index": 1, "reason": "shrunk to 603x1311"}]
        )
        # With no picture asked for, the core gets the scale and answers as the CLI does.
        look(broker, scale="native")
        self.assertIn("--scale=native", commands[-1])
        self.assertNotIn("--inline-png", commands[-1])
        # A run that cannot receive images takes no native frame.
        blind = run.Broker(cli, run_id="r-blind", journal=False)
        reply = look(blind, image=True, scale="native")
        self.assertEqual(
            (reply["image_attached"], reply["image_reason"]),
            (False, run.NO_IMAGE_CHANNEL),
        )
        self.assertNotIn("--scale=native", commands[-1])
