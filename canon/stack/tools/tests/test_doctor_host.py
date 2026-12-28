"""`frostline doctor` is this machine's one check: the host rows plus what `selftest` used to check (kit, systemd --user, CPUs, disk)."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC  # noqa: E402
from frostline_commands import host_reads  # noqa: E402


class DoctorAbsorbsSelftest(unittest.TestCase):
    def doctor(self, checks: dict, warnings: tuple | list = ()) -> dict:
        host = SimpleNamespace(
            CFG=None,
            read_session=lambda: None,
            _doctor_shared_cache=lambda: None,
            native_raw_orphans=lambda: {"count": 0},
            _views_left_aside=lambda: None,
            R=Path("/tmp"),
            selftest_checks=lambda: (checks, list(warnings)),
        )
        base = {
            "ok": True,
            "status": "ok",
            "checks": [{"name": "arch", "status": "ok", "saw": "aarch64", "fix": None}],
        }
        with (
            mock.patch.object(HC, "run", return_value=base),
            mock.patch.object(
                HC,
                "codemode_check",
                return_value={
                    "name": "code mode",
                    "status": "ok",
                    "saw": "",
                    "fix": None,
                },
            ),
        ):
            return host_reads.doctor(SimpleNamespace(), host)  # ty: ignore[invalid-argument-type]

    def test_a_failed_selftest_check_is_a_failed_row_and_the_nested_checks_stay(
        self,
    ) -> None:
        out = self.doctor(
            {
                "kit": {"ok": False, "tail": ["kit verify: bad"]},
                "disk": {"ok": True, "free_gb": 50},
            }
        )
        self.assertEqual(
            (out["ok"], out["status"], out["mode"], out["cmd"]),
            (False, "fail", "host", "doctor"),
        )
        self.assertIn(
            "kit", [c["name"] for c in out["checks"] if c["status"] == "fail"]
        )
        self.assertEqual(out["selftest"]["disk"]["free_gb"], 50)

    def test_all_good_is_ok_and_warnings_ride_along(self) -> None:
        out = self.doctor(
            {"kit": {"ok": True}}, [{"check": "x", "message": "m", "next": "n"}]
        )
        self.assertEqual((out["ok"], out["status"]), (True, "ok"))
        self.assertEqual(out["warnings"][0]["check"], "x")

    def test_idle_parking_is_a_row_that_names_the_box_setting(self) -> None:
        import frostline_resident as FR

        rows = {}
        for setting in (None, "parking off (admin)"):
            with mock.patch.object(FR, "park_box_off", return_value=setting):
                rows[setting] = next(
                    c for c in self.doctor({})["checks"] if c["name"] == "idle parking"
                )
        self.assertEqual((rows[None]["status"], rows[None]["fix"]), ("ok", None))
        self.assertIn(
            "on: a device's runner parks 30 s after its app's start, or five minutes after the last relaunch or freeze",
            rows[None]["saw"],
        )
        off = rows["parking off (admin)"]
        self.assertEqual((off["status"], off["saw"]), ("ok", "parking off (admin)"))
        self.assertIn("/etc/frostline/park", off["fix"])


class RuntimeFixNamesTheInstallerOnAnInstalledBox(unittest.TestCase):
    """free-ci 12-14: on an installed box the runtime is root's, in the shared store; an account's own `frostline setup` cannot
    put it there, so doctor's fix for a missing runtime is the kit's installer"""

    def test_installed_box(self) -> None:
        with (
            mock.patch.dict(
                "os.environ",
                {
                    "FROSTLINE_HOME": "/opt/frostline-kits/k",
                    "FROSTLINE_STATE": "/var/lib/frostline",
                },
            ),
            mock.patch("os.geteuid", return_value=1000),
        ):
            self.assertEqual(
                HC._get_runtime(),
                "sudo bash /opt/frostline-kits/k/install/install.sh --yes",
            )

    def test_not_installed(self) -> None:
        with mock.patch.dict("os.environ", {"FROSTLINE_HOME": ""}):
            self.assertEqual(HC._get_runtime(), "frostline setup")


if __name__ == "__main__":
    unittest.main()
