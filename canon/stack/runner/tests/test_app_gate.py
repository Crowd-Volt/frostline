"""An app that is registered for the first time starts beside its registration and runs nothing of its own before that has ended.

The launcher (runtime/arm-display/launcher.c) starts the app's process at once and opens a gate when the registration ended or was given up; the
observer (runtime/linux-ui-observer/app_gate.h), the first library in the app, stands at that gate in its first constructor. Both parts are
compiled as they are and run here with short waits; the last test reads where they are called."""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
LAUNCHER = (RUNTIME / "arm-display/launcher.c").read_text()
OBSERVER = (RUNTIME / "app-runner/ui_observer.m").read_text()
CC = shutil.which("cc")
FLAGS = [
    "-O1",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wno-format-truncation",
    "-fsanitize=address,undefined",
]

WAITS = r"""
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>
#define DAEMON_DEMAND_PLACEHOLDER 1000000000L
static int daemon_count; static long daemon_pids[1]; static struct { const char *tag; } daemon_specs[1];
static long daemon_spawn(int i) { return i; }
%s
int main(int argc, char **argv) {
 setvbuf(stderr, 0, _IONBF, 0); app_registered(argv[1]);
 const char *gate = getenv("LINUX_UI_OBSERVER_GATE");
 printf("starts %%s\n", gate ? gate : "registered"); fflush(stdout);
 if (argc > 2) {  /* stays until the gate is open, at most argv[2] ms, and a second for what is said about it */
  char path[1024]; snprintf(path, sizeof path, "%%s", gate); *strrchr(path, ':') = 0;
  for (int left = atoi(argv[2]) / 10; left && access(path, F_OK); left--) usleep(10000);
  sleep(1);
 }
 return 0;
}
"""
APP = r"""
#include "app_gate.h"
int main(void) { fl_app_gate(); printf("runs %s\n", getenv("LINUX_UI_OBSERVER_GATE") ? "with the gate" : "without"); return 0; }
"""


@unittest.skipUnless(CC, "needs a C compiler")
class Gate(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        start = LAUNCHER.index("static void wait_ready(const char *w)")
        parts = LAUNCHER[
            start : LAUNCHER.index("static int app_child_environment(void)")
        ].replace('"/frames/', f'"{self.top}/')
        (self.top / "waits.c").write_text(WAITS % parts)
        (self.top / "app.c").write_text(APP)
        shutil.copy(RUNTIME / "linux-ui-observer/app_gate.h", self.top)
        for name in ("waits", "app"):
            subprocess.run(
                [
                    str(CC),
                    *FLAGS,
                    "-I",
                    folder.name,
                    "-o",
                    str(self.top / name),
                    str(self.top / f"{name}.c"),
                    "-lpthread",
                ],
                check=True,
            )
        self.ready, self.gate = (
            self.top / "lsregister.ready",
            self.top / "frostline-app-gate",
        )

    def run_part(self, name: str, *words: str, **env: str) -> tuple[str, str, float]:
        began = time.monotonic()
        done = subprocess.run(
            [str(self.top / name), *words],
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return done.stdout.strip(), done.stderr, time.monotonic() - began

    def later(self, file: Path, seconds: float) -> None:
        timer = threading.Timer(seconds, file.touch)
        timer.start()
        self.addCleanup(timer.join)

    def test_the_process_starts_at_once_and_the_gate_opens_with_the_registration(
        self,
    ) -> None:
        with subprocess.Popen(
            [str(self.top / "waits"), f"{self.ready}:9", "20000"],
            env={**os.environ, "LINUX_DISPLAY_APP_GATE": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as phone:
            assert phone.stdout
            self.assertEqual(phone.stdout.readline(), f"starts {self.gate}:28\n")
            self.assertFalse(
                self.gate.exists()
            )  # started, and the registration has not ended
            self.ready.touch()
            said = phone.communicate(timeout=20)[1]
        self.assertTrue(self.gate.exists())
        self.assertRegex(
            said,
            r"wait-ready path=\S+ ready=1 waited_ms=\d+\nlinux-display app-gate opened=1\n",
        )

    def test_a_registration_that_never_ends_opens_it_all_the_same(self) -> None:
        said = self.run_part(
            "waits", f"{self.ready}:1", "20000", LINUX_DISPLAY_APP_GATE="1"
        )[1]
        self.assertRegex(
            said, r"ready=0 waited_ms=1000\nlinux-display app-gate opened=1\n"
        )

    def test_an_app_without_the_observer_starts_after_its_registration(self) -> None:
        self.later(self.ready, 0.6)
        said, _, took = self.run_part("waits", f"{self.ready}:9")
        self.assertEqual(said, "starts registered")
        self.assertGreater(took, 0.5)

    def test_the_app_stands_at_the_gate(self) -> None:
        self.later(self.gate, 0.6)
        said, told, took = self.run_part("app", LINUX_UI_OBSERVER_GATE=f"{self.gate}:9")
        self.assertEqual(said, "runs without")  # and what it starts itself has no gate
        self.assertGreater(took, 0.5)
        self.assertRegex(told, r"app-gate open=1 waited_ms=\d+\n")

    def test_it_does_not_stand_there_for_ever(self) -> None:
        said, told, took = self.run_part("app", LINUX_UI_OBSERVER_GATE=f"{self.gate}:1")
        self.assertEqual(
            (said, told),
            ("runs without", "linux-ui-observer app-gate open=0 waited_ms=1000\n"),
        )
        self.assertGreater(took, 0.9)
        self.assertLess(self.run_part("app")[2], 0.9)  # no gate, no wait

    def test_the_first_constructor_of_the_first_object(self) -> None:
        self.assertEqual(OBSERVER.count("fl_app_gate();"), 1)
        first = OBSERVER[OBSERVER.index("__attribute__((constructor))") :]
        self.assertRegex(
            first,
            r"\A__attribute__\(\(constructor\)\) static void install_observer\(void\) \{\n\s*fl_app_gate\(\);",
        )
        run = (RUNTIME / "app-runner/run.py").read_text()
        self.assertIn("'/bin/LinuxUIObserver.dylib', obj, *observer_objects,", run)
        self.assertTrue(
            re.search(
                r"if observer_overlay is None and not getattr\(args, 'xct', None\):\n\s*env\['LINUX_DISPLAY_APP_GATE'\] = '1'",
                run,
            )
        )
        self.assertIn(
            'app_registered(w); unsetenv("LINUX_DISPLAY_WAIT_READY")', LAUNCHER
        )


if __name__ == "__main__":
    unittest.main()
