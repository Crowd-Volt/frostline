"""dj-field B2: device labels are display metadata of one live session (REVIEW-DESIGN-dj-forward-names.md, High 2).

Findings as tests: a label never collides with another member's default, numbered or tool device, an agent-session or slot
name, a reserved name or any device on the box; one owner's live sessions do not share a label (two members may); an ended
or failed session shows no label; plain canonical selection and the unauthorized-canonical refusal are unchanged.
"""

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_labels as LBL
import frostline_names as NAMES
from frostline_commands import up_effects


class Labels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = self.tmp / "devices"
        (self.devices / "d3").mkdir(parents=True)
        (self.devices / "shared-box-1").mkdir()

    def err(self, label: str, labels: list | None = None) -> str | None:
        return LBL.label_error(label, self.devices, labels or [])

    def test_plain_label_is_accepted(self) -> None:
        self.assertIsNone(self.err("rt1"))
        self.assertIsNone(self.err("DJ lane 2"))

    def test_collisions_with_canonical_names_are_refused(self) -> None:
        for name in (
            "a-1234abcd",
            "d1",
            "t12",
            "auto",
            "default",
            "bgcache",
            "d3",
            "shared-box-1",
        ):
            with self.subTest(name=name):
                self.assertIn("reads like a device name", self.err(name) or "")

    def test_format(self) -> None:
        for bad in ("", " rt1", "rt1 ", "-x", "x/y", "x" * 25, "räd", "a\nb"):
            with self.subTest(bad=bad):
                self.assertIn("a label is 1 to", self.err(bad) or "")

    def test_a_live_label_is_not_reused(self) -> None:
        self.assertIn(
            "already on another live device of yours",
            self.err("rt1", ["RT1"]) or "",
        )
        self.assertIsNone(self.err("rt1", ["rt2"]))

    def test_label_lives_with_the_live_session_only(self) -> None:
        self.assertEqual(LBL.shown({"state": "ready", "label": "rt1"}), "rt1")
        for state in ("ended", "failed"):
            self.assertIsNone(LBL.shown({"state": state, "label": "rt1"}))
        self.assertIsNone(
            LBL.shown({"state": "ready"})
        )  # the next session on the device starts without one

    def test_live_labels_skip_this_device_dead_and_unlabelled_sessions(self) -> None:
        sessions = {
            "alice": {"state": "ready", "label": "rt1"},
            "alice-2": {"state": "ready", "label": "rt2"},
            "alice-3": {"state": "ended", "label": "rt3"},
            "bob": {"state": "ready"},
            "alice-4": {"state": "ready", "label": "dead"},
        }
        labels = LBL.live_labels(
            sessions, lambda s: s.get("label") != "dead", "alice-2"
        )
        self.assertEqual(labels, ["rt1"])

    def test_labels_never_select_a_device(self) -> None:
        self.assertIsNotNone(
            NAMES.device_name_error("DJ lane 2")
        )  # not a device name: commands refuse it as before


class LaunchLabels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_bad_label_refuses_before_launch_configuration(self) -> None:
        host = mock.Mock(AGENT_ROOT=self.tmp, DEVICE="alice")
        host.Fail = lambda kind, message, **extra: ValueError(message)
        host.stored_sessions.return_value = {}
        with mock.patch.object(
            up_effects, "configure_launch", return_value={}
        ) as configure:
            with self.assertRaisesRegex(ValueError, "reads like a device name"):
                up_effects.launch(argparse.Namespace(label="default"), host)
        configure.assert_not_called()

    def test_live_duplicate_is_rechecked_before_staging(self) -> None:
        host = mock.Mock(AGENT_ROOT=self.tmp, DEVICE="alice")
        host.Fail = lambda kind, message, **extra: ValueError(message)
        host.stored_sessions.side_effect = [
            {},
            {"alice-2": {"state": "ready", "label": "rt1"}},
        ]
        host.supervisor_alive.return_value = True
        intent = up_effects.LaunchIntent(None, None, None, 0, 0, None, {}, {})
        with (
            mock.patch.object(up_effects, "configure_launch", return_value=intent),
            mock.patch.object(up_effects, "reserve_launch"),
            mock.patch.object(up_effects, "stage_launch") as stage,
            self.assertRaisesRegex(ValueError, "already on another live device"),
        ):
            up_effects.launch(argparse.Namespace(label="rt1"), host)
        stage.assert_not_called()

    def test_the_wait_in_line_moves_the_readiness_deadline(self) -> None:
        # DESIGN-density-6-admission §9c: the seconds an up waited in the box's line are not its launch's own time
        host = mock.Mock(RUNS=self.tmp / "runs")
        intent = up_effects.LaunchIntent(None, None, None, 50.0, 0, None, {}, {})
        reservation = up_effects.Reservation(0, None, 0, None, None, None, None, 100.0)
        seen: list[float] = []

        def stage(
            _a: object, _h: object, i: up_effects.LaunchIntent, *_: object, **__: object
        ) -> None:
            seen.append(i.deadline)
            raise RuntimeError("staged")

        with (
            mock.patch.object(up_effects, "configure_launch", return_value=intent),
            mock.patch.object(up_effects, "reserve_launch", return_value=reservation),
            mock.patch.object(up_effects, "stage_launch", stage),
            self.assertRaisesRegex(RuntimeError, "staged"),
        ):
            up_effects.launch(argparse.Namespace(name="take", minutes=10), host)
        self.assertEqual(seen, [150.0])

    def test_stage_failure_unlinks_pending_launch_secrets(self) -> None:
        secret = self.tmp / "launch.json"
        secret.write_text("{}")
        host = mock.Mock(RUNS=self.tmp / "runs")
        host.Fail = ValueError
        host._launch_secrets.return_value = (secret, {})
        host.session_lifetime.side_effect = RuntimeError("staging failed")
        intent = up_effects.LaunchIntent(None, None, None, 0, 0, None, {}, {})
        reservation = up_effects.Reservation(0, None, 0, None, None, None, None)
        args = argparse.Namespace(name="take", minutes=10)
        with (
            mock.patch.object(up_effects, "configure_launch", return_value=intent),
            mock.patch.object(up_effects, "reserve_launch", return_value=reservation),
            self.assertRaisesRegex(RuntimeError, "staging failed"),
        ):
            up_effects.execute(args, host)
        self.assertFalse(secret.exists())

    def test_a_failed_secret_write_removes_its_partial_file(self) -> None:
        from test_record_fit import F

        source = self.tmp / "secrets.json"
        source.write_text('{"fixture":"test value"}')
        dest = self.tmp / "pending"

        def broken_write(body: object, file: object) -> None:
            raise OSError("write failed")

        args = argparse.Namespace(secret_env=["APP_KEY=fixture"], secrets=str(source))
        with (
            mock.patch.object(F, "SECRETS_DIR", dest),
            mock.patch.object(F.json, "dump", side_effect=broken_write),
            self.assertRaisesRegex(OSError, "write failed"),
        ):
            F._launch_secrets(args, "session")
        self.assertEqual(list(dest.iterdir()), [])

    def test_orphaned_sessions_hide_the_label(self) -> None:
        self.assertIsNone(LBL.shown({"state": "ready", "label": "rt1"}, alive=False))


if __name__ == "__main__":
    unittest.main()
