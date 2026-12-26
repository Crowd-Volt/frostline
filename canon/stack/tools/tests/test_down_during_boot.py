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

# what a launch's runner saves before it builds the view
EARLY = {
    "kind": "linux-app-launch-diagnostic",
    "ui_passed": False,
    "steps": [{"name": "runtime-before"}],
}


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

    def test_the_early_receipt_of_a_phone_kept_ready_is_read_too(self) -> None:
        """its record names its run from the start: a second `down` that met it as it started said "could not be verified", and so did
        every later one"""
        kept = {
            "prefix": self.prefix,
            "state": "starting",
            "app_run": str(self.app_run),
        }
        (self.app_run / "result.json").write_text(json.dumps(EARLY))
        out = self.inspect(kept, self.app_run)
        self.assertEqual((out["cleanup_verified"], out["errors"]), (True, []), out)
        left = dict(mount_id="9", root="/", target=self.prefix)
        for stopped, rows in ((False, None), (None, None), (True, [left])):
            out = self.inspect(kept, self.app_run, stopped, rows)
            self.assertFalse(out["cleanup_verified"], (stopped, rows))

    def test_nothing_else_stands_in_for_the_early_receipt_of_a_named_run(self) -> None:
        kept = {"prefix": self.prefix, "app_run": str(self.app_run)}
        receipt = self.app_run / "result.json"
        early = json.dumps(EARLY)
        other = self.app_run.with_name("20261203T000000Z-bbbb")
        other.mkdir()
        (other / "result.json").write_text(early)
        gone = self.app_run.with_name("20261203T000000Z-cccc")
        receipt.write_text(early)
        for name, session, run, text in (
            ("another run", kept, other, early),
            ("no run", kept, None, early),
            ("a run that is gone", dict(kept, app_run=str(gone)), gone, early),
            ("ready before", dict(kept, ready_at=1.0), self.app_run, early),
            ("cut in two", kept, self.app_run, early[:-1]),
            ("no receipt's words", kept, self.app_run, "{}"),
            ("another kind", kept, self.app_run, json.dumps(dict(EARLY, kind="x"))),
            ("no list of steps", kept, self.app_run, json.dumps(dict(EARLY, steps=2))),
            *(
                (key, kept, self.app_run, json.dumps(dict(EARLY, **{key: {}})))
                for key in ("resource_view", "view_cache", "stable_simulator_root")
            ),
        ):
            with self.subTest(name):
                receipt.write_text(text)
                out = self.inspect(session, run)
                self.assertEqual(
                    out["errors"], ["run-receipt-or-cache-identity-unverified"]
                )
        receipt.unlink()
        self.assertFalse(self.inspect(kept, self.app_run)["cleanup_verified"])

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
