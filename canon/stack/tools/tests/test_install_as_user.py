#!/usr/bin/env python3
"""install.sh runs the account's programs with runuser, which passes the installer's descriptors on as sudo did not: none of
them may be the administrator's terminal or the install lock (REVIEW-1970 F1)."""

import os
import pty
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"
PROBE = (
    "import os, sys; "
    "fds = [os.readlink(f'/proc/self/fd/{n}') for n in os.listdir('/proc/self/fd') "
    "if os.path.exists(f'/proc/self/fd/{n}')]; "
    "sys.stderr.write('tty=%s lock=%s\\n' % ([os.isatty(i) for i in (0, 1, 2)], any('install.lock' in f for f in fds)))"
)


def as_user_source() -> str:
    src = INSTALL.read_text()
    start = src.index("as_user() {")
    return src[start : src.index("\n}\n", start) + 3]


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


if __name__ == "__main__":
    unittest.main()
