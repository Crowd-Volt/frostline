"""dj-field B1: the box's own `frostline forward` points at the client on any machine that holds the target.

DJ (2026-11-23) read "forward only works from a laptop client" and built ssh -R plus a relay by hand. The kit already ships the
client (stack/remote/frostline, `frostline client --script`), which runs on Linux as well as a Mac; the box's answers now say
where to run it and how to install it there.
"""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-fwdhint-"))
sys.argv = ["frostline"]
import frostline_core as frostline  # noqa: E402
import frostline_forward as FWD  # noqa: E402
import frostline_laptop  # noqa: E402

INSTALL = "ssh YOU@BOX frostline client --script | sh -s ssh://YOU@BOX"


class ForwardClientHint(unittest.TestCase):
    def test_installer_is_the_one_the_client_verb_documents(self) -> None:
        self.assertEqual(FWD.CLIENT_INSTALL, INSTALL)
        self.assertIn(
            "frostline client --script | sh -s ssh://YOU@BOX",
            frostline_laptop.__doc__ or "",
        )

    def test_forward_ls_names_the_client_and_the_device(self) -> None:
        with (
            mock.patch.object(FWD, "listing", return_value=[]),
            mock.patch.object(frostline, "_forward_dir", return_value=None),
            mock.patch.object(frostline, "DEVICE", "rowan-2"),
        ):
            out = frostline.cmd_forward(SimpleNamespace(action="ls"))
        self.assertIn(INSTALL, out["next"])
        self.assertIn("--device rowan-2 forward 8081", out["next"])
        self.assertIn("Linux", out["next"])

    def test_agent_usage_names_the_client(self) -> None:
        with self.assertRaises(frostline.Fail) as caught:
            frostline.cmd_forward(SimpleNamespace(action="agent", port=None, id=None))
        self.assertIn(INSTALL, caught.exception.extra["next"])

    def test_react_native_guide_says_any_machine(self) -> None:
        text = (HERE.parents[1] / "extensions/rn/README.md").read_text()
        self.assertIn("the Mac or Linux machine that runs Metro", text)
        self.assertIn(INSTALL, text)


if __name__ == "__main__":
    unittest.main()
