"""`frostline doctor --host` checks code mode's sandbox on the real worker path, as a member, and names real fixes."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_config as FC
import frostline_hostcheck as HC
import frostline_run as RUN

OK_ROW = {
    "name": RUN.SANDBOX_CHECK,
    "status": "ok",
    "saw": "the contained worker ran as member",
    "fix": None,
}


def outcome(**fields: object) -> dict:
    return dict({"ok": False, "cmd": "run"}, **fields)


class SandboxCheckRow(unittest.TestCase):
    def check(self, out: dict, abi: int = 7) -> dict:
        with (
            mock.patch.object(RUN, "run_script", return_value=out) as started,
            mock.patch.object(RUN, "landlock_abi", return_value=abi),
        ):
            row = RUN.sandbox_check(goru_bin="/kit/frostline-goru")
        script, cli = started.call_args.args
        self.assertEqual(
            (started.call_args.kwargs["goru_bin"], started.call_args.kwargs["device"]),
            ("/kit/frostline-goru", None),
        )
        self.assertEqual(
            cli(["tap", "x"], "r")["ok"], False
        )  # the self-check reaches no device
        self.assertIn("console.log", script)
        return row

    def test_a_started_worker_is_ok_and_an_old_landlock_warns(self) -> None:
        good = outcome(ok=True, stdout="contained\n")
        row = self.check(good)
        self.assertEqual(
            (row["name"], row["status"], row["fix"]), (RUN.SANDBOX_CHECK, "ok", None)
        )
        self.assertIn("no user namespace", row["saw"])
        row = self.check(good, abi=0)
        self.assertEqual(row["status"], "fail")
        self.assertIn("cat /sys/kernel/security/lsm", row["fix"])
        row = self.check(good, abi=5)
        self.assertEqual(row["status"], "warn")
        self.assertIn("seccomp alone", row["saw"])
        self.assertIn("sudo apt-get install -y linux-generic-hwe-24.04", row["fix"])

    def test_every_failure_names_a_real_command(self) -> None:
        cases = [
            (
                outcome(
                    error="sandbox-unavailable",
                    message="no scope",
                    phase="systemd-user-scope",
                ),
                "sudo loginctl enable-linger ",
            ),
            (
                outcome(
                    error="sandbox-unavailable",
                    message="containment: Landlock is unavailable (EOPNOTSUPP)",
                ),
                "cat /sys/kernel/security/lsm",
            ),
            (
                outcome(
                    error="sandbox-unavailable",
                    message="/usr/bin/setpriv not found",
                    next="sudo apt-get install -y util-linux coreutils",
                ),
                "sudo apt-get install -y util-linux coreutils",
            ),
            (
                outcome(
                    error="sandbox-unavailable",
                    message="frostline-goru digest does not match the kit pin",
                ),
                "sudo ./install.sh --yes --kit KIT.tar",
            ),
            (
                outcome(error="script-error", message="odd"),
                "frostline report --out /tmp",
            ),
        ]
        for out, command in cases:
            row = self.check(out)
            self.assertEqual(row["status"], "fail", out)
            self.assertIn(command, row["fix"])
            self.assertNotIn("sandbox install", row["fix"])
            self.assertNotIn("bwrap", row["fix"] + row["saw"])
        busy = self.check(outcome(error="busy", message="slots"))
        self.assertEqual(
            (busy["status"], busy["fix"].split()[:3]),
            ("warn", ["frostline", "doctor", "--host"]),
        )


class ServiceSideRow(unittest.TestCase):
    def test_an_installed_kit_leaves_the_check_to_the_member_and_a_checkout_runs_it(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as root:
            installed = FC.Config(
                True, Path(root), Path(root) / "state", Path(root) / "cache"
            )
            with mock.patch.object(RUN, "sandbox_check") as ran:
                row = HC.codemode_check(installed)
            ran.assert_not_called()
            self.assertEqual((row["name"], row["status"]), (RUN.SANDBOX_CHECK, "warn"))
            self.assertTrue(row["fix"].startswith("frostline doctor --host"))
            checkout = FC.Config(
                False, Path(root), Path(root) / "state", Path(root) / "cache"
            )
            with mock.patch.object(RUN, "sandbox_check", return_value=OK_ROW):
                self.assertEqual(HC.codemode_check(checkout), OK_ROW)

    def test_merge_replaces_the_row_and_recomputes_the_verdict(self) -> None:
        r = {
            "ok": True,
            "status": "warn",
            "checks": [
                {"name": "arch", "status": "ok", "saw": "aarch64", "fix": None},
                HC.codemode_check(type("C", (), {"installed": True})()),
            ],
        }
        HC.merge_check(r, OK_ROW)
        self.assertEqual(
            (r["status"], r["ok"], [c["name"] for c in r["checks"]]),
            ("ok", True, ["arch", RUN.SANDBOX_CHECK]),
        )
        HC.merge_check(r, dict(OK_ROW, status="fail"))
        self.assertEqual((r["status"], r["ok"], len(r["checks"])), ("fail", False, 2))


if __name__ == "__main__":
    unittest.main()
