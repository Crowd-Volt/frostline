#!/usr/bin/env python3
"""install.sh runs the account's programs with runuser, which passes the installer's descriptors on as sudo did not: none of
them may be the administrator's terminal or the install lock (REVIEW-1970 F1)."""

import contextlib
import grp
import io
import os
import pty
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"
PROBE = (
    "import os, sys; "
    "fds = [os.readlink(f'/proc/self/fd/{n}') for n in os.listdir('/proc/self/fd') "
    "if os.path.exists(f'/proc/self/fd/{n}')]; "
    "sys.stderr.write('tty=%s lock=%s\\n' % ([os.isatty(i) for i in (0, 1, 2)], any('install.lock' in f for f in fds)))"
)


def shell_function(name: str) -> str:
    src = INSTALL.read_text()
    start = src.index(f"\n{name}() {{") + 1
    return src[start : src.index("\n}\n", start) + 3]


def as_user_source() -> str:
    return "AS_STDIN=\n" + shell_function("no_root_fds") + shell_function("as_user")


def bash(script: str, fed: str = "") -> str:
    return subprocess.run(
        ["bash", "-c", script],
        input=fed,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


class AsUser(unittest.TestCase):
    def on_a_terminal(self, body: str) -> str:
        """BODY with as_user defined (the account switch replaced by a plain `env`), all three of the script's own
        descriptors on a terminal; returns what reached the screen"""
        with tempfile.TemporaryDirectory() as d:
            script = (
                "user_cmd() { AS=(env); }\n"
                + as_user_source()
                + f'exec {{install_lock}}>>"{d}/install.lock"\nPROBE="{PROBE}"\n'
                + body
            )
            master, slave = pty.openpty()
            seen = bytearray()

            def drain() -> None:
                while True:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        return
                    if not chunk:
                        return
                    seen.extend(chunk)

            reader = threading.Thread(target=drain)
            reader.start()
            try:
                subprocess.run(
                    ["bash", "-c", script],
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    timeout=60,
                    check=True,
                )
            finally:
                os.close(slave)
                reader.join(timeout=30)
                os.close(master)
            return seen.decode().replace("\r", "")

    def test_the_account_gets_no_terminal_and_no_install_lock(self) -> None:
        for redirect in ("", " >/dev/null", " 2>&1 >/dev/null"):
            with self.subTest(redirect=redirect):
                said = self.on_a_terminal(f'as_user x python3 -c "$PROBE"{redirect}\n')
                self.assertIn("tty=[False, False, False] lock=False", said)

    def test_what_a_caller_captures_holds_no_error_output(self) -> None:
        said = self.on_a_terminal(
            "v=$(as_user x sh -c 'echo out; echo oops >&2')\nprintf 'captured=[%s]\\n' \"$v\"\n"
        )
        self.assertIn("captured=[out]", said)
        self.assertIn("oops", said)

    def test_the_status_of_the_program_is_the_status(self) -> None:
        said = self.on_a_terminal(
            "as_user x sh -c 'exit 7' || echo rc=$?\nv=$(as_user x sh -c 'exit 5') || echo captured-rc=$?\n"
        )
        self.assertIn("rc=7", said)
        self.assertIn("captured-rc=5", said)

    def test_the_account_switch_starts_in_the_root_folder(self) -> None:
        self.assertIn("env -i -C / HOME=", INSTALL.read_text())

    def piped(self, body: str, fed: str = "rest of root's script\n") -> str:
        return bash("user_cmd() { AS=(env); }\n" + as_user_source() + body, fed)

    def test_the_account_reads_nothing_of_the_installers_stdin(self) -> None:
        """REVIEW-1970b N1 / SEC-1965b F5: `ssh box sudo bash install.sh <<EOF` gave an account's program the rest"""
        said = self.piped("as_user x sh -c 'echo got=[$(cat)]'\ncat\n")
        self.assertEqual(said, "got=[]\nrest of root's script\n")

    def test_a_pipe_the_caller_made_reaches_the_program_that_asks_for_it(self) -> None:
        said = self.piped(
            "echo state | AS_STDIN=1 as_user x cat\nas_user x sh -c 'echo then=[$(cat)]'\n"
        )
        self.assertEqual(said, "state\nthen=[]\n")
        self.assertRegex(
            INSTALL.read_text(), r"\| AS_STDIN=1 as_account tar --strip-components=1"
        )

    def test_the_account_gets_no_descriptor_of_roots_log(self) -> None:
        look = "sh -c 'readlink /proc/self/fd/1 >&2; readlink /proc/self/fd/2'"
        with tempfile.TemporaryDirectory() as d:
            for redirect in (
                '>>"$LOG" 2>&1',
                '>>"$LOG" 2>>"$LOG.err"',
                '2>>"$LOG" >"$LOG.out"',
            ):
                with self.subTest(redirect=redirect):
                    for old in Path(d).iterdir():
                        old.unlink()
                    self.piped(f'LOG="{d}/log"\nas_user x {look} {redirect}\n')
                    kept = "".join(f.read_text() for f in Path(d).iterdir()).split()
                    self.assertEqual([k.split(":")[0] for k in kept], ["pipe", "pipe"])

    def test_output_and_error_output_stay_apart_and_the_status_is_kept(self) -> None:
        said = self.piped(
            "v=$(as_user x sh -c 'echo out; echo oops >&2; exit 6' 2>/dev/null) || echo rc=$? v=$v\n"
        )
        self.assertEqual(said, "rc=6 v=out\n")


class ExtractAccount(unittest.TestCase):
    """SEC-1965b F3: the installer makes the account 7-Zip runs as"""

    def run_it(self, entry: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as d:
            script = (
                f'cd "{d}"; printf "%s" "{entry}" > passwd\n'
                "getent() { grep . passwd; }\n"
                'useradd() { echo "$*" > called; echo "frostline-extract:x:996:996::/nonexistent:/usr/sbin/nologin" > passwd; }\n'
                + shell_function("extract_account")
                + "extract_account frostline-extract 2>/dev/null; echo $?; cat called 2>/dev/null || true\n"
            )
            rc, _, called = bash(script).partition("\n")
        return int(rc), called.strip()

    def test_it_is_created_as_a_system_account_that_cannot_log_in(self) -> None:
        rc, called = self.run_it("")
        self.assertEqual(rc, 0)
        self.assertEqual(
            called,
            "--system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin frostline-extract",
        )

    def test_one_that_can_log_in_or_is_root_is_refused(self) -> None:
        for entry in (
            "frostline-extract:x:1001:1001::/home/x:/bin/bash",
            "frostline-extract:x:0:0::/:/usr/sbin/nologin",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(self.run_it(entry + "\n"), (1, ""))

    def test_setup_makes_it_before_it_unpacks(self) -> None:
        src = INSTALL.read_text()
        self.assertLess(
            src.index("extract_account frostline-extract\n"),
            src.index('log "RUN frostline_store.py build"'),
        )


class ImportSource(unittest.TestCase):
    """SEC-1965b F6: a source more accounts than root and the caller can change is named"""

    CALLER, BOB, OWN, STAFF = 1000, 1001, 1000, 50

    def said(self, tree: dict[str, tuple[int, int, int]], acl: bool = False) -> str:
        src = INSTALL.read_text()
        code = re.search(r"^OTHERS_CAN_WRITE_PY='\n(.*?)^'\n", src, re.S | re.M)
        assert code
        users = [
            pwd.struct_passwd((n, "x", u, g, "", "/", "/bin/sh"))
            for n, u, g in (
                ("root", 0, 0),
                ("sam", self.CALLER, self.OWN),
                ("bob", self.BOB, self.BOB),
            )
        ]

        def lstat(path: str) -> os.stat_result:
            uid, gid, mode = tree.get(path, (0, 0, 0o755))
            return os.stat_result((stat.S_IFDIR | mode, 0, 0, 1, uid, gid, 0, 0, 0, 0))

        def group(gid: int) -> grp.struct_group:
            return grp.struct_group(
                ("g", "x", gid, ["bob"] if gid == self.STAFF else [])
            )

        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["-c", "/a/b", str(self.CALLER)]),
            mock.patch.object(os, "lstat", lstat),
            mock.patch.object(
                os, "listxattr", return_value=["system.posix_acl_access"] if acl else []
            ),
            mock.patch.object(pwd, "getpwall", return_value=users),
            mock.patch.object(
                pwd, "getpwuid", lambda u: next(p for p in users if p.pw_uid == u)
            ),
            mock.patch.object(
                pwd, "getpwnam", lambda n: next(p for p in users if p.pw_name == n)
            ),
            mock.patch.object(grp, "getgrgid", group),
            contextlib.redirect_stdout(out),
        ):
            exec(code.group(1), {"__name__": "check"})
        return out.getvalue().strip()

    def test_the_callers_and_roots_are_quiet(self) -> None:
        self.assertEqual(
            self.said({"/a/b": (self.CALLER, self.OWN, 0o775), "/a": (0, 0, 0o1777)}),
            "",
        )

    def test_another_accounts_file_or_folder_above_it_is_named(self) -> None:
        self.assertEqual(
            self.said({"/a/b": (self.BOB, self.BOB, 0o755)}), "/a/b belongs to bob"
        )
        self.assertEqual(
            self.said({"/a/b": (0, 0, 0o755), "/a": (self.BOB, 0, 0o1755)}),
            "/a belongs to bob",
        )

    def test_write_bits_for_others_are_named(self) -> None:
        self.assertEqual(
            self.said({"/a": (0, 0, 0o757)}), "/a can be written by every account"
        )
        self.assertEqual(
            self.said({"/a/b": (self.CALLER, self.STAFF, 0o775)}),
            "/a/b can be written by bob",
        )
        self.assertEqual(
            self.said({"/a/b": (self.CALLER, self.OWN, 0o775)}, acl=True),
            "/a/b has an access list that lets more accounts write",
        )


if __name__ == "__main__":
    unittest.main()
