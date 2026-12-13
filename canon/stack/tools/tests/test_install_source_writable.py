"""A folder given to --import-from or --xctest-platform that other accounts can change is refused, not just warned about: root
stores what it finds there in the shared store. These run install.sh's own lines: the path is resolved once and that path is
both checked and handed to setup, and for --xctest-platform everything inside the folder is checked too."""

import os
import re
import subprocess
import unittest
from pathlib import Path

from _scratch import scratch_dir

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()
STUBS = """FAIL=0; RUN_SETUP=1; KIT_ROUTE=download; STATE=/nonexistent; IMPORT_FROM="$1"; XCTEST="$2"; SWAP="$3"
ok() { :; }; warn() { :; }; bad() { FAIL=$((FAIL+1)); printf 'BAD %s: %s\\n' "$1" "$2"; }
runtime_here() { return 0; }; as_account() { echo '{"live": 0}'; }
"""
# what another account does once the folder has been checked: points the link it owns somewhere else
SWAP = """eval "$(declare -f others_can_write | sed '1s/others_can_write/checked_write/')"
others_can_write() { printf 'CHECKED %s\\n' "$1" >&2; checked_write "$@"; [ -z "$SWAP" ] || ln -sfn -- "$SWAP" "$XCTEST_LINK"; }
"""


def lines(start: str, end: str) -> str:
    m = re.search(re.escape(start) + r".*?(?=" + re.escape(end) + ")", INSTALL, re.S)
    if m is None:
        raise AssertionError(f"install.sh has no lines from {start!r} to {end!r}")
    return m.group(0)


class SourceWritableRefused(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(os.path.realpath(scratch_dir(self.addCleanup)))
        self.plat = self.t / "plat"
        (self.plat / "Library/Frameworks/XCTest.framework").mkdir(parents=True)
        (self.plat / "Library/Frameworks/XCTest.framework/XCTest").write_bytes(b"x")
        for p in (self.t, self.plat, *self.plat.rglob("*")):
            os.chmod(p, 0o755 if p.is_dir() else 0o644)
        if any(f"{self.t} can" not in x for x in self.run_block(xctest=str(self.t))[0]):
            self.skipTest(
                "the scratch folder's parents can be written by other accounts on this machine"
            )

    def run_block(
        self,
        *,
        xctest: str = "",
        import_from: str = "",
        swap: str = "",
        uid: int | None = None,
    ) -> tuple[list[str], str, list[str]]:
        """(BAD lines, the XCTEST setup is given, the paths checked) after install.sh's resolve-and-check lines"""
        script = (
            STUBS
            + lines("OTHERS_CAN_WRITE_PY='", "# ---- 0. kit and machine identity")
            + SWAP
            + lines(
                'if [ -n "$IMPORT_FROM" ]; then   # setup runs',
                '\nif runtime_here "$STATE"; then',
            )
            + '\necho "XCTEST=$XCTEST"\n'
        )
        env = dict(
            os.environ,
            SUDO_UID=str(os.getuid() if uid is None else uid),
            XCTEST_LINK=xctest,
        )
        done = subprocess.run(
            ["bash", "-c", script, "_", import_from, xctest, swap],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        out = done.stdout.splitlines()
        given = [x[len("XCTEST=") :] for x in out if x.startswith("XCTEST=")]
        if len(given) != 1:
            self.fail(f"no XCTEST line in {out!r}")
        checked = [
            x[len("CHECKED ") :]
            for x in done.stderr.splitlines()
            if x.startswith("CHECKED ")
        ]
        return [x for x in out if x.startswith("BAD ")], given[0], checked

    def test_a_private_platform_is_taken(self) -> None:
        self.assertEqual(
            self.run_block(xctest=str(self.plat)),
            ([], str(self.plat), [str(self.plat)]),
        )

    def test_a_link_swapped_after_the_check_does_not_change_what_setup_is_given(
        self,
    ) -> None:
        evil = self.t / "evil"
        evil.mkdir()
        os.chmod(evil, 0o777)
        link = self.t / "xct"
        link.symlink_to(self.plat)
        bad, given, checked = self.run_block(xctest=str(link), swap=str(evil))
        self.assertEqual(os.readlink(link), str(evil))  # the swap happened
        self.assertEqual(bad, [])
        self.assertEqual(checked, [str(self.plat)])
        self.assertEqual(given, str(self.plat))

    def test_a_world_writable_folder_inside_the_platform_is_refused(self) -> None:
        sub = self.plat / "Library/Frameworks/XCTest.framework/sub"
        sub.mkdir()
        os.chmod(sub, 0o777)
        bad, _, _ = self.run_block(xctest=str(self.plat))
        self.assertEqual(len(bad), 1, bad)
        self.assertIn(f"{sub} can be written by every account", bad[0])
        self.assertIn(
            "writable only by you or root, or copy it somewhere that is", bad[0]
        )

    def test_a_link_out_of_the_platform_is_refused(self) -> None:
        out = self.t / "elsewhere"
        out.mkdir()
        (self.plat / "Library/Frameworks/Other.framework").symlink_to(out)
        bad, _, _ = self.run_block(xctest=str(self.plat))
        self.assertEqual(len(bad), 1, bad)
        self.assertIn(f"is a link out of the folder, to {out}", bad[0])

    def test_a_world_writable_import_is_refused(self) -> None:
        dmg = self.t / "ios.dmg"
        dmg.write_bytes(b"x")
        os.chmod(dmg, 0o666)
        bad, _, _ = self.run_block(import_from=str(dmg))
        self.assertEqual(len(bad), 1, bad)
        self.assertIn(f"{dmg} can be written by every account", bad[0])

    def test_a_root_shell_names_sudo_for_the_admins_own_folder(self) -> None:
        if os.getuid() == 0:
            self.skipTest("needs a folder that root does not own")
        bad, _, _ = self.run_block(xctest=str(self.plat), uid=0)
        self.assertEqual(len(bad), 1, bad)
        self.assertIn(
            "run the installer through sudo from that account, or chown it to root",
            bad[0],
        )


if __name__ == "__main__":
    unittest.main()
