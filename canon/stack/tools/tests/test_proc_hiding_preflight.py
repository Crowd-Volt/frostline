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
            r'\*\) bad "proc hiding" "/proc is mounted hidepid=\$hide: .*mount --options-source=mtab -o remount,hidepid=invisible',
        )


TAB = "UUID=x / ext4 defaults 0 1\n"
HIDDEN = proc_line("rw,gid=986,hidepid=invisible")


class ProcPutBackForAnOlderKit(unittest.TestCase):
    """A switch to a kit from before #2134 (`frostline update --rollback` runs the newer installer over it) puts /proc back: that
    kit's core refuses its own steps under the team sync's hidepid=invisible,gid=frostline-proc (lab 4, 12-08)."""

    @classmethod
    def setUpClass(cls) -> None:
        m = re.search(
            r"^show_processes_for_kit\(\) \{.*?\n\}\n", INSTALL.read_text(), re.M | re.S
        )
        assert m, "install.sh has no show_processes_for_kit function"
        cls.fn = m.group(0)

    def switch(
        self,
        mountinfo: str,
        fstab: str,
        hides: bool = False,
        group: str = "frostline-proc:x:986:",
        mount_rc: int = 0,
        mv_fails: bool = False,
    ) -> tuple[int, list[str], str]:
        """the installer's step for a kit (its arbiter has hide_processes or not) -> (rc, what ran in order, fstab after)"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tools = root / "kit/stack/tools"
            tools.mkdir(parents=True)
            (tools / "frostline_arbiter.py").write_text(
                "def hide_processes() -> str:\n" if hides else "def op_team_sync():\n"
            )
            (root / "mountinfo").write_text(HOST + mountinfo)
            (root / "fstab").write_text(fstab)
            log = root / "log"
            log.write_text("")
            stubs = (
                f"getent() {{ [ -n {group!r} ] && echo {group!r}; }}\n"
                f'mount() {{ echo "mount $*" >> "$log"; return {mount_rc}; }}\n'
                'groupdel() { echo "groupdel $*" >> "$log"; }\n'
                + ("mv() { return 1; }\n" if mv_fails else "")
            )
            done = subprocess.run(
                [
                    "bash",
                    "-uo",  # as install.sh runs it (set +e from its line `set +e   # doit handles exit codes itself`)
                    "pipefail",
                    "-c",
                    stubs + self.fn + 'log=$1; show_processes_for_kit "$2" "$3" "$4"',
                    "-",
                    str(log),
                    str(root / "kit"),
                    str(root / "fstab"),
                    str(root / "mountinfo"),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            left = sorted(p.name for p in root.iterdir())
            self.assertNotIn("fstab.frostline.tmp", left)
            return (
                done.returncode,
                log.read_text().splitlines(),
                (root / "fstab").read_text(),
            )

    def test_an_older_kit_gets_the_plain_proc_back(self) -> None:
        rc, ran, tab = self.switch(
            HIDDEN, TAB + "proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            ran,
            [
                "mount --options-source=mtab -o remount,hidepid=off,gid=0 /proc",
                "groupdel frostline-proc",
            ],
        )
        self.assertEqual(tab, TAB)

    def test_the_admins_own_proc_options_stay(self) -> None:
        rc, ran, tab = self.switch(
            HIDDEN,
            "# proc /proc proc gid=986 0 0\n"
            + TAB
            + "proc /proc proc nosuid,nodev,hidepid=invisible,gid=986 0 0\n",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            tab,
            "# proc /proc proc gid=986 0 0\n"
            + TAB
            + "proc /proc proc nosuid,nodev 0 0\n",
        )

    def test_a_kit_with_hidden_proc_and_a_box_without_the_group_are_left_alone(
        self,
    ) -> None:
        tab = TAB + "proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n"
        self.assertEqual(self.switch(HIDDEN, tab, hides=True), (0, [], tab))
        self.assertEqual(self.switch(HIDDEN, tab, group=""), (0, [], tab))

    def test_hiding_the_team_sync_did_not_make_is_not_undone(self) -> None:
        other = "proc /proc proc defaults,hidepid=invisible,gid=4 0 0\n"
        rc, ran, tab = self.switch(proc_line("rw,gid=4,hidepid=invisible"), TAB + other)
        self.assertEqual((rc, ran, tab), (0, ["groupdel frostline-proc"], TAB + other))

    def test_a_plain_mount_still_loses_the_fstab_line(self) -> None:
        rc, ran, tab = self.switch(
            proc_line("rw,gid=986"),
            TAB + "proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n",
        )
        self.assertEqual((rc, ran, tab), (0, ["groupdel frostline-proc"], TAB))

    def test_a_failed_remount_fails_the_step_and_leaves_fstab(self) -> None:
        tab = TAB + "proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n"
        rc, ran, after = self.switch(HIDDEN, tab, mount_rc=32)
        self.assertNotEqual(rc, 0)
        self.assertEqual(
            (ran, after),
            (["mount --options-source=mtab -o remount,hidepid=off,gid=0 /proc"], tab),
        )

    def test_a_failed_fstab_write_fails_the_step(self) -> None:
        tab = TAB + "proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n"
        rc, ran, after = self.switch(HIDDEN, tab, mv_fails=True)
        self.assertNotEqual(rc, 0)
        self.assertEqual(
            (ran, after),
            (["mount --options-source=mtab -o remount,hidepid=off,gid=0 /proc"], tab),
        )

    def test_the_installer_runs_it_over_the_active_kit(self) -> None:
        text = INSTALL.read_text()
        self.assertIn('show_processes_for_kit "$(readlink -f -- "$PREFIX")"', text)
        self.assertIn("\nset +e   # doit handles exit codes itself\n", text)

    def test_this_kit_is_one_that_hides(self) -> None:
        """the kit check reads the active kit's arbiter for hide_processes: a rename would put /proc back on every team box update"""
        arbiter = INSTALL.parents[1] / "tools" / "frostline_arbiter.py"
        self.assertRegex(arbiter.read_text(), r"(?m)^def hide_processes\(")

    def test_only_the_whole_gid_counts(self) -> None:
        for gid in ("9860", "98"):
            with self.subTest(gid=gid):
                line = f"proc /proc proc defaults,hidepid=invisible,gid={gid} 0 0\n"
                rc, ran, tab = self.switch(
                    proc_line(f"rw,gid={gid},hidepid=invisible"), TAB + line
                )
                self.assertEqual(
                    (rc, ran, tab), (0, ["groupdel frostline-proc"], TAB + line)
                )

    def test_a_commented_proc_line_stays(self) -> None:
        tab = "#proc /proc proc defaults,hidepid=invisible,gid=986 0 0\n" + TAB
        rc, ran, after = self.switch(proc_line("rw"), tab)
        self.assertEqual((rc, ran, after), (0, ["groupdel frostline-proc"], tab))


if __name__ == "__main__":
    unittest.main()
