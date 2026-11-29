"""The ssh client that came before the Go laptop front (a Python file on laptops, no longer in the repo) calls the box with fixed
shapes. This pins which of them the box's own parser still takes: every verb it sends except `look PATH` parses, and `look PATH`
is answered by the Go front's `refusal.OlderClient` (cli/refusal, tested there) before it gets here.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_older_client_calls"""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS)]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as C  # noqa: E402

# the argv after `frostline [--device D]`, without --json (the front takes it off before the verb's parser sees it)
OLDER_CLIENT_CALLS = (
    [
        "add",
        "/home/u/.frostline-remote/up/0123456789abcdef/App.tar.gz",
        "--name",
        "App",
        "--no-warm",
    ],
    ["up", "App", "--no-warm"],
    ["up", "App", "--dev", "--minutes", "60"],
    ["screenshot", "-", "--native"],
    ["relaunch", "--app", "/home/u/.frostline-remote/out/b"],
    ["status"],
    ["down"],
    ["down", "--all"],
    ["forward", "ls"],
    ["forward", "address"],
    ["forward", "agent", "--id", "1", "--port", "2"],
    ["artifacts", "list"],
    ["artifacts", "read", "ID"],
    ["run", "-", "--timeout", "30"],
    ["record", "/home/u/.frostline-remote/out/t", "--seconds", "2"],
    ["flow", "f.yaml", "--env-file", "/home/u/.frostline-remote/sec/s.x/e.env"],
    ["motion", "stop", "/home/u/.frostline-remote/out/m"],
)


class OlderClientCalls(unittest.TestCase):
    def test_every_call_but_look_path_parses(self) -> None:
        parser = C.parser()
        for argv in OLDER_CLIENT_CALLS:
            with (
                self.subTest(argv=argv),
                contextlib.redirect_stdout(io.StringIO()) as out,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                try:
                    parser.parse_args(argv)
                except SystemExit as stop:
                    self.fail(f"exit {stop.code}: {out.getvalue()[:200]}")

    def test_look_path_is_not_a_look(self) -> None:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit):
                C.parser().parse_args(["look", "/tmp/frostline-look.AbC123/screen.png"])


if __name__ == "__main__":
    unittest.main()
