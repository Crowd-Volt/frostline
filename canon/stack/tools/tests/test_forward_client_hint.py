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

INSTALL = "frostline login INVITE"


class ForwardClientHint(unittest.TestCase):
    def test_agent_without_the_supervisor_names_the_client(self) -> None:
        with self.assertRaises(frostline.Fail) as caught:
            frostline.cmd_forward_agent(SimpleNamespace(port=1, id="x", name=None))
        self.assertIn(INSTALL, caught.exception.extra["next"])

    def test_the_supervisors_steps_are_never_a_restricted_origins(self) -> None:
        """the front, the kit client and the member tables all name the two steps the supervisor starts"""
        import frostline_client_main as client
        import frostline_users as users

        lease = (HERE / "frostline_forward_lease.py").read_text()
        steps = {
            step
            for step in ("_forward-agent", "_forward-ended")
            if f"'{step}'" in lease
        }
        self.assertEqual(steps, {"_forward-agent", "_forward-ended"})
        self.assertEqual(client.RESTRICTED_FORWARD_STEPS, steps)
        self.assertLessEqual(
            steps, users.MEMBER_HIDDEN
        )  # the member's child may run them: the owner gates still apply
        routes = (HERE.parents[1] / "go/cmd/frostline/routes.go").read_text()
        self.assertIn('strings.HasPrefix(argv[0], "_forward-")', routes)

    def test_react_native_guide_says_any_machine(self) -> None:
        text = (HERE.parents[1] / "extensions/rn/README.md").read_text()
        self.assertIn("the Mac or Linux machine that runs Metro", text)
        self.assertIn(INSTALL, text)


if __name__ == "__main__":
    unittest.main()
