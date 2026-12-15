"""install.sh's logs and background package job. The folder of the install log is not root's alone on Ubuntu (/var/log is
group-writable and not sticky), so each log is opened once as a fresh plain file of the installing user, checked on the open
descriptor, and written only through it; nothing root runs or reads back lives next to it. The package job keeps its output and
status in a private folder. Runs unprivileged: the "root" of the checks is the current user."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit/install.sh"


def install_text() -> str:
    return INSTALL.read_text()


def fn(name: str) -> str:
    m = re.search(rf"^{name}\(\) *\{{[^\n]*\n.*?^\}}\n", install_text(), re.S | re.M)
    assert m, f"{name} not found in install.sh"
    return m.group(0)


class OpenLog(unittest.TestCase):
    """open_log makes the log a fresh plain file and keeps writing to that file whatever later happens to its name"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.log = self.t / "install.log"
        self.other = self.t / "other"
        self.other.write_text("kept\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def bash(self, body: str) -> subprocess.CompletedProcess[str]:
        script = f"set -u\nLOG={self.log}\n{fn('open_log')}\n{body}\n"
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=30
        )

    def test_a_link_at_the_name_is_never_written_through(self) -> None:
        self.log.symlink_to(self.other)
        r = self.bash('open_log "$LOG" FD && echo "line" >&"$FD" && echo OPENED')
        self.assertIn("OPENED", r.stdout, r.stderr)
        self.assertEqual(self.other.read_text(), "kept\n")
        self.assertFalse(self.log.is_symlink())
        self.assertEqual(self.log.read_text(), "line\n")

    def test_a_fifo_at_the_name_is_replaced_never_opened(self) -> None:
        os.mkfifo(
            self.log
        )  # opening a FIFO for writing waits for a reader: root would hang here
        r = self.bash('open_log "$LOG" FD && echo line >&"$FD" && echo OPENED')
        self.assertIn("OPENED", r.stdout, r.stderr)
        self.assertTrue(self.log.is_file())
        self.assertEqual(self.log.read_text(), "line\n")

    def test_an_old_file_under_the_name_is_replaced_not_reused(self) -> None:
        self.log.write_text("old run\n")
        kept = self.t / "kept"
        os.link(
            self.log, kept
        )  # whoever linked the old file keeps it, and never sees the new one
        r = self.bash('open_log "$LOG" FD && echo new >&"$FD"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log.read_text(), "new\n")
        self.assertEqual(kept.read_text(), "old run\n")

    def test_writes_follow_the_file_not_the_name(self) -> None:
        moved = self.t / "moved"
        r = self.bash(
            f'open_log "$LOG" FD; echo one >&"$FD"; mv "$LOG" {moved}; ln -s {self.other} "$LOG"; echo two >&"$FD"'
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(moved.read_text(), "one\ntwo\n")
        self.assertEqual(self.other.read_text(), "kept\n")

    def test_a_dangling_link_at_the_name_creates_nothing(self) -> None:
        target = self.t / "made-by-root"
        self.log.symlink_to(target)
        r = self.bash('open_log "$LOG" FD && echo OPENED')
        self.assertIn("OPENED", r.stdout, r.stderr)
        self.assertFalse(target.exists())
        self.assertFalse(self.log.is_symlink())

    def test_a_folder_swapped_in_after_root_went_in_is_never_used(self) -> None:
        # after root opened the log in its folder, the folder is renamed away and one with a link named "new" takes its place
        r = self.bash(
            'mv() { d=$PWD; command mv "$d" "$d.moved"; mkdir -m 0700 "$d"; '
            f'ln -s {self.other} "$d/new"; command mv "$@"; }}\n'
            'open_log "$LOG" FD && echo line >&"$FD" && echo OPENED'
        )
        self.assertIn("OPENED", r.stdout, r.stderr)
        self.assertEqual(self.other.read_text(), "kept\n")
        self.assertEqual(self.log.read_text(), "line\n")

    def test_a_folder_swapped_in_before_root_went_in_is_refused(self) -> None:
        # the folder mktemp made is renamed away before root enters it; the one in its place is not root's own empty 0700 one
        r = self.bash(
            'mktemp() { local d; d=$(command mktemp "$@") || return; command mv "$d" "$d.moved"; mkdir -m 0755 "$d"; '
            f'ln -s {self.other} "$d/new"; echo "$d"; }}\n'
            'if open_log "$LOG" FD; then echo OPENED; else echo REFUSED; fi'
        )
        self.assertIn("REFUSED", r.stdout, r.stderr)
        self.assertEqual(self.other.read_text(), "kept\n")
        self.assertFalse(self.log.exists())

    def test_a_hard_link_made_before_the_check_is_refused(self) -> None:
        # the readlink stand-in runs between the open and the check
        keep = self.t / "kept-link"
        r = self.bash(
            f'readlink() {{ ln "$LOG" {keep}; command readlink "$@"; }}\n'
            'if open_log "$LOG" FD; then echo OPENED; else echo REFUSED; fi'
        )
        self.assertIn("REFUSED", r.stdout, r.stderr)
        self.assertTrue(keep.exists())

    def test_a_file_moved_off_the_name_before_the_check_is_refused(self) -> None:
        # the file root opened now sits elsewhere, and the name is a link to it
        away = self.t / "away"
        r = self.bash(
            f'readlink() {{ mv "$LOG" {away}; ln -s {away} "$LOG"; command readlink "$@"; }}\n'
            'if open_log "$LOG" FD; then echo OPENED; else echo REFUSED; fi'
        )
        self.assertIn("REFUSED", r.stdout, r.stderr)

    def test_the_shell_keeps_its_stderr(self) -> None:
        r = self.bash('open_log "$LOG" FD && echo seen >&2')
        self.assertEqual(r.stderr, "seen\n")

    def test_tee_and_the_descriptor_append_to_one_file(self) -> None:
        r = self.bash(
            'open_log "$LOG" FD; echo one >&"$FD"; echo two | tee -a "/dev/fd/$FD" >/dev/null; echo three >&"$FD"'
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log.read_text(), "one\ntwo\nthree\n")


class ReadBack(unittest.TestCase):
    def test_package_job_uses_the_private_folder(self) -> None:
        t = install_text()
        self.assertEqual(
            re.findall(r"\$\{?LOG\}?\.[A-Za-z]", t), []
        )  # no sibling of the log
        # every write to the install log goes through the checked descriptor, never the name
        self.assertEqual(re.findall(r'>>? *"\$LOG"|tee -a "\$LOG"', t), [])
        self.assertIn("WORK=$(mktemp -d /run/frostline-install.XXXXXXXX)", t)
        self.assertIn('>> "$WORK/packages"', t)
        self.assertIn('cat "$WORK/packages" >&"$LOGFD"', t)
        self.assertIn('rm -rf -- "$WORK"', t)


class OtherAccounts(unittest.TestCase):
    """a program root starts as another account holds no descriptor of root's install log or install lock"""

    def test_as_user_closes_the_log_and_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "install.log"
            script = (
                f"set -u\nLOG={log}\nAS_STDIN=\n{fn('no_root_fds')}{fn('as_user')}"
                "user_cmd() { AS=(env); }\n"
                'exec {LOGFD}>>"$LOG"; exec {install_lock}>>"$LOG"\n'
                'echo "fds $LOGFD $install_lock"\n'
                "as_user nobody sh -c 'ls /proc/$$/fd'\n"
            )
            r = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.split("\n")
        fds = lines[0].split()[1:]
        child = set(lines[1:])
        self.assertTrue(fds)
        for fd in fds:
            self.assertNotIn(fd, child)

    def test_every_other_account_start_closes_them(self) -> None:
        t = install_text()
        for m in re.finditer(r'"\$\{AS\[@\]\}"', t):
            line = t[t.rindex("\n", 0, m.start()) + 1 : m.start()]
            inside_as_user = t.rfind("as_user() {", 0, m.start()) > t.rfind(
                "\n}\n", 0, m.start()
            )
            self.assertTrue(inside_as_user or "no_root_fds" in line, line)
            if (
                not inside_as_user
            ):  # its output reaches root's stdout through a pipe of its own
                end = t.index("; then", m.start())
                self.assertIn("2>&1 | cat )", t[m.start() : end])


class ExitTrap(unittest.TestCase):
    def test_on_exit_never_reads_the_callers_environment(self) -> None:
        t = install_text()
        trap = t.index("\ntrap on_exit EXIT\n")
        self.assertIn('KIT_COPY_DIR=""; PHASE=""', t[t.rindex("\n}\n", 0, trap) : trap])


if __name__ == "__main__":
    unittest.main()
