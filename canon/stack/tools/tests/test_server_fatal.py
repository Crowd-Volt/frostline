"""D367 (#3039): when darlingserver dies by a signal, the runner copies the server's own fatal-signal line out of server.log at
the death (run.py server_fatal_text) onto its own stderr as one frostline-server-fatal line, which the Go autopsy reads
(canon/go/adapters/autopsy, the controller-server-fatal-* cases). A recovery relaunch deletes the dead generation's folder,
server.log with it. SEC-3056: the line is read through the runner's own server.log file (the guest can rename or replace the
name), only for a signal the handler takes, and only a line naming that signal.
Run: python3 -m unittest canon/stack/tools/tests/test_server_fatal.py"""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import BinaryIO

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_spec = importlib.util.spec_from_file_location(
    "frostline_provider_runner", REPO / "runtime/demoapp-launch/run.py"
)
assert _spec is not None and _spec.loader is not None
RUN = importlib.util.module_from_spec(_spec)
sys.modules["frostline_provider_runner"] = RUN
_spec.loader.exec_module(RUN)

WORKER = "darlingserver: d187-fatal-signal sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker"
OLD = "darlingserver: d187-fatal-signal sig=11 code=1 addr=0x838 sender_pid=93"  # a server before D367: no thread
NONE = "frostline-server-fatal pid=7 line=none\n"


class RunnerCopy(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "server.log"

    def tearDown(self) -> None:
        self.dir.cleanup()

    def log(self, *lines: str) -> BinaryIO:
        """the runner's own server.log file, as run.py holds it: opened for append, with LINES written"""
        f = open(self.path, "ab")
        self.addCleanup(f.close)
        f.write("".join(x + "\n" for x in lines).encode())
        f.flush()
        return f

    def text(self, sig: int, *lines: str) -> str:
        return RUN.server_fatal_text(7, sig, self.log(*lines))

    def test_the_line_of_this_death(self) -> None:
        self.assertEqual(
            self.text(11, "darlingserver: started", WORKER),
            "frostline-server-fatal pid=7 sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker\n",
        )
        self.path = self.path.with_name("server-old.log")
        self.assertEqual(
            self.text(11, OLD + "\r"),
            "frostline-server-fatal pid=7 sig=11 code=1 addr=0x838 sender_pid=93 tid=0 thread=unknown\n",
        )

    def test_the_last_line_naming_the_signal_it_died_of(self) -> None:
        sent = "darlingserver: d187-fatal-signal sig=11 code=-6 addr=0x3e9 sender_pid=4242 tid=9 thread=main"
        abrt = "darlingserver: d187-fatal-signal sig=6 code=-6 addr=0x3e9 sender_pid=1 tid=9 thread=main"
        # F6: an earlier line for this death's signal counts over a later one for another signal
        self.assertEqual(
            self.text(11, WORKER, sent, abrt),
            "frostline-server-fatal pid=7 sig=11 code=-6 addr=0x3e9 sender_pid=4242 tid=9 thread=main\n",
        )

    def test_a_line_for_another_signal_or_garbage_is_none(self) -> None:
        self.assertEqual(
            self.text(6, WORKER), NONE
        )  # it died of SIGABRT: that line is not this death's
        for i, lines in enumerate(
            (
                [],
                ["darlingserver: d187-call-threw tid=3 call=x"],
                [" " + WORKER],
                [WORKER + " extra"],
                [WORKER.replace("thread=worker", "thread=x")],
            )
        ):
            self.path = Path(self.dir.name) / (f"server-{i}.log")
            self.assertEqual(self.text(11, *lines), NONE, lines)
        self.assertEqual(
            RUN.server_fatal_text(7, 11, None), NONE
        )  # no log file: nothing read

    def test_a_signal_the_handler_does_not_take_gets_no_line(self) -> None:
        """SEC-3056 F1: darlingserver cannot write a line for SIGKILL (or SIGTERM, a normal stop: F5), so one there is planted"""
        for sig in (9, 15):
            planted = WORKER.replace("sig=11", f"sig={sig}")
            self.assertEqual(self.text(sig, planted), "", sig)

    def test_the_runners_own_file_not_the_name(self) -> None:
        """SEC-3056 F1: the guest renames server.log aside and leaves its own file at the name; the server's file is read"""
        f = self.log("darlingserver: started", WORKER)
        aside = self.path.with_name("server.log.aside")
        os.rename(self.path, aside)
        self.path.write_text(
            WORKER.replace("tid=812", "tid=1").replace("0x838", "0x41414141") + "\n"
        )
        self.assertEqual(
            RUN.server_fatal_text(7, 11, f),
            "frostline-server-fatal pid=7 sig=11 code=1 addr=0x838 sender_pid=0 tid=812 thread=worker\n",
        )

    def test_go_autopsy_reads_what_the_runner_writes(self) -> None:
        rx = (REPO / "canon/go/domain/autopsy/rx.go").read_text()
        self.assertIn("frostline-server-fatal pid=", rx)
        for i, lines in enumerate(([WORKER], [OLD], [])):
            self.path = Path(self.dir.name) / (f"go-{i}.log")
            line = self.text(11, *lines).rstrip("\n")
            self.assertRegex(
                line,
                r"^frostline-server-fatal pid=\d+ (?:sig=\d+ code=-?\d+ addr=0x[0-9a-f]+ sender_pid=\d+ "
                r"tid=\d+ thread=(?:main|worker|unknown)|line=none)$",
            )


if __name__ == "__main__":
    unittest.main()
