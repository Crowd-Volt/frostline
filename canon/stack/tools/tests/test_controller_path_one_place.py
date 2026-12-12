"""A launch's controller path is derived in one place (frostline_launch: launch_controller and the readers beneath it).

#2703 moved every reader onto one state root and the lab route's first UI never came: its controllers are not under that root
(canary 12-12). A second copy of the rule would drift the same way, so Python under canon/stack/tools and canon/stack/runner
names the controller folder only in the module that derives it, the one that makes it and the overlay's check of a path it
was given."""

import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]
ALLOWED = {
    "tools/frostline_launch.py",  # derives it for every reader (launch_controller, _controller_fd)
    "runner/launch.py",  # makes the installed route's folder
    "tools/frostline_overlay.py",  # checks a snapshot path it was handed against it
}


class ControllerPathOnePlace(unittest.TestCase):
    def test_only_the_allowed_modules_name_the_controller_folder(self) -> None:
        found = set()
        for top in ("tools", "runner"):
            for p in (STACK / top).rglob("*.py"):
                rel = p.relative_to(STACK).as_posix()
                if "/tests/" in "/" + rel or rel.startswith("tools/tests/"):
                    continue
                if "controller-runs" in p.read_text(errors="replace"):
                    found.add(rel)
        self.assertEqual(
            found - ALLOWED,
            set(),
            "derive a launch's controller with frostline_launch.launch_controller / read_controller",
        )
        self.assertLessEqual(found, ALLOWED)
        self.assertIn("tools/frostline_launch.py", found)


if __name__ == "__main__":
    unittest.main()
