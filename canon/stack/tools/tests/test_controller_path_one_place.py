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
    "tools/frostline_nsd.py",  # refuses a tree grant of the whole folder (UNGRANTED_STATE); derives no controller
    "tools/frostline_unit.py",  # cleanup_ended sweeps ended launches under the installed state root; derives no reader path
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


# The shell and Go copies. They serve the installed route only: none takes the lab route's controllers, which
# sit under launch/.local (frostline_launch.LAB_CONTROLLERS), so each finds nothing there and stays quiet. A new
# copy must be added here with the route it serves, or derive the path from launch.stdout's controller line instead.
CANON = STACK.parent
ALLOWED_SH_GO = {
    "stack/runner/run.sh",  # control_dir: the installed route's own controller, from FROSTLINE_LAUNCH_UNIT
    "stack/tools/resident-worker/supervise.go",  # controllerFolder: the OOM stop's record, opened fd by fd (SEC-2703 L-1)
    "go/adapters/hostfacts/cpu_burst_linux.go",  # the launch's controller under the installed state root
    "go/adapters/autopsy/engine_linux.go",  # Source.ControllerParent for the installed state root
    "stack/kit/install.sh",  # installed-route update step: skips cleanup_ended when no controller-runs folder exists
}


def code_lines(text: str, comment: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(comment)
    )


class ControllerPathShellAndGo(unittest.TestCase):
    def test_only_the_allowed_shell_and_go_files_name_the_controller_folder(
        self,
    ) -> None:
        if not (CANON / "go").is_dir():
            self.skipTest("canon/go is not in this copy of the tree")
        found = set()
        for top in ("stack", "go"):
            for p in (CANON / top).rglob("*"):
                if p.suffix not in (".sh", ".go") or not p.is_file():
                    continue
                rel = p.relative_to(CANON).as_posix()
                if (
                    p.name.endswith("_test.go")
                    or "/tests/" in rel
                    or "/testdata/" in rel
                ):
                    continue
                comment = "#" if p.suffix == ".sh" else "//"
                if "controller-runs" in code_lines(
                    p.read_text(errors="replace"), comment
                ):
                    found.add(rel)
        self.assertEqual(
            found - ALLOWED_SH_GO,
            set(),
            "a new shell or Go copy of the controller path: add it to ALLOWED_SH_GO with the route it serves",
        )
        self.assertEqual(
            ALLOWED_SH_GO - found,
            set(),
            "an allowed copy is gone: drop it from ALLOWED_SH_GO",
        )


if __name__ == "__main__":
    unittest.main()
