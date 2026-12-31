"""A process start reads and hashes a pinned file once for each build that could have it, however many the TPIDRRO table holds.

mldr (D391) refuses a row by the UUID in the file's own header before it reads the file whole, and (D439) refuses the next
row of the same file by the digest it knows by then: two builds of one iOS version can have dyld_sim files with one UUID and other bytes.
canon/darling/tests/run_tpidrro_file_uuid_test.sh tests mldr itself when a core is built. What the table must keep: the two rows
name other bytes, else one of them can never bind, and no other file of the iOS is read between them (mldr keeps one)."""

import json
import unittest
from pathlib import Path

PINS = Path(__file__).resolve().parents[3] / "darling/tpidrro-pins"


class OneHash(unittest.TestCase):
    def test_two_builds_with_one_uuid_name_other_bytes_and_stand_together(self) -> None:
        if not PINS.is_dir():
            self.skipTest("canon/darling is not in this copy of the tree")
        rows = [
            (i["root_path"], i["uuid"].upper(), i["sha256"])
            for p in sorted(PINS.glob("*.json"))
            for i in json.loads(p.read_text())["images"]
            if not i["root_path"].startswith("@cache/")
        ]
        self.assertGreater(len(rows), 2)
        shared = 0
        for n, (path, uuid, digest) in enumerate(rows):
            for m in range(n + 1, len(rows)):
                if rows[m][:2] != (path, uuid):
                    continue
                shared += 1
                self.assertNotEqual(rows[m][2], digest, path)
                self.assertEqual({r[0] for r in rows[n:m]}, {path})
        self.assertEqual(shared, 1)  # iOS 27.2 and its build for the folding iPhone


if __name__ == "__main__":
    unittest.main()
