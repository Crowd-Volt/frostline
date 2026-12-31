"""The command that sets another iOS up, as a refused launch names it: root's installer on a machine where root keeps the iOS
files, `frostline setup` where the account has files of its own. Typed as it stands, it has to be the one that works there."""

import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(STACK / "tools"), str(STACK / "runner")]
import frostline_setup as S  # noqa: E402

launch = importlib.import_module("launch")  # the runner's, no package of its own

OTHERS = [key for key in S.BUILDS if key != S.DEFAULT_KEY]


class RightCommand(unittest.TestCase):
    def refusal(self, key: str, home: str, state: str) -> str:
        with (
            mock.patch.dict("os.environ", FROSTLINE_HOME=home, FROSTLINE_STATE=state),
            self.assertRaises(SystemExit) as said,
        ):
            launch.runtime_bound({}, {"runtimes": {}}, key)
        return str(said.exception)

    def test_a_refused_launch_names_the_command_that_works_here(self) -> None:
        self.assertTrue(OTHERS)
        shared, own = "/var/lib/frostline", "/home/a/.local/state/frostline"
        kit = "/opt/frostline-kits/4.40.1-0123456789ab"
        for key in OTHERS:
            name = S.called(S.BUILDS[key])
            root = f"sudo bash /opt/frostline/install/install.sh --runtime {name}"
            with self.subTest(key):
                self.assertIn(f"run `{root}`.", self.refusal(key, kit, shared))
                want = f"run `frostline setup --runtime {name}`."
                self.assertIn(want, self.refusal(key, kit, own))


if __name__ == "__main__":
    unittest.main()
