"""A launch step that the core starts before it has the request (frostline_guard.stand_ahead; canon/go/adapters/pyruntime/ahead.go): it
loads and waits, and knows nothing of the box, the device or the call before its request is there.
Run: cd canon/stack/tools && python3 -m unittest tests.test_step_ahead"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
CANON = TOOLS.parents[1]
REQUEST = json.dumps({"v": 1, "method": "boot.none", "spec": {"words": ["settings"]}})
# what the process opens, lists or starts until it reads its standard input, one line each on stderr
WATCHED = """
import sys
lines, waiting = [], False
def hook(event, args):
    global waiting
    if waiting or event not in ("open", "os.listdir", "os.scandir", "subprocess.Popen", "socket.connect", "os.posix_spawn", "os.exec", "sqlite3.connect"):
        return
    lines.append(f"{event} {args[0] if args else None}")
class Stdin:
    def __getattr__(self, name):
        return getattr(real, name)
    def read(self, *a):
        global waiting
        if not waiting:
            waiting = True
            print("\\n".join(lines), file=sys.stderr, flush=True)
        return real.read(*a)
real, sys.stdin = sys.stdin, Stdin()
sys.addaudithook(hook)
"""
START = """
import sys
sys.path.insert(0, {tools!r})
sys.argv = ["frostline.py", "--device", "d1", "_runtime", "up"]
import frostline
frostline.main()
"""


class StepAhead(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def start(self, *before: str, **env: str) -> subprocess.Popen[str]:
        step = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.state),
            "FROSTLINE_HOME": str(TOOLS.parent),
            "FROSTLINE_STATE": str(self.state / "state"),
            "FROSTLINE_OUTPUT": "json",
            "FROSTLINE_CORE_NONDUMPABLE": "1",
            "FROSTLINE_CORE_STEP": "1",
            "FROSTLINE_STEP_AHEAD": "1",
        } | env
        code = "".join(before) + START.format(tools=str(TOOLS))
        p = subprocess.Popen(
            [sys.executable, "-B", "-P", "-c", code],
            env={k: v for k, v in step.items() if v},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        return p

    def test_it_reads_the_kit_alone_before_its_request(self) -> None:
        p = self.start(WATCHED)
        assert p.stderr is not None
        out, err = p.communicate(REQUEST, timeout=60)
        seen = [line.split(" ", 1) for line in err.splitlines() if line]
        self.assertGreater(len(seen), 40, "the hook saw nothing")
        kit = (str(CANON), sys.prefix, sys.base_prefix, "/usr/lib/python3")
        own_files = [
            ["open", "/proc/self/fd"],
            ["os.listdir", "3"],
        ]  # which it was started with
        self.assertEqual(
            [
                x
                for x in seen
                if x not in own_files
                and not (
                    x[0] in ("open", "os.listdir", "os.scandir")
                    and x[1].startswith(kit)
                )
            ],
            [],
            "a step that waits may have waited for half an hour: what it read of the box may be another by then",
        )
        self.assertIn('"error":"usage"', out)

    def test_it_answers_as_a_step_of_its_own_and_counts_from_the_request(self) -> None:
        own = self.start(FROSTLINE_STEP_AHEAD="")
        want = json.loads(own.communicate(REQUEST, timeout=60)[0])
        ahead = self.start()
        time.sleep(1.5)
        self.assertIsNone(ahead.poll(), "it waits")
        got = json.loads(ahead.communicate(REQUEST, timeout=60)[0])
        self.assertEqual(ahead.returncode, own.returncode)
        self.assertLess(got.pop("ms"), 1000, "the wait is no part of its time")
        want.pop("ms")
        self.assertEqual(got, want)

    def test_it_leaves_when_nobody_asks(self) -> None:
        p = self.start()
        self.assertEqual(p.communicate("", timeout=60), ("", ""))
        self.assertEqual(p.returncode, 0)

    def test_only_a_step_of_the_core_stands_ahead(self) -> None:
        p = self.start(FROSTLINE_CORE_NONDUMPABLE="", FROSTLINE_CORE_STEP="")
        out, _ = p.communicate("", timeout=60)
        self.assertIn("unknown command", out)


class Leave(unittest.TestCase):
    """a step ends as any Python does, only sooner"""

    def run_it(
        self, body: str, stdout: int = subprocess.PIPE
    ) -> subprocess.CompletedProcess[str]:
        code = f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import frostline_guard as G\n{body}"
        return subprocess.run(
            [sys.executable, "-B", "-c", code],
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )

    def test_threads_handlers_and_output_come_first(self) -> None:
        p = self.run_it(
            "import atexit, threading, time\n"
            "atexit.register(lambda: print('handler', flush=False))\n"
            "threading.Thread(target=lambda: (time.sleep(0.3), print('thread'))).start()\n"
            "threading.Thread(target=lambda: time.sleep(600), daemon=True).start()\n"
            "print('answer'); G.leave(4)"
        )
        self.assertEqual(
            (p.stdout, p.stderr, p.returncode), ("answer\nthread\nhandler\n", "", 4)
        )

    def test_an_output_that_nobody_reads_is_told(self) -> None:
        for code, want in ((0, 120), (3, 3)):
            r, w = os.pipe()
            os.close(r)
            try:
                p = self.run_it(f"print('answer'); G.leave({code})", stdout=w)
            finally:
                os.close(w)
            self.assertEqual(p.returncode, want)


if __name__ == "__main__":
    unittest.main()
