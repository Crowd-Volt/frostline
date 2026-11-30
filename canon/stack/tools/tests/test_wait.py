"""tooling lane (TOOLING-GAP-AUDIT rows 3 and 11): the background job and the file wait of `frostline wait` and `status` (the Go core decides and answers; `_host-step` asks these).
Run: python3 -m unittest canon/stack/tools/tests/test_wait.py"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-wait-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_wait as FW  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FileWait(unittest.TestCase):
    def test_file_wait_on_a_shared_box_stays_in_the_callers_own_devices(self) -> None:
        """the service user sees every box path: a member may look only inside a device they own; an admin and a solo box anywhere"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "devices"
            (root / "alice").mkdir(parents=True)
            (root / "bob").mkdir()
            (root / "alice" / "out.txt").write_text("x")
            outside = Path(d) / "secret"
            outside.write_text("x")
            (root / "alice" / "link").symlink_to(outside)
            owners = {"alice": "alice", "bob": "bob"}
            fake = mock.Mock(
                read_owner=lambda dev: owners[Path(dev).name],
                is_admin=lambda user: user == "boss",
            )
            with (
                mock.patch.object(F, "STATE", Path(d)),
                mock.patch.object(F, "USERS", fake),
                mock.patch.object(F, "MULTI", True),
                mock.patch.object(F, "GATED", False),
            ):
                with mock.patch.object(F, "CALLER", "alice"):
                    self.assertIsNone(
                        F.file_wait_refusal(str(root / "alice" / "out.txt"))
                    )
                    for other in (
                        root / "bob" / "x",
                        outside,
                        root / "alice" / "link",
                        Path("/etc/passwd"),
                        root / "alice" / ".." / "bob" / "x",
                    ):
                        self.assertIn(
                            "only inside your own devices",
                            F.file_wait_refusal(str(other)) or "",
                            str(other),
                        )
                with mock.patch.object(F, "CALLER", "boss"):
                    self.assertIsNone(F.file_wait_refusal("/etc/passwd"))
            with mock.patch.object(F, "MULTI", False):
                self.assertIsNone(F.file_wait_refusal("/etc/passwd"))

    def test_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "done.json"
            self.assertEqual(FW.check_file(str(p)), (False, {"exists": False}))
            p.write_text("")
            self.assertEqual(
                FW.check_file(str(p)), (False, {"exists": True, "bytes": 0})
            )
            p.write_text("{}")
            self.assertEqual(
                FW.check_file(str(p)), (True, {"exists": True, "bytes": 2})
            )


class Background(unittest.TestCase):
    def test_idle_queued_running(self):
        self.assertEqual(
            FW.background(None, False, {}, False),
            {"job": None, "running": False, "queued": False},
        )
        self.assertIn("queued", FW.background(None, False, {}, True)["job"])
        o = FW.background(
            {"pid": 1, "kind": "reorder", "at": 900.0},
            True,
            {"reorder": [{"seconds": 26.5}, {"seconds": 30.6}]},
            False,
            now=930.0,
        )
        self.assertEqual(
            (o["job"], o["since_s"], o["typical_s"], o["eta_s"]),
            ("load-order pass", 30.0, 57.1, 27.1),
        )
        o = FW.background(
            {"pid": 1, "kind": "build", "at": 900.0}, True, {}, False, now=1000.0
        )
        self.assertEqual((o["job"], o["eta_s"]), ("shared-cache build", None))
        self.assertIn("5 to 30 min", o["eta_note"])
        o = FW.background(
            {"kind": "build", "at": 900.0},
            True,
            {"started": 100.0, "finished": 700.0},
            False,
            now=1000.0,
        )
        self.assertEqual(o["eta_s"], 500.0)

    def test_an_overdue_pass_says_so_and_names_its_holder(
        self,
    ):  # lab 2 t142: "eta_s 0.0" for 1,200 s
        me = os.getpid()
        o = FW.background(
            {"pid": me, "kind": "reorder", "at": 100.0},
            True,
            {"reorder": [{"seconds": 60.0}]},
            False,
            now=1300.0,
        )
        self.assertEqual(
            (o["eta_s"], o["overdue_s"], o["holder_pid"], o["holder_alive"]),
            (0.0, 1140.0, me, True),
        )
        self.assertIn("longer than the last load-order pass", o["eta_note"])
        self.assertGreaterEqual(o["holder_cpu_s"], 0)
        gone = FW.background(
            {"pid": 2**22 + 12345, "kind": "reorder", "at": 100.0},
            True,
            {},
            False,
            now=200.0,
        )
        self.assertEqual((gone["holder_alive"], "holder_cpu_s" in gone), (False, False))

    def test_cache_ready_requires_a_current_admission(self):
        self.assertTrue(
            F._cache_ready({"admitted_key": "current", "last_launch": "not-admitted"})
        )
        self.assertFalse(
            F._cache_ready({"last_launch": "admitted", "background": "done"})
        )
        self.assertIsNone(F._cache_ready({"state": "lab route"}))


