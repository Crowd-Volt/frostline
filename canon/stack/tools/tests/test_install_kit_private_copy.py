"""install.sh reads a kit archive (--kit FILE or the one beside the script) only from its own copy in a folder of its own, and
refuses one that another account can change."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()


def shell_function(name: str) -> str:
    i = INSTALL.index(f"{name}() {{")
    return INSTALL[i : INSTALL.index("\n}\n", i) + 3]


def helpers() -> str:
    i = INSTALL.index("OTHERS_CAN_WRITE_PY='")
    found = re.search(r"^others_can_write\(\) \{.*\}\n", INSTALL, re.M)
    if found is None:
        raise AssertionError("install.sh has no others_can_write")
    one_line = found.group(0)
    return (
        INSTALL[i : INSTALL.index("\n'\n", i) + 3]
        + one_line
        + shell_function(
            "on_exit"
        )  # the installer's one EXIT trap: the copy goes (no PHASE here: nothing else runs)
        + shell_function("private_kit_copy")
    )


class PrivateKitCopy(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tar = self.t / "frostline-kit-test.tar"
        self.tar.write_bytes(b"the checked kit")
        os.chmod(self.tar, 0o644)

    def run_copy(
        self, after: str = "", kit: Path | None = None, sudo_uid: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        script = (
            "set -euo pipefail\n"
            'bad() { echo "BAD $1: $2"; }\n'
            + helpers()
            + f"KIT='{kit or self.tar}'\n"
            + 'if private_kit_copy "$KIT"; then echo "KIT=$KIT"; stat -c "DIR %u %a" -- "$(dirname -- "$KIT")"; fi\n'
            + after
        )
        env = {k: v for k, v in os.environ.items() if k != "SUDO_UID"}
        if sudo_uid is not None:
            env["SUDO_UID"] = str(sudo_uid)
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env
        )

    def test_the_installer_reads_a_copy_in_a_folder_of_its_own(self) -> None:
        r = self.run_copy(f"printf 'swapped' > '{self.tar}'; cat -- \"$KIT\"; echo\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("BAD", r.stdout)
        found = re.search(r"^KIT=(.*)$", r.stdout, re.M)
        if found is None:
            self.fail(r.stdout)
        kit = found.group(1)
        self.assertNotEqual(kit, str(self.tar))
        self.assertEqual(Path(kit).name, self.tar.name)
        self.assertIn(f"DIR {os.getuid()} 700", r.stdout)
        self.assertIn(
            "the checked kit",
            r.stdout,
            "a change to the named file after the copy is not what is read",
        )
        self.assertFalse(
            Path(kit).parent.exists(), "the copy goes when the installer ends"
        )

    def test_an_archive_every_account_can_write_is_refused(self) -> None:
        os.chmod(self.tar, 0o666)
        r = self.run_copy()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"BAD kit: {self.tar} can be written by every account", r.stdout)
        self.assertNotIn("KIT=", r.stdout)

    def test_an_archive_in_a_folder_every_account_can_write_is_refused(self) -> None:
        os.chmod(self.t, 0o777)
        r = self.run_copy()
        self.assertIn(f"BAD kit: {self.t} can be written by every account", r.stdout)
        self.assertNotIn("KIT=", r.stdout)

    def test_a_link_another_account_owns_is_refused(self) -> None:
        # the admin is another account: this test's own link to a root-owned file stands in for a link someone else planted
        link = self.t / "link.tar"
        link.symlink_to("/etc/passwd")
        r = self.run_copy(kit=link, sudo_uid=os.getuid() + 4242)
        self.assertIn(f"BAD kit: {link} belongs to ", r.stdout)
        self.assertNotIn("KIT=", r.stdout)

    def test_your_own_link_is_followed(self) -> None:
        link = self.t / "link.tar"
        link.symlink_to(self.tar)
        r = self.run_copy(kit=link)
        self.assertNotIn("BAD", r.stdout)
        self.assertIn("KIT=", r.stdout)


class EveryReadIsOfTheCopy(unittest.TestCase):
    def test_the_archive_branch_copies_before_its_first_read(self) -> None:
        start = INSTALL.index('elif [ -n "$KIT" ]; then\n  KIT_FROM=$KIT')
        branch = INSTALL[start : INSTALL.index("\nfi\n", start)]
        copy = branch.index('private_kit_copy "$KIT"')
        for read in ('od -An -tx1 -N4 -- "$KIT"', 'tar -tf "$KIT"', 'tar -xOf "$KIT"'):
            self.assertIn(read, branch)
            self.assertLess(copy, branch.index(read), read)


if __name__ == "__main__":
    unittest.main()
