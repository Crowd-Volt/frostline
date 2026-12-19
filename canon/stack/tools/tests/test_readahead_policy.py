"""ci-image (12-18): the administrator's page-record setting. /etc/frostline/readahead `off` (the installer writes it on a first
install with --no-prewarm, a single-use machine) turns record and replay off as FROSTLINE_READAHEAD=off does, which the core's
steps never see: the core builds each step's environment from the caller's allowlist and three box limits.
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_policy.py"""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ra-policy-"))
sys.path.insert(0, str(HERE))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

REAL_ETC = F.FC._etc  # Policy patches it onto a scratch folder


class Policy(unittest.TestCase):
    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.policy = self.root / "readahead"
        env = {
            k: v for k, v in os.environ.items() if k != "FROSTLINE_READAHEAD"
        }  # the caller's own setting is not this test's

        def etc(
            name: str,
        ) -> str | None:  # frostline_config._etc on this test's own /etc/frostline
            try:
                return (self.root / name).read_text().strip() or None
            except OSError:
                return None

        for patch in (
            mock.patch.object(F.FC, "_etc", etc),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                F, "CFG", SimpleNamespace(protected=self.root / "protected")
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        (self.root / "protected").mkdir(mode=0o700)

    def test_no_file_and_no_variable_keeps_records_on(self) -> None:
        self.assertEqual(F.readahead_dir(), self.root / "protected/readahead")

    def test_the_administrators_off_turns_record_and_replay_off(self) -> None:
        self.policy.write_text("off\n")
        self.assertIsNone(F.readahead_dir())
        self.assertFalse(
            (self.root / "protected/readahead").exists()
        )  # nothing is made either
        self.assertIsNone(
            F.readahead_start(
                SimpleNamespace(app=str(self.root / "My.app"), variant=None)
            )
        )  # no tracer, no replay

    def test_any_other_word_is_on(self) -> None:
        for text in ("on\n", "", "OFF-ish\n"):
            with self.subTest(text=text):
                self.policy.write_text(text)
                self.assertIsNotNone(F.readahead_dir())

    def test_the_variable_still_turns_it_off(self) -> None:
        with mock.patch.dict(os.environ, {"FROSTLINE_READAHEAD": "off"}):
            self.assertIsNone(F.readahead_dir())

    def test_the_core_reads_the_file_the_installer_writes(self) -> None:
        self.assertIn(
            "FC._etc('readahead') == 'off'", (HERE / "frostline_core.py").read_text()
        )  # _etc: /etc/frostline/NAME
        import frostline_nsd as N

        self.assertIn(
            "readahead", N.ADMIN_FILES
        )  # SEC-3454 F1: the core reads the namespace's copy of root's settings

    def test_text_that_is_not_utf8_reads_as_on(self) -> None:
        self.policy.write_bytes(b"\xff\xfe")
        real = F.FC.Path
        with mock.patch.object(
            F.FC, "Path", lambda p: self.root if p == "/etc/frostline" else real(p)
        ):  # the real _etc, on this test's /etc/frostline (SEC-3454 F3)
            self.assertIsNone(REAL_ETC("readahead"))

    def test_a_background_pass_stops_cleanly_once_records_are_off(self) -> None:
        self.policy.write_text("off\n")
        with (
            mock.patch.object(F, "_admitted_shared_cache", return_value=None),
            mock.patch.object(F, "_bg_reorder") as reorder,
        ):  # SEC-3454 F2: off between the queue read and the pass: no record path is made from None
            items = [{"app": str(self.root / "My.app"), "key": "a" * 64}]
            self.assertEqual(F._bg_restale_items("me", {}, items, 0.0), [])
        reorder.assert_not_called()


class Installer(unittest.TestCase):
    """install.sh's readahead_policy and etc_put, run under bash on a scratch folder (SEC-3454: the write, the removal and a link
    at the path, by what they do, not by their text). chown is a stub: the test is not root."""

    INSTALL = (HERE.parent / "kit/install.sh").read_text()

    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.etc = Path(t.name) / "etc"
        self.etc.mkdir()
        self.bin = Path(t.name) / "bin"
        self.bin.mkdir()
        (self.bin / "chown").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "chown").chmod(0o755)
        self.file = self.etc / "readahead"

    def function(self, name: str) -> str:
        start = self.INSTALL.index(f"\n{name}() {{\n") + 1
        return self.INSTALL[start : self.INSTALL.index("\n}\n", start) + 3]

    def run_policy(self, single_use: int, prewarm: int) -> str:
        script = (
            'doit() { echo "DOIT $1"; shift; "$@"; }\n'
            + self.function("etc_put")
            + self.function("readahead_policy")
            + f'SINGLE_USE={single_use} PREWARM={prewarm}\nreadahead_policy "$1"\n'
        )
        done = subprocess.run(
            ["bash", "-c", script, "bash", str(self.etc)],
            capture_output=True,
            text=True,
            check=True,
            env={"PATH": f"{self.bin}:/usr/bin:/bin"},
            timeout=30,
        )
        return done.stdout

    def test_a_single_use_machine_gets_roots_off(self) -> None:
        out = self.run_policy(1, 0)
        self.assertIn("DOIT Page-order records off", out)
        self.assertEqual(self.file.read_text(), "off\n")
        self.assertEqual(stat.S_IMODE(self.file.lstat().st_mode), 0o644)
        self.assertEqual(
            sorted(p.name for p in self.etc.iterdir()), ["readahead"]
        )  # no .partial left

    def test_a_link_at_the_path_is_replaced_not_written_through(self) -> None:
        target = self.etc.parent / "elsewhere"
        target.write_text("keep\n")
        self.file.symlink_to(target)
        self.run_policy(1, 0)
        self.assertFalse(self.file.is_symlink())
        self.assertEqual(self.file.read_text(), "off\n")
        self.assertEqual(target.read_text(), "keep\n")

    def test_an_install_with_the_first_launch_takes_it_out_and_says_so(self) -> None:
        self.file.write_text("off\n")
        out = self.run_policy(0, 1)
        self.assertFalse(self.file.exists())
        self.assertIn("DOIT Page-order records on again:", out)
        self.assertIn("readahead said off", out)
        self.file.symlink_to(self.etc / "gone")  # a dangling link goes too
        self.run_policy(0, 1)
        self.assertFalse(self.file.is_symlink())

    def test_an_update_with_no_prewarm_leaves_it_and_nothing_to_do_says_nothing(
        self,
    ) -> None:
        self.file.write_text("off\n")
        self.assertEqual(self.run_policy(0, 0), "")
        self.assertEqual(self.file.read_text(), "off\n")
        self.file.unlink()
        self.assertEqual(self.run_policy(0, 1), "")
        self.assertFalse(self.file.exists())

    def test_the_installer_decides_before_the_core_starts(self) -> None:
        call = self.INSTALL.index("\nreadahead_policy /etc/frostline\n")
        # SEC-3454 delta D1: section 7 starts the core, whose namespace copies root's settings once and which every later step reuses
        self.assertLess(call, self.INSTALL.index("# ---- 7. the account's units"))
        self.assertLess(
            call, self.INSTALL.index("user_ctl restart frostline-core.service")
        )
        self.assertIn(
            'doit "Code Mode off (--no-code-mode)" etc_put /etc/frostline run off',
            self.INSTALL,
        )

    def test_every_root_setting_the_installer_writes_is_written_before_the_core_starts(
        self,
    ) -> None:
        """SEC-3454-delta2 FU-1: run, ksm and readahead are in nsd's ADMIN_FILES, copied once into the namespace the core starts in"""
        import frostline_nsd as N

        start = self.INSTALL.index("user_ctl restart frostline-core.service")
        for name, write in (
            ("readahead", "\nreadahead_policy /etc/frostline\n"),
            ("ksm", "\nksm_policy /etc/frostline /sys/kernel/mm/ksm\n"),
            ("run", "etc_put /etc/frostline run off"),
        ):
            with self.subTest(name=name):
                self.assertIn(name, N.ADMIN_FILES)
                self.assertEqual(self.INSTALL.count(write), 1)
                self.assertLess(self.INSTALL.index(write), start)
                self.assertLess(
                    self.INSTALL.index(write),
                    self.INSTALL.index("# ---- 7. the account's units"),
                )

    def test_a_link_to_a_folder_at_the_path_is_replaced_too(self) -> None:
        folder = self.etc.parent / "folder"
        folder.mkdir()
        self.file.symlink_to(
            folder
        )  # SEC-3454 delta D3: mv without -T would move the file into the folder
        self.run_policy(1, 0)
        self.assertFalse(self.file.is_symlink())
        self.assertEqual(self.file.read_text(), "off\n")
        self.assertEqual(list(folder.iterdir()), [])

    def test_the_message_never_reads_through_a_link_or_a_fifo(self) -> None:
        secret = self.etc.parent / "secret"
        secret.write_text("hunter\n")
        self.file.symlink_to(secret)  # SEC-3454 delta D2
        out = self.run_policy(0, 1)
        self.assertIn("readahead was not a plain file", out)
        self.assertNotIn("hunter", out)
        self.assertEqual(secret.read_text(), "hunter\n")
        os.mkfifo(self.file)
        out = self.run_policy(
            0, 1
        )  # run_policy's timeout: a read of the FIFO would block
        self.assertIn("readahead was not a plain file", out)
        self.assertFalse(self.file.exists())


if __name__ == "__main__":
    unittest.main()