class Cache(unittest.TestCase):
    def test_fresh_install_is_ready_during_background_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = home / "protected/dyld"
            manifest = b"current kit"
            (home / "KIT-MANIFEST.sha256").write_bytes(manifest)
            recipe = home / "recipe.json"
            recipe.write_text(json.dumps({"kit": {"recipe_content_sha256": "recipe"}}))
            runtime_receipt = home / "receipt.json"
            runtime_receipt.write_text(
                json.dumps({"manifest_sha256": "runtime-manifest"})
            )
            derived = {
                "path": str(home),
                "receipt_sha256": hashlib.sha256(
                    runtime_receipt.read_bytes()
                ).hexdigest(),
            }
            machine = {
                "kit_recipe_sha256": "recipe",
                "derived": {"runtime": derived},
                "runtime_base": {"receipt_sha256": "base"},
            }
            machine_path = home / "machine.json"
            machine_path.write_text(json.dumps(machine))
            generation = {
                "version": 4,
                "runtime_manifest": "runtime-manifest",
                "base_receipt": "base",
            }
            key = hashlib.sha256(
                json.dumps(generation, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            directory = root / key
            directory.mkdir(parents=True)
            cache = directory / "dyld_sim_shared_cache_arm64"
            cache.write_bytes(b"x")
            (directory / "receipt.json").write_text(
                json.dumps(
                    {
                        "kind": "frostline-derived-dyld-cache",
                        "generation": generation,
                        "files": [{"name": cache.name, "bytes": 1}],
                    }
                )
            )
            index = root / "kit-generations.json"
            index.write_text(
                json.dumps(
                    {"manifest:" + hashlib.sha256(manifest).hexdigest(): {"key": key}}
                )
            )
            cfg = mock.Mock(home=home, protected=home / "protected")
            with mock.patch.multiple(
                F,
                INSTALLED=True,
                CFG=cfg,
                R=home,
                RECIPE=recipe,
                _cache_tools_problem=lambda: None,
                _bg_record=lambda: {"state": "done"},
                stored_sessions=lambda: {},
                _launch_caches=lambda r: {"dyld_cache": {"state": "not-admitted"}},
                own_app_run=lambda s: None,
            ):
                state = F._shared_cache_state({"t_up": 1})
                self.assertEqual(state["last_launch"], "not-admitted")
                self.assertEqual(state["admitted_key"], key)
                self.assertTrue(F._cache_ready(state))
                (home / "KIT-MANIFEST.sha256").write_bytes(b"different kit")
                self.assertFalse(F._cache_ready(F._shared_cache_state()))
                (home / "KIT-MANIFEST.sha256").write_bytes(manifest)
                original = runtime_receipt.read_text()
                runtime_receipt.write_text(
                    json.dumps({"manifest_sha256": "different manifest"})
                )
                self.assertFalse(F._cache_ready(F._shared_cache_state()))
                runtime_receipt.write_text(original)
                machine["runtime_base"]["receipt_sha256"] = "different runtime"
                machine_path.write_text(json.dumps(machine))
                self.assertFalse(F._cache_ready(F._shared_cache_state()))


if __name__ == "__main__":
    unittest.main()
