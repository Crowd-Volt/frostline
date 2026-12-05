"""#2133: the 4.38 service-user layout's old state (/var/lib/frostline on the host: every app, run and app data of the old team) was left
0755 after the move, so every account on a migrated team box could read it. The installer closes its top folder (root's, 0700, nothing
inside changed) at its end, on every install, but never while a team move is still to finish (that copy reads the old tree as the
service user). userns-setup.sh, which makes the same path as an empty mount point, never opens an existing one again."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2] / "kit"
INSTALL = (KIT / "install.sh").read_text()
USERNS_SETUP = (KIT / "userns-setup.sh").read_text()


def shell_function(name: str) -> str:
    i = INSTALL.index(f"{name}() {{")
    return INSTALL[i : INSTALL.index("\n}\n", i) + 3]


class CloseOldState(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        os.chmod(self.t, 0o755)
        self.old = self.t / "old"
        (self.old / "apps/A.app").mkdir(parents=True)
        (self.old / "apps/A.app/bin").write_text("exe")
        os.chmod(self.old, 0o755)
        os.chmod(self.old / "apps", 0o755)

    def close(self, *dirs: str, unsafe: str = "") -> subprocess.CompletedProcess[str]:
        # chown is recorded instead of run; the parents check (its own tests: test_root_helpers_review5) refuses `unsafe`
        script = (
            "set -euo pipefail\n"
            f'chown() {{ echo "chown $*" >> {self.t}/calls; }}\n'
            f"state_parents_ok() {{ [ \"$1\" != '{unsafe}' ]; }}\n"
            + shell_function("close_old_state")
            + "close_old_state "
            + " ".join(f"'{d}'" for d in dirs)
            + "\n"
        )
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=60
        )

    def mode(self, p: Path) -> int:
        return os.stat(p).st_mode & 0o777

    def test_the_top_folder_becomes_roots_alone_and_nothing_inside_changes(
        self,
    ) -> None:
        r = self.close(str(self.old))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mode(self.old), 0o700)
        self.assertEqual(
            self.mode(self.old / "apps"),
            0o755,
            "never recursive: the contents are untouched",
        )
        self.assertEqual((self.old / "apps/A.app/bin").read_text(), "exe")
        self.assertEqual(
            (self.t / "calls").read_text(), f"chown root:root -- {self.old}\n"
        )

    def test_it_is_the_same_on_a_second_install(self) -> None:
        self.assertEqual(self.close(str(self.old)).returncode, 0)
        r = self.close(str(self.old))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mode(self.old), 0o700)

    def test_a_missing_folder_a_link_and_a_relative_path_are_skipped(self) -> None:
        os.symlink(self.old, self.t / "link")
        r = self.close(str(self.t / "missing"), str(self.t / "link"), "old")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mode(self.old), 0o755, "a link is never followed")
        self.assertFalse((self.t / "calls").exists())

    def test_a_folder_under_a_parent_others_can_write_is_left_alone(self) -> None:
        r = self.close(str(self.old), unsafe=str(self.old))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("left as it is", r.stderr)
        self.assertEqual(self.mode(self.old), 0o755)


class WhereTheInstallerClosesIt(unittest.TestCase):
    def test_it_runs_after_the_team_move_is_registered_and_never_while_one_is_pending(
        self,
    ) -> None:
        at = INSTALL.index(
            'doit "The old state closed to every account but root" close_old_state /var/lib/frostline'
        )
        guard = INSTALL[INSTALL.rindex("\nif ", 0, at) : at]
        self.assertIn('[ "$PHASE" = apply ]', guard)
        self.assertIn('[ ! -f "$TEAM_PLAN" ] && [ ! -f "$TEAM_STARTED" ]', guard)
        # after the team's registration (the move's last step, which spends the plan) and after the copy itself
        self.assertLess(
            INSTALL.index('mv -f "$TEAM_PLAN" /etc/frostline/team-migration.done.json'),
            at,
        )
        self.assertLess(
            INSTALL.index(
                'doit "Move the service-user layout of $OLD_SVC to $ACCOUNT" move_old_layout'
            ),
            at,
        )
        line = INSTALL[at : INSTALL.index("\n", at)]
        self.assertIn('${OLD_STATE:+"$OLD_STATE"}', line)
        self.assertIn('${DONE_STATE:+"$DONE_STATE"}', line)

    def test_userns_setup_makes_the_mount_point_closed_and_never_reopens_one(
        self,
    ) -> None:
        self.assertIn(
            "[ -d /var/lib/frostline ] || install -d -m 0700 -o root -g root /var/lib/frostline",
            USERNS_SETUP,
        )
        for line in USERNS_SETUP.splitlines():
            if "/var/lib/frostline" in line and not line.lstrip().startswith("#"):
                self.assertNotIn("0755", line, line)


if __name__ == "__main__":
    unittest.main()
