"""a test whose device the box refuses for want of room leaves no copy of its products"""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from frostline_commands import lifecycle


class Fail(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class RefusedStart(unittest.TestCase):
    def left(self, kind: str, keep: bool = False) -> bool:
        host: Any = types.SimpleNamespace(Fail=Fail)
        with tempfile.TemporaryDirectory() as tmp:
            products = Path(tmp) / "xct-App-1"
            (products / "expanded").mkdir(parents=True)
            with (
                self.assertRaises(Fail),
                lifecycle._refused_leaves_nothing(host, None if keep else products),
            ):
                raise Fail(kind)
            return products.exists()

    def test_the_copy_goes_when_nothing_started(self) -> None:
        self.assertFalse(self.left("full"))
        self.assertFalse(self.left("busy"))

    def test_it_stays_to_be_looked_at_or_when_asked_for(self) -> None:
        self.assertTrue(self.left("launch-failed"))
        self.assertTrue(self.left("full", keep=True))


if __name__ == "__main__":
    unittest.main()
