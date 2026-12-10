"""A 4.38 team box (the service-user layout and the group frostline-users), or one whose team move by an older installer stopped half
way, is refused by install.sh before any change, --force included: alpha-4.38.33's installer moves it to per-member state, and this kit no
longer carries that move (frostline_migrate_team.py is gone). The detection and the refusal are cut from install.sh and run with the
/etc paths moved into a scratch folder and `getent` stubbed; a scratch tree standing for the box is compared before and after."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()
REFUSAL = "this box still has the 4.38 team layout (one service user's core for every member); install alpha-4.38.33 first to migrate it, then this release"
# who runs the move, what must be down first and where its steps are: TEAM-MIGRATION.md is only at git tag alpha-4.38.33
# (#2344 deleted it from main, and no kit ever shipped canon/docs)
NEXT = (
    "    Next: a team administrator (in both frostline-admin and frostline-users) runs alpha-4.38.33's installer, with every member's devices\n"
    "    down first (frostline down --all as each member); the steps are canon/docs/TEAM-MIGRATION.md at git tag alpha-4.38.33 (no kit ships it).\n"
    "  Nothing was changed.\n"
)


def detection() -> str:
    start = INSTALL.index("OLD_LAYOUT=0\n")
    return INSTALL[
        start : INSTALL.index('\nif [ "$MODE" = uninstall ]; then', start) + 1
    ]


def refusal() -> str:
    start = INSTALL.index("# ---- the 4.38 team layout: refused")
    return INSTALL[
        start : INSTALL.index("# ---- preflight result: stop before any change", start)
    ]


REPO = Path(__file__).resolve().parents[4]
REPO_DOC = re.compile(r"canon/[A-Za-z0-9_./-]+\.md")


class InstallerDocPointers(unittest.TestCase):
    def test_every_repo_doc_the_installer_names_exists_or_names_its_tag(self) -> None:
        """A repo doc the installer prints is in this tree, or the same line names the git tag that still has it."""
        for n, line in enumerate(INSTALL.splitlines(), 1):
            for doc in REPO_DOC.findall(line):
                if not (REPO / doc).is_file():
                    self.assertRegex(
                        line,
                        r"at git tag [\w.-]+",
                        f"install.sh:{n} names {doc}, which is not in the tree",
                    )


class OldTeamRefused(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.etc = self.t / "etc"
        (self.etc / "frostline").mkdir(parents=True)
        (self.etc / "sudoers.d").mkdir()
        (self.etc / "systemd/system").mkdir(parents=True)
        self.old = self.t / "var/lib/frostline"
        (self.old / "apps/A.app").mkdir(parents=True)
        (self.old / "apps/A.app/bin").write_text("exe")

    def tree(self) -> dict[str, tuple[int, int, bytes]]:
        out = {}
        for root, dirs, files in os.walk(self.t):
            for name in dirs + files:
                p = Path(root, name)
                st = p.lstat()
                out[str(p.relative_to(self.t))] = (
                    st.st_mode,
                    st.st_mtime_ns,
                    p.read_bytes() if p.is_file() else b"",
                )
        return out

    def install(self, group: bool) -> subprocess.CompletedProcess[str]:
        # everything after the refusal stands for the install's changes: reaching it is a failure
        script = (
            "set -uo pipefail\nFAIL=0; FORCE=1; MODE=install\n"
            'bad() { echo "FAIL $1: ${2:-}"; FAIL=$((FAIL+1)); }\n'
            f'getent() {{ [ "$1 $2" = "group frostline-users" ] && {"true" if group else "false"}; }}\n'
            + detection().replace("/etc/", f"{self.etc}/")
            + refusal()
            + f'touch {self.t}/changed; echo "PHASE=apply"\n'
        )
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=60
        )

    def test_a_4_38_team_box_is_refused_and_nothing_changes(self) -> None:
        (self.etc / "frostline/user").write_text("frostline\n")
        (self.etc / "sudoers.d/frostline").write_text(
            "%frostline-users ALL=(frostline) NOPASSWD: /opt/frostline/bin/frostline\n"
        )
        before = self.tree()
        r = self.install(group=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("FAIL team box: " + REFUSAL, r.stdout)
        self.assertIn(NEXT, r.stdout)
        self.assertNotIn("PHASE=apply", r.stdout)
        self.assertEqual(self.tree(), before)

    def test_a_team_move_that_stopped_half_way_is_refused(self) -> None:
        (self.etc / "frostline/team-migration.json").write_text("{}")
        (self.etc / "frostline/team-migration.started").write_text("")
        before = self.tree()
        r = self.install(group=False)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(REFUSAL, r.stdout)
        self.assertEqual(self.tree(), before)

    def test_a_single_user_old_layout_and_a_new_box_go_on(self) -> None:
        r = self.install(group=False)  # nothing of the old layout
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PHASE=apply", r.stdout)
        (self.etc / "frostline/user").write_text(
            "frostline\n"
        )  # the 4.38 service-user layout of one person: moved as before
        r = self.install(group=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PHASE=apply", r.stdout)
        self.assertNotIn("team box", r.stdout)

    def test_the_refusal_comes_before_the_first_change(self) -> None:
        at = INSTALL.index("# ---- the 4.38 team layout: refused")
        self.assertLess(at, INSTALL.index('[ "$MODE" = install ] && PHASE=apply'))
        self.assertLess(
            at, INSTALL.index("# ---- preflight result: stop before any change")
        )
        self.assertNotIn("frostline_migrate_team", INSTALL)


if __name__ == "__main__":
    unittest.main()
