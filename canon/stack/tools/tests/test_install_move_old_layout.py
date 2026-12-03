"""install.sh's move of a service-user box (4.38 and older) into the account's own state: root only reads the old tree and the
account writes its own folders (REVIEW tenancy-p1 I1). The function is cut from install.sh and run with `as_account` standing
for the current user and stub system commands; the old state is a scratch tree with a link and a hard link in it."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"


def function() -> str:
    s = INSTALL.read_text()
    i = s.index("move_old_layout() {")
    body = s[i : s.index("\n}\n", i) + 3]
    # the copy half: what comes after the old units, sudo rules and policy are removed
    return "move_state() {\n" + body[body.index('  [ -d "$OLD_STATE" ] || return 0') :]


class MoveOldLayout(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old, self.new = self.t / "old", self.t / "home/state"
        (self.old / "apps/A.app").mkdir(parents=True)
        (self.old / "apps/A.app/bin").write_text("exe")
        os.link(self.old / "apps/A.app/bin", self.old / "apps/A.app/bin2")
        os.symlink("/etc/passwd", self.old / "apps/A.app/link")
        (self.old / "appdata").mkdir()
        (self.old / "appdata/d").write_text("data")
        (self.old / "cache").mkdir()
        (self.old / "cache/rt").write_text("runtime")
        (self.old / "core").mkdir()
        (self.old / "core/core.json").write_text("{}")  # not moved: rebuilt
        (self.t / "home").mkdir()

    def run_move(self, before: str = "") -> subprocess.CompletedProcess[str]:
        script = (
            "set -euo pipefail\n"
            f"OLD_TEAM=0 OLD_STATE={self.old} STATE={self.new} MOVE_DIRS='apps appdata appdata-snapshots snapshots runs logs'\n"
            'as_account() { "$@"; }\n'
            'as_user() { shift; "$@"; }; OLD_SVC=old; state_parents_ok() { return 0; }\n'
            + before
            + "\n"
            + function()
            + "move_state\n"
        )
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=60
        )

    def test_apps_data_and_runtime_move_and_the_rest_stays(self) -> None:
        r = self.run_move()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.new / "apps/A.app/bin").read_text(), "exe")
        self.assertEqual((self.new / "appdata/d").read_text(), "data")
        self.assertFalse(
            (self.new / "cache").exists(),
            "the sealed runtime is made again for the account",
        )
        self.assertFalse((self.new / "core").exists())
        self.assertTrue(
            (self.old / "apps/A.app/bin").exists(), "the old state is untouched"
        )
        self.assertEqual(
            os.stat(self.new / "apps/A.app/bin").st_ino,
            os.stat(self.new / "apps/A.app/bin2").st_ino,
        )
        self.assertTrue(
            os.path.islink(self.new / "apps/A.app/link"), "links stay links"
        )
        self.assertEqual(os.stat(self.new / "apps").st_mode & 0o777, 0o700)
        self.assertEqual(
            os.stat(self.new).st_mode & 0o777,
            0o700,
            "the state folder is made 0700 (the core refuses another mode), whatever the umask",
        )
        self.assertEqual(
            sorted(p.name for p in self.new.iterdir()), ["appdata", "apps"]
        )

    def test_the_state_folder_is_made_0700_whatever_the_umask(self) -> None:
        # lab 5, 12-01: `mkdir -p` made STATE 0775 (umask 002); state_dirs never chmods an existing folder, and the namespace service
        # refused it ("must be a directory of yours with mode 700"), so the core unit never started after the first migration
        r = self.run_move("umask 002")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.stat(self.new).st_mode & 0o777, 0o700)

    def test_what_the_account_already_has_is_never_replaced(self) -> None:
        self.new.mkdir(parents=True)
        (self.new / "apps").mkdir()
        (self.new / "apps/mine").write_text("mine")
        r = self.run_move()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([p.name for p in (self.new / "apps").iterdir()], ["mine"])
        self.assertTrue((self.new / "appdata/d").exists())

    def test_a_planted_moving_link_is_not_followed(self) -> None:
        decoy = self.t / "decoy"
        decoy.mkdir(mode=0o755)
        self.new.mkdir(parents=True)
        os.symlink(decoy, self.new / "apps.moving")
        r = self.run_move()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            list(decoy.iterdir()), [], "nothing was written through the planted link"
        )
        self.assertEqual(os.stat(decoy).st_mode & 0o777, 0o755)
        self.assertEqual((self.new / "apps/A.app/bin").read_text(), "exe")

    def test_the_old_wrapper_that_hides_the_new_one_goes(self) -> None:
        text = INSTALL.read_text()
        i = text.index("move_old_layout() {")
        body = text[i : text.index("\n}\n", i)]
        self.assertIn("rm -f /usr/local/sbin/frostline", body)
        self.assertIn(
            "# frostline (install.sh)", body
        )  # only a wrapper the installer wrote


if __name__ == "__main__":
    unittest.main()
