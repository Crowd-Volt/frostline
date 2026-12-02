"""Whether a box is a team box, as the runtime inside an account's namespace sees it (the namespace hides /etc/frostline/team.json):
frostline_config.team_box reads the record the namespace service wrote, and a record it cannot read means "team" (fail closed)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
import frostline_config as FC  # noqa: E402


class TeamBox(unittest.TestCase):
    def check(self, record: str | None, registry: bool = False) -> bool:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            if record is not None:
                (root / "userns.json").write_text(record)
            if registry:
                (root / "team.json").write_text("{}")
            real = Path

            def path(p: str) -> Path:
                return (
                    real(root / real(p).name)
                    if str(p).startswith("/etc/frostline/")
                    else real(p)
                )

            with mock.patch.object(FC, "Path", side_effect=path):
                return FC.team_box()

    def test_the_record_inside_a_namespace_decides(self) -> None:
        self.assertTrue(self.check(json.dumps({"team": True})))
        self.assertFalse(self.check(json.dumps({"team": False})))
        self.assertFalse(
            self.check(json.dumps({"net": 0}))
        )  # a record from before the key: a personal box

    def test_without_a_record_the_registry_decides(self) -> None:
        self.assertTrue(self.check(None, registry=True))
        self.assertFalse(self.check(None, registry=False))

    def test_a_record_that_cannot_be_read_says_team(self) -> None:
        self.assertTrue(self.check("not json"))


if __name__ == "__main__":
    unittest.main()
