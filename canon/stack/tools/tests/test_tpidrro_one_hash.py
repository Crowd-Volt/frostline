"""A process start reads and hashes a pinned file once, however many runtime builds the TPIDRRO table holds.

mldr (D390) refuses a row by the UUID in the file's own header before it reads the file whole. That makes one hash of it only
while no two builds pin the same path with the same UUID; canon/darling/tests/run_tpidrro_file_uuid_test.sh tests mldr itself
when a core is built."""

import json
import unittest
from collections import Counter
from pathlib import Path

PINS = Path(__file__).resolve().parents[3] / "darling/tpidrro-pins"


class OneHash(unittest.TestCase):
    def test_no_two_builds_pin_one_path_with_one_uuid(self) -> None:
        if not PINS.is_dir():
            self.skipTest("canon/darling is not in this copy of the tree")
        images = [
            i
            for p in sorted(PINS.glob("*.json"))
            for i in json.loads(p.read_text())["images"]
        ]
        self.assertGreater(len(images), 2)
        seen = Counter((i["root_path"], i["uuid"].upper()) for i in images)
        self.assertEqual([k for k, n in seen.items() if n > 1], [])


if __name__ == "__main__":
    unittest.main()
