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
        self.assertIn("on: an idle device's runner parks", rows[None]["saw"])
        off = rows["parking off (admin)"]
        self.assertEqual((off["status"], off["saw"]), ("ok", "parking off (admin)"))
        self.assertIn("/etc/frostline/park", off["fix"])


if __name__ == "__main__":
    unittest.main()
