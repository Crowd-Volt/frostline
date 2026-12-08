"""The installer refuses a /proc whose hidepid makes the account's core refuse this kit's own steps (noaccess, ptraceable; invisible is
served through the namespace service, #2134 B'), unless the account is in the mount's gid= group; `frostline doctor`'s row is
canon/go/adapters/pyruntime/prochiding.go."""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"
HOST = "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"


def proc_line(options: str, point: str = "/proc") -> str:
    return f"24 22 0:22 / {point} rw,nosuid,nodev,noexec,relatime shared:5 - proc proc {options}\n"


class ProcHidingPreflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        m = re.search(
            r"^proc_hiding\(\) \{\n.*?^\}\n", INSTALL.read_text(), re.M | re.S
        )
        assert m, "install.sh has no proc_hiding function"
        cls.fn = m.group(0)

    def hiding(self, mountinfo: str, *groups: int) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".mountinfo") as f:
            f.write(mountinfo)
            f.flush()
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    self.fn + 'proc_hiding "$@"',
                    "x",
                    f.name,
                    *map(str, groups),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
        return done.stdout.strip()

    def test_each_hiding_mode_is_named_and_no_hiding_is_empty(self) -> None:
        for options, want in (
            ("rw", ""),
            ("rw,hidepid=off", ""),
            ("rw,hidepid=0", ""),
            ("rw,hidepid=invisible", "invisible"),
            ("rw,gid=986,hidepid=invisible", "invisible"),
            ("rw,hidepid=noaccess", "noaccess"),
            ("rw,hidepid=ptraceable", "ptraceable"),
            ("rw,hidepid=2", "2"),
        ):
            with self.subTest(options=options):
                self.assertEqual(self.hiding(HOST + proc_line(options), 1000), want)

    def test_the_mounts_gid_group_is_exempt(self) -> None:
        self.assertEqual(
            self.hiding(HOST + proc_line("rw,gid=986,hidepid=invisible"), 1000, 986), ""
        )
        self.assertEqual(
            self.hiding(HOST + proc_line("rw,gid=986,hidepid=invisible"), 1000, 9860),
            "invisible",
        )
        # the kernel weighs no group under ptraceable, and shows no gid= for group 0
        ptraceable = HOST + proc_line("rw,gid=986,hidepid=ptraceable")
        self.assertEqual(self.hiding(ptraceable, 1000, 986), "ptraceable")
        self.assertEqual(
            self.hiding(HOST + proc_line("rw,hidepid=invisible"), 1000, 0), ""
        )

    def test_the_last_proc_mount_counts_and_another_path_does_not(self) -> None:
        self.assertEqual(
            self.hiding(
                HOST + proc_line("rw,hidepid=invisible") + proc_line("rw"), 1000
            ),
            "",
        )
        self.assertEqual(
            self.hiding(
                HOST + proc_line("rw") + proc_line("rw,hidepid=invisible", "/x/proc"),
                1000,
            ),
            "",
        )

    def test_the_installer_takes_invisible_and_refuses_the_others_with_the_fix(
        self,
    ) -> None:
        text = INSTALL.read_text()
        self.assertIn(
            'hide=$(proc_hiding /proc/self/mountinfo $(id -G "$ACCOUNT"', text
        )
        self.assertIn(
            'invisible|2) ok "proc hiding"', text
        )  # #2134 B': the core asks the namespace service about its hidden steps
        self.assertRegex(
            text,
            r'\*\) bad "proc hiding" "/proc is mounted hidepid=\$hide: .*remount,hidepid=invisible',
        )


if __name__ == "__main__":
    unittest.main()
