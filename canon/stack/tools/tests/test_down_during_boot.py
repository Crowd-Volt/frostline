"""A `down` during boot meets records at every stage of a launch: each is judged by what it can have left behind."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_shutdown as S
from _names import STATE_RUN_DIR


class DownDuringBoot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name).resolve()
        self.record = self.state / "runs/s1"
        self.record.mkdir(parents=True)
        self.app_run = self.state / STATE_RUN_DIR / "r/20261203T000000Z-aaaa"
        self.app_run.mkdir(parents=True)
        self.prefix = str(self.state / "dn-12345678/p")

    def inspect(
        self,
        session: dict,
        app_run: Path | None,
        stopped: bool | None = True,
        rows: list | None = None,
    ) -> dict:
        elsewhere = dict(mount_id="1", root="/", target="/")
        with patch.object(S, "mount_census", return_value=rows or [elsewhere]):
            return S.inspect(self.state, session, app_run, stopped)

    def verified(self, session: dict, stopped: bool | None) -> bool:
        return (S.nothing_to_release(session, stopped) or {}).get(
            "cleanup_verified"
        ) is True

    def test_a_record_before_the_first_spawn_has_nothing_to_release(self) -> None:
        for runtime in (None, True):
            self.assertTrue(self.verified({"run": str(self.record)}, runtime))

    def test_a_unit_without_a_named_prefix_needs_its_processes_gone(self) -> None:
        session = {"run": str(self.record), "unit": "frostline-x"}
        self.assertTrue(self.verified(session, True))
        self.assertIsNone(S.nothing_to_release(session, False))
        self.assertIsNone(S.nothing_to_release(session, None))
        self.assertIsNone(S.nothing_to_release(dict(session, ready_at=1.0), True))

    def test_a_prefix_the_log_names_is_taken_before_the_record_has_it(self) -> None:
        session = {"run": str(self.record), "unit": "frostline-x"}
        (self.record / "run-sh.log").write_text(f"start\nprefix={self.prefix}\n")
        named = S.launch_record(session)
        self.assertEqual(named["prefix"], self.prefix)
        self.assertIsNone(S.nothing_to_release(named, True))
        self.assertEqual(
            S.launch_record(dict(session, ready_at=1.0)), dict(session, ready_at=1.0)
        )

    def test_a_launch_stopped_before_its_receipt_is_judged_by_processes_and_mounts(
        self,
    ) -> None:
        session = {"prefix": self.prefix, "state": "failed"}
        for app_run in (None, self.app_run):
            out = self.inspect(session, app_run)
            self.assertEqual((out["cleanup_verified"], out["errors"]), (True, []), out)
            self.assertFalse(
                self.inspect(session, app_run, stopped=False)["cleanup_verified"]
            )
        left = dict(mount_id="9", root="/", target=self.prefix)
        self.assertFalse(self.inspect(session, None, rows=[left])["cleanup_verified"])

    def test_a_receipt_saved_before_the_view_was_built_names_nothing_to_verify(
        self,
    ) -> None:
        session = {"prefix": self.prefix, "state": "failed"}
        receipt = self.app_run / "result.json"
        receipt.write_text(json.dumps({"steps": [{"name": "runtime-before"}]}))
        out = self.inspect(session, self.app_run)
        self.assertEqual((out["cleanup_verified"], out["errors"]), (True, []), out)
        ready = dict(session, ready_at=1.0)
        self.assertFalse(self.inspect(ready, self.app_run)["cleanup_verified"])
        receipt.write_text("{")
        self.assertFalse(self.inspect(session, self.app_run)["cleanup_verified"])

    def test_a_missing_receipt_stays_unverified_once_the_launch_was_ready_or_has_one(
        self,
    ) -> None:
        refused = ["run-receipt-or-cache-identity-unverified"]
        ready = {"prefix": self.prefix, "ready_at": 1.0, "app_run": str(self.app_run)}
        self.assertEqual(self.inspect(ready, self.app_run)["errors"], refused)
        recorded = {"prefix": self.prefix, "app_run": str(self.app_run)}
        self.assertEqual(self.inspect(recorded, None)["errors"], refused)
        (self.app_run / "result.json").write_text(
            json.dumps({"resource_view": {}, "view_cache": {}})
        )
        self.assertEqual(
            self.inspect({"prefix": self.prefix}, self.app_run)["errors"], refused
        )


if __name__ == "__main__":
    unittest.main()
