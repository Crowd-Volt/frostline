"""Check validation and accounting at the legacy broker entry point."""

import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

import frostline_run as run
import frostline_serve as serve


class LegacyRoutes(unittest.TestCase):
    def test_motion_and_record_reserve_coerced_numeric_budgets(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, options, flag, amount in (
                ("motion", {"pos": ["start"], "mb": "64"}, "--mb=64", 64),
                (
                    "motion",
                    {"pos": ["stop"], "max-mb": "100.5"},
                    "--max-mb=100.5",
                    100.5,
                ),
                (
                    "record",
                    {"pos": ["out/r"], "max-mb": "100.5"},
                    "--max-mb=100.5",
                    100.5,
                ),
                ("record", {"pos": ["out/r"], "max-mb": "0"}, "--max-mb=512", 512),
            ):
                with (
                    self.subTest(name=name, options=options),
                    mock.patch.object(run, "artifact_root", return_value=root),
                    mock.patch.object(
                        serve, "room", return_value=nullcontext()
                    ) as room,
                    mock.patch.object(run.ART, "publish", return_value={}),
                ):
                    cli = mock.Mock(return_value={"ok": True})
                    broker = run.Broker(
                        cli,
                        run_id="fixture",
                        device="one",
                        journal=False,
                        token_policy={
                            "name": "test",
                            "hash": "f" * 64,
                            "scopes": ["drive"],
                        },
                    )
                    result = broker.handle(
                        {"op": "verb", "args": {"name": name, "args": options}}
                    )
                    self.assertTrue(result["ok"], result)
                    argv = cli.call_args.args[0]
                    self.assertEqual(
                        [word for word in argv if word.startswith(flag.split("=")[0])],
                        [flag],
                    )
                    self.assertGreaterEqual(
                        room.call_args.args[1], int(amount * (1 << 20))
                    )

    def test_device_and_scope_refuse_before_normalization(self) -> None:
        for device, scopes, name in (
            ("other", ["drive"], "motion"),
            ("one", ["install"], "motion"),
        ):
            with (
                self.subTest(device=device, scopes=scopes),
                mock.patch.object(run.VERBS, "normalized") as normalize,
            ):
                cli = mock.Mock()
                broker = run.Broker(
                    cli,
                    run_id="fixture",
                    device=device,
                    journal=False,
                    token_policy={"devices": ["one"], "scopes": scopes},
                )
                result = broker.handle(
                    {"op": "verb", "args": {"name": name, "args": {"mbb": "64"}}}
                )
                self.assertEqual(result["error"], "scope", result)
                self.assertNotIn("accepted", result)
                self.assertNotIn("did_you_mean", result)
                normalize.assert_not_called()
                cli.assert_not_called()

    def test_scoped_usage_hints_omit_admin_flags(self) -> None:
        cli = mock.Mock()
        for given, expected in (
            ("max-launche", "usage"),
            ("max-launches", "scope"),
            ("bisect", "scope"),
        ):
            with self.subTest(given=given):
                broker = run.Broker(
                    cli,
                    run_id="fixture",
                    device="one",
                    journal=False,
                    token_policy={"devices": ["one"], "scopes": ["drive"]},
                )
                result = broker.handle(
                    {"op": "verb", "args": {"name": "doctor", "args": {given: True}}}
                )
                self.assertEqual(result["error"], expected, result)
                hints = json.dumps([result.get("accepted"), result.get("did_you_mean")])
                self.assertNotIn("max-launches", hints)
                self.assertNotIn("bisect", hints)
        cli.assert_not_called()
