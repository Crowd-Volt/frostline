"""lab 3 v190: a fat file whose slices are all Apple GPU code (a .metallib, cputype 0x01000017) is not a CPU Mach-O, so the
setup census does not count it as fat_without_arm64 (27.2's CoreImage.metallib refused the whole runtime before).
Run: python3 -m unittest canon/stack/tools/tests/test_macho_kind_gpu.py"""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True
import frostline_extract as E  # noqa: E402


def fat(*cpus: int) -> bytes:
    return (
        b"\xca\xfe\xba\xbe"
        + struct.pack(">I", len(cpus))
        + b"".join(struct.pack(">IIIII", c, 0, 0, 0, 0) for c in cpus)
    )


class GpuFat(unittest.TestCase):
    def test_kinds(self) -> None:
        self.assertEqual(E._macho_kind(fat(0x01000017, 0x01000017)), "not_macho")
        self.assertEqual(E._macho_kind(fat(0x01000007)), "fat_without_arm64")
        self.assertEqual(E._macho_kind(fat(0x0100000C, 0x01000017)), "fat_with_arm64")


if __name__ == "__main__":
    unittest.main()
