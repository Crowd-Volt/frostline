"""Every canon tool the installer's own scripts run is in the kit. 4.38.9-4.38.12 left out frostline_migrate_team.py, which only
install.sh runs, so those kits refused every upgrade of a 4.38 team box.
Run: python3 -m unittest canon/stack/tools/tests/test_kit_installer_tools.py"""

import ast
import re
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]


def shipped() -> set[str]:
    tree = ast.parse((STACK / "kit/make_kit412.py").read_text())
    names: set[str] = {
        "kit_verify.py",
        "frostline_derive.py",
    }  # put beside TOOLS by their own loop
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in (
            "TOOLS",
            "COMMAND_TOOLS",
        ):
            names.update(ast.literal_eval(node.value))
    return names


class InstallerTools(unittest.TestCase):
    def test_the_kit_carries_what_its_installer_runs(self) -> None:
        in_kit = shipped()
        for script in ("kit/install.sh", "kit/userns-setup.sh"):
            for name in re.findall(
                r"tools/([\w.-]+\.py)", (STACK / script).read_text()
            ):
                if (STACK / "tools" / name).is_file():
                    self.assertIn(
                        name,
                        in_kit,
                        f"{script} runs {name}, which the kit does not carry",
                    )

    def test_the_kit_builder_checks_the_installer_scripts_itself(self) -> None:
        builder = (STACK / "kit/make_kit412.py").read_text()
        self.assertIn("S / 'kit/install.sh', S / 'kit/userns-setup.sh'", builder)


if __name__ == "__main__":
    unittest.main()
