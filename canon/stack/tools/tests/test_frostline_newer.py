"""The daily look for a newer release (frostline_newer.py): what it writes, and that it changes nothing else."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_newer as N  # noqa: E402

GET = """#!/bin/bash
[ "$1" = --look ] || exit 9
touch "$FROSTLINE_DIR/SHA256SUMS"
%s
"""


class Look(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kit, self.state = root / "kit", root / "state"
        (self.kit / "stack").mkdir(parents=True)
        (self.kit / "install").mkdir()
        self.state.mkdir()
        self.enterContext(mock.patch.object(N, "OFF", root / "update-look"))
        self.release("canon4.41.0")

    def release(self, name: str) -> None:
        (self.kit / "stack/KIT-FILES.json").write_text(json.dumps({"release": name}))

    def answers(self, line: str) -> None:
        (self.kit / "install/get.sh").write_text(GET % line)

    def look(self) -> dict[str, str] | None:
        """one daily run; what STATE says afterwards"""
        self.assertEqual(N.main([str(self.kit), str(self.state)]), 0)
        names = [p.name for p in self.state.iterdir()]
        self.assertLessEqual(set(names), {N.NEWER})
        return json.loads((self.state / N.NEWER).read_text()) if names else None

    def test_a_newer_release_is_written_down_and_goes_after_the_update(self) -> None:
        self.answers("echo release 4.42.0 v0.6.1 250000000")
        self.assertEqual(
            self.look(), {"have": "4.41.0", "kit": "4.42.0", "tag": "v0.6.1"}
        )
        self.release("canon4.42.0")
        self.assertIsNone(self.look())

    def test_an_older_release_is_none(self) -> None:
        self.answers("echo release 4.9.0 v0.1.0 0")
        self.assertIsNone(self.look())

    def test_without_a_network_the_last_answer_stays(self) -> None:
        self.answers("echo release 4.42.0 v0.6.1 0")
        before = self.look()
        self.answers("echo 'no could not find a release'; exit 1")
        self.assertEqual(self.look(), before)

    def test_a_kit_that_is_no_release_and_a_machine_that_turned_it_off_ask_nobody(
        self,
    ) -> None:
        self.answers(f"touch '{self.state}/asked'; echo release 4.42.0 v0.6.1 0")
        self.release("mine")
        self.assertIsNone(self.look())
        self.release("canon4.41.0")
        N.OFF.write_text("off\n")
        self.assertIsNone(self.look())

    def test_it_starts_as_the_daily_unit_starts_it(self) -> None:
        self.answers("echo release 4.42.0 v0.6.1 0")
        out = subprocess.run(
            [
                "/usr/bin/python3",
                "-IB",
                str(TOOLS / "frostline_newer.py"),
                str(self.kit),
                str(self.state),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertTrue((self.state / N.NEWER).is_file())

    def test_an_account_without_state_is_left_alone(self) -> None:
        self.assertEqual(N.main([str(self.kit), str(self.state / "none")]), 0)


if __name__ == "__main__":
    unittest.main()
