"""dj-field B2: device labels are display metadata of one live session (REVIEW-DESIGN-dj-forward-names.md, High 2).

Findings as tests: a label never collides with another member's default, numbered or tool device, an agent-session or slot
name, a reserved name or any device on the box; one owner's live sessions do not share a label (two members may); an ended
or failed session shows no label; plain canonical selection and the unauthorized-canonical refusal are unchanged.
"""

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_human as H
import frostline_labels as LBL
import frostline_users as USERS
from frostline_commands import up_effects
from frostline_ui import UI


class Labels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = self.tmp / "devices"
        (self.devices / "d3").mkdir(parents=True)
        (self.devices / "shared-box-1").mkdir()
        self.enterContext(
            mock.patch.object(USERS, "members", return_value=["alice", "bob"])
        )
        self.enterContext(
            mock.patch.object(
                USERS,
                "tool_device",
                side_effect=lambda m: {"alice": "flb-u1001", "bob": "flb-u1002"}[m],
            )
        )

    def err(
        self, label: str, owner: str = "alice", rows: list | None = None
    ) -> str | None:
        return LBL.label_error(label, self.devices, owner, rows or [])

    def test_plain_label_is_accepted(self) -> None:
        self.assertIsNone(self.err("rt1"))
        self.assertIsNone(self.err("DJ lane 2"))

    def test_collisions_with_canonical_names_are_refused(self) -> None:
        for name in (
            "bob",
            "BOB",
            "bob-2",
            "bob-16",
            "alice-3",
            "flb-u1002",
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

    def test_one_owner_cannot_reuse_a_live_label_but_two_members_may(self) -> None:
        self.assertIn(
            "already on another live device of yours",
            self.err("rt1", "alice", [("alice", "RT1")]) or "",
        )
        self.assertIsNone(self.err("rt1", "alice", [("bob", "rt1")]))

    def test_label_lives_with_the_live_session_only(self) -> None:
        self.assertEqual(LBL.shown({"state": "ready", "label": "rt1"}), "rt1")
        for state in ("ended", "failed"):
            self.assertIsNone(LBL.shown({"state": state, "label": "rt1"}))
        self.assertIsNone(
            LBL.shown({"state": "ready"})
        )  # the next session on the device starts without one

    def test_live_rows_skip_this_device_dead_and_unlabelled_sessions(self) -> None:
        def write(dev: str, rec: dict) -> Path:
            (self.devices / dev).mkdir(exist_ok=True)
            p = self.devices / dev / "session.json"
            p.write_text(json.dumps(rec))
            return p

        paths = [
            write("alice", {"state": "ready", "label": "rt1"}),
            write("alice-2", {"state": "ready", "label": "rt2"}),
            write("alice-3", {"state": "ended", "label": "rt3"}),
            write("bob", {"state": "ready"}),
            write("alice-4", {"state": "ready", "label": "dead"}),
        ]
        rows = LBL.live_rows(
            paths,
            lambda d: d.name.split("-")[0],
            lambda s: s.get("label") != "dead",
            "alice-2",
        )
        self.assertEqual(rows, [("alice", "rt1")])

    def test_labels_never_select_a_device(self) -> None:
        self.assertIsNotNone(
            USERS.device_name_error("DJ lane 2")
        )  # not a device name: commands refuse it as before
        with (
            mock.patch.object(USERS, "read_owner", return_value=None),
            mock.patch.object(USERS, "reserved_by", return_value=[]),
            mock.patch.object(USERS, "is_admin", return_value=False),
            mock.patch.object(USERS, "may_start", return_value=False),
            mock.patch.object(
                USERS, "own_devices", return_value=["alice", "alice-2", "alice-16"]
            ),
        ):
            refused = USERS.device_check(
                "up", "rt1", self.devices / "rt1", "alice", False, False
            )
        self.assertIn("is not one of yours", refused[0])
        self.assertIn("--label NAME", refused[1])


class LaunchLabels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_bad_label_refuses_before_launch_configuration(self) -> None:
        host = mock.Mock(
            AGENT_ROOT=self.tmp, DEVICE="alice", MULTI=True, CALLER="alice"
        )
        host.Fail = lambda kind, message, **extra: ValueError(message)
        host.session_files.return_value = []
        with mock.patch.object(
            up_effects, "configure_launch", return_value={}
        ) as configure:
            with self.assertRaisesRegex(ValueError, "reads like a device name"):
                up_effects.launch(argparse.Namespace(label="default"), host)
        configure.assert_not_called()

    def test_live_duplicate_is_rechecked_before_staging(self) -> None:
        path = self.tmp / "devices" / "alice-2" / "session.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"state": "ready", "label": "rt1"}))
        host = mock.Mock(
            AGENT_ROOT=self.tmp, DEVICE="alice", MULTI=True, CALLER="alice"
        )
        host.Fail = lambda kind, message, **extra: ValueError(message)
        host.session_files.side_effect = [[], [path]]
        host.USERS.read_owner.return_value = "alice"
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

    def test_stage_failure_unlinks_pending_launch_secrets(self) -> None:
        secret = self.tmp / "launch.json"
        secret.write_text("{}")
        host = mock.Mock(RUNS=self.tmp / "runs", MULTI=True)
        host.Fail = ValueError
        host._launch_secrets.return_value = (secret, {})
        host.USERS.claim.side_effect = RuntimeError("staging failed")
        intent = up_effects.LaunchIntent(None, None, None, 0, 0, None, {}, {})
        reservation = up_effects.Reservation(0, None, 0, None, None, None, None)
        args = argparse.Namespace(name="take")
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

    def test_human_status_and_devices_show_the_label_beside_the_device(self) -> None:
        row = {
            "device": "alice",
            "session": "abc",
            "state": "ready",
            "label": "DJ lane",
        }
        ui = UI()
        self.assertIn("alice (DJ lane)", "\n".join(H.r_status(ui, row, None)))
        self.assertIn(
            "alice (DJ lane)", "\n".join(H.r_devices(ui, {"devices": [row]}, None))
        )


if __name__ == "__main__":
    unittest.main()
