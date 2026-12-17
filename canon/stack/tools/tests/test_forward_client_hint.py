"""dj-field B1: the box's own `frostline forward` points at the client on any machine that holds the target.

DJ (2026-11-23) read "forward only works from a laptop client" and built ssh -R plus a relay by hand. The laptop front
runs on Linux as well as a Mac; the box's answers say where to run it and how to log in there.
"""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-fwdhint-"))
sys.argv = ["frostline"]
import frostline_core as frostline  # noqa: E402

INSTALL = "or the install line your admin gave you (a team box)"
CONNECT = "frostline connect you@BOX | sh"


class ForwardClientHint(unittest.TestCase):
    def test_a_malformed_forward_is_refused_before_the_agent_starts(self) -> None:
        with self.assertRaises(frostline.Fail) as caught:
            frostline.cmd_forward_agent(SimpleNamespace(port=0, id="x", name=None))
        self.assertIn("port", str(caught.exception))

    def test_the_agents_steps_are_never_a_restricted_origins(self) -> None:
        """the front and the kit client name the two steps the forward broker starts"""
        import frostline_client_main as client

        self.assertEqual(
            client.RESTRICTED_FORWARD_STEPS, {"_forward-agent", "_forward-ended"}
        )
        routes = (HERE.parents[1] / "go/cmd/frostline/routes.go").read_text()
        self.assertIn('strings.HasPrefix(argv[0], "_forward-")', routes)

    def test_react_native_guide_says_any_machine(self) -> None:
        text = (HERE.parents[2] / "docs/react-native.md").read_text()
        self.assertIn("the Mac or Linux machine that runs Metro", text)
        self.assertIn(CONNECT, text)
        self.assertIn(INSTALL, text)


if __name__ == "__main__":
    unittest.main()
