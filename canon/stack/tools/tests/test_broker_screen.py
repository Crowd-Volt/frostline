"""Pass broker frame calls through the installed caller route and framebuffer handler."""

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_client_main as client
import frostline_run as run
from test_flow_maestro import F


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
        png = F.png_bytes(bytes([200, 50, 50, 255]) * 16, w=4, h=4)
        firmware = {"state": "ready", "run": str(session), "id": "fixture"}
        body = bytes([200, 50, 50, 255]) * 16
        commands = []

        def cli(argv: list[str], _rid: str) -> dict[str, Any]:
            commands.append(list(argv))
            parsed = argv[argv.index("look") :]
            result = {}

            def handover(
                passthrough: list[str], *_args: object, **_kwargs: object
            ) -> None:
                nonlocal result
                result = F.cmd_look(
                    F.parser().parse_args(
                        [arg for arg in passthrough if arg != "--json"]
                    )
                )
                raise SystemExit(0)

            # Enter through the real installed-client look branch.
            with (
                mock.patch.object(client, "handover", side_effect=handover),
                mock.patch.object(client, "local_png", return_value=prior) as default,
                mock.patch.object(client.sys, "argv", ["frostline", "--json", *parsed]),
            ):
                with self.assertRaises(SystemExit) as stopped:
                    client.main()
                self.assertEqual(stopped.exception.code, 0)
                default.assert_not_called()
            return result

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
        with (
            mock.patch.object(F, "live_session", return_value=firmware),
            mock.patch.object(F, "frame_bytes", return_value=body),
            mock.patch.object(F, "interface_frame", return_value=(body, 4, 4)),
            mock.patch.object(F, "scene_orientation", return_value=1),
            mock.patch.object(F, "screen_rows", return_value=([], 1, {})),
            mock.patch.object(
                F,
                "get_tree",
                return_value={
                    "nodes": [
                        {"label": "Status", "c": [1, 1], "vis": True},
                        {"label": "Details", "c": [2, 2], "vis": True},
                    ]
                },
            ),
            mock.patch.multiple(F, STATE=state, SCREEN_W=4, SCREEN_H=4, STATUS_ROWS=1),
            mock.patch.object(F, "png_bytes", return_value=png) as encode,
        ):
            for _ in range(10):
                for operation in ("rows", "look"):
                    self.assertTrue(broker.handle({"op": operation})["ok"])
            encode.assert_not_called()
            attached = [
                broker.handle({"op": "look", "args": {"image": True}}) for _ in range(4)
            ]
            self.assertEqual(
                [x.get("image_attached", x.get("error")) for x in attached],
                [True, True, True, "image-budget"],
            )
            self.assertTrue(broker.handle({"op": "look"})["ok"])
            self.assertEqual(encode.call_count, 3)
        self.assertEqual(prior.read_bytes(), b"preserve")
        self.assertEqual(len(commands), 24)
        self.assertTrue(all("--broker-frame" in call for call in commands))
        self.assertEqual(list(session.glob("**/*")), [])
        self.assertEqual(list(spool.glob("**/*")), [])
        self.assertEqual(list(state.glob("**/*")), [])
