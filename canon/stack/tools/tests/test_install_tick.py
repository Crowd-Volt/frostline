#!/usr/bin/env python3
"""Founder rule (no silent install step): on a terminal, a running installer step shows its time spent, redrawn every
second, and the redraw never outlives the step or the shell that started it.

MEASURED 12-14, fresh VM in a pseudo-terminal: before this, a step printed nothing until it ended (package lists 14 s, the
account's views 24 s)."""

import os
import pty
import re
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"


def shell_function(name: str) -> str:
    src = INSTALL.read_text()
    start = src.index(f"\n{name}() {{") + 1
    end = (
        src.index("\n", start)
        if src[start:].split("\n", 1)[0].rstrip().endswith("}")
        else src.index("\n}\n", start) + 2
    )
    return src[start:end] + "\n"


def prelude(log: str) -> str:
    return (
        f'PHASE=apply VERBOSE=0 LOG="{log}" G= N= D= R= OKM=+ BADM=x TICK=\nexec {{LOGFD}}>>"$LOG"\nlog() {{ :; }}\n'
        + "".join(
            shell_function(n) for n in ("doit_tick", "tick_start", "tick_stop", "doit")
        )
    )


class Tick(unittest.TestCase):
    def run_on_a_terminal(self, body: str, linger: float = 0.0) -> tuple[str, str]:
        """BODY after the step functions, stdout and stderr on a terminal; returns (what reached the screen by the time
        bash ended, what arrived in the LINGER seconds after)"""
        with tempfile.TemporaryDirectory() as d:
            master, slave = pty.openpty()
            seen = bytearray()
            lock = threading.Lock()

            def drain() -> None:
                while True:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        return
                    if not chunk:
                        return
                    with lock:
                        seen.extend(chunk)

            reader = threading.Thread(target=drain, daemon=True)
            reader.start()
            try:
                subprocess.run(
                    ["bash", "-c", prelude(f"{d}/log") + body],
                    stdin=subprocess.DEVNULL,
                    stdout=slave,
                    stderr=slave,
                    timeout=60,
                    check=False,
                )
                time.sleep(0.3)
                with lock:
                    at_end = bytes(seen)
                time.sleep(linger)
                with lock:
                    after = bytes(seen[len(at_end) :])
            finally:
                os.close(slave)
                os.close(master)
                reader.join(timeout=5)
            return at_end.decode(errors="replace"), after.decode(errors="replace")

    def test_a_running_step_shows_its_time_spent(self) -> None:
        said, _ = self.run_on_a_terminal('doit "Slow step" sleep 2.4\n')
        live = re.findall(r"\r\x1b\[K  … Slow step +(\d+)s", said)
        self.assertGreaterEqual(
            len(set(live)), 2, said
        )  # redrawn with a growing time (exact seconds vary with load)
        self.assertEqual(live, sorted(live, key=int))
        self.assertRegex(
            said, r"\r\x1b\[K  \+ Slow step +\d+s\r?\n"
        )  # the done line replaces the live one

    def test_a_step_estimate_is_shown(self) -> None:
        said, _ = self.run_on_a_terminal(
            'DOIT_EST="usually about 25 s" doit "Views" sleep 1.2\n'
        )
        self.assertIn("(usually about 25 s)", said)

    def test_no_live_line_when_not_on_a_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = subprocess.run(
                ["bash", "-c", prelude(f"{d}/log") + 'doit "Slow step" sleep 1.3\n'],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            ).stdout
        self.assertRegex(
            out, r"\A  \+ Slow step +\d+s\n\Z"
        )  # only the done line: no live redraw off a terminal

    def test_the_redraw_ends_with_the_shell_that_started_it(self) -> None:
        # set -e ends the shell inside the step (doit's own failure lines are never reached): nothing may go on drawing
        said, after = self.run_on_a_terminal(
            'set -e\ndoit "Dies" sh -c "sleep 1.2; exit 3"\necho unreachable\n',
            linger=2.5,
        )
        self.assertNotIn("unreachable", said)
        self.assertLessEqual(after.count("Dies"), 1, after)

    def test_a_failing_step_clears_the_live_line_before_its_error(self) -> None:
        said, after = self.run_on_a_terminal(
            '( doit "Fails" sh -c "sleep 1.2; echo boom; exit 3" ) || echo rc=$?\n',
            linger=1.5,
        )
        self.assertRegex(said, r"\r\x1b\[K  x Fails\r?\n")
        self.assertIn("rc=1", said)
        self.assertEqual(after, "")

    def installer_folder(self, d: str) -> str:
        """The installer's EXIT trap over a private folder of its own, as install.sh sets it, with the folder's place moved"""
        trap = shell_function("on_exit")
        self.assertIn("/run/frostline-install.*", trap)
        return (
            trap.replace("/run/frostline-install.*", f"{d}/work.*")
            + f'first_setup_again() {{ echo again >> "{d}/again"; }}\n'
            + f'KIT_COPY_DIR="{d}/kit"; mkdir "$KIT_COPY_DIR"; WORK=$(mktemp -d "{d}/work.XXXXXX")\ntrap on_exit EXIT\n'
        )

    def test_an_instant_step_leaves_the_installers_folder_alone(self) -> None:
        # bash runs the parent's EXIT trap in a child that TERM ends right after the fork: a step of a few milliseconds ended
        # its redraw that soon, and the redraw deleted the folder the installer still worked in (3 of 3 fresh VMs, 12-22)
        with tempfile.TemporaryDirectory() as d:
            said, _ = self.run_on_a_terminal(
                self.installer_folder(d)
                + "for i in {1..60}; do doit Instant true; done\n"
                + f'[ -d "$WORK" ] && [ -d "$KIT_COPY_DIR" ] && [ ! -e "{d}/again" ] && echo ALL KEPT\n'
            )
            self.assertIn("ALL KEPT", said)
            self.assertNotRegex(said, r"line \d+:|Killed|No record of process")
            self.assertEqual(
                sorted(os.listdir(d)), ["again"]
            )  # the installer's own exit still clears both

    def test_the_exit_trap_does_nothing_in_a_child(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            said, _ = self.run_on_a_terminal(
                self.installer_folder(d)
                + "( on_exit ); on_exit & wait $!\n"
                + f'[ -d "$WORK" ] && [ -d "$KIT_COPY_DIR" ] && [ ! -e "{d}/again" ] && echo ALL KEPT\n'
            )
        self.assertIn("ALL KEPT", said)


if __name__ == "__main__":
    unittest.main()
