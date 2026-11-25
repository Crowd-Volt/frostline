"""`frostline gc` cuts the middle out of a finished launch record's stderr.log and leaves a marker line that says where the next
line was in the original. doctor dates a line without a timestamp by its byte offset in the log (the monitor's size samples), so
the offsets after the marker must be the original ones.
Run: python3 -m unittest canon/stack/tools/tests/test_doctor_gc_marker.py"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
import frostline_doctor as D  # noqa: E402
import frostline_gc as GC  # noqa: E402


class Offsets(D.LogParser):
    def __init__(self, path: str) -> None:
        self.run, self.path, self.role, self.proc = None, path, "app-stderr", None
        self.rel = "stderr.log"
        self.seen: list[tuple[str, int]] = []

    def line(self, line: str, off: int, lineno: int) -> None:
        self.seen.append((line.split()[1], off))

    def flush(self) -> None:
        pass


class GcMarker(unittest.TestCase):
    def test_lines_after_the_cut_keep_their_original_byte_offsets(self) -> None:
        lines = [
            f"darling: L{i:06d} some diagnostic text here\n".encode()
            for i in range(2000)
        ]
        original = b"".join(lines)
        starts, at = {}, 0
        for i, raw in enumerate(lines):
            starts[f"L{i:06d}"] = at
            at += len(raw)
        keep = 8000
        head, marker, tail = GC._cut(original[:keep], original[-keep:], len(original))
        trimmed = head + marker + tail
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "stderr.log")
            Path(path).write_bytes(trimmed)
            parser = Offsets(path)
            parser.parse()
        seen = dict(parser.seen)
        self.assertNotIn("gc:", " ".join(seen), "the marker is not a log line")
        self.assertEqual(seen["L000000"], 0)
        last = f"L{len(lines) - 1:06d}"
        self.assertEqual(
            seen[last], starts[last], "a tail line is at the byte it had before the cut"
        )
        for key, offset in seen.items():
            self.assertEqual(offset, starts[key], key)

    def test_a_marker_that_is_not_ours_is_an_ordinary_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "stderr.log")
            Path(path).write_text(
                "darling: A first\nfrostline gc: something else darling: x\ndarling: B last\n"
            )
            parser = Offsets(path)
            parser.parse()
        self.assertEqual(
            dict(parser.seen)["B"],
            len("darling: A first\nfrostline gc: something else darling: x\n"),
        )


FAKE = b"frostline gc: 5 bytes of this log were removed here, the next line is at byte 0 (it was 10 bytes)\n"


def parse(data: bytes) -> dict[str, int]:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "stderr.log")
        Path(path).write_bytes(data)
        parser = Offsets(path)
        parser.parse()
    return dict(parser.seen)


def starts_of(lines: list[bytes]) -> dict[str, int]:
    out, at = {}, 0
    for raw in lines:
        if raw.startswith(b"darling: "):
            out[raw.split()[1].decode()] = at
        at += len(raw)
    return out


def numbered(n: int) -> list[bytes]:
    return [f"darling: L{i:06d} some diagnostic text here\n".encode() for i in range(n)]


class Forged(unittest.TestCase):
    """the app owns the log and can write any line: a marker counts only when it agrees with the file"""

    def test_the_constant_is_the_one_gc_cuts_with(self) -> None:
        self.assertEqual(D.GC_KEEP, GC.STDERR_KEEP)

    def test_a_fake_that_is_the_only_marker_in_a_small_file_changes_nothing(
        self,
    ) -> None:
        data = b"darling: A first\n" + FAKE + b"darling: B last\n"
        self.assertEqual(
            parse(data), {"A": 0, "B": len(b"darling: A first\n") + len(FAKE)}
        )

    def test_a_fake_with_a_huge_or_backwards_offset_changes_nothing(self) -> None:
        for at in (0, 900000000, 5):
            fake = f"frostline gc: 5 bytes of this log were removed here, the next line is at byte {at} (it was 900000005 bytes)\n".encode()
            data = b"darling: A first\n" + fake + b"darling: B last\n"
            self.assertEqual(
                parse(data)["B"], len(b"darling: A first\n") + len(fake), at
            )

    def test_a_fake_in_a_log_too_long_to_have_been_cut_changes_nothing(self) -> None:
        pad = b"darling: P pad pad pad pad pad pad pad pad pad\n" * 400000
        data = b"darling: A first\n" + FAKE + pad + b"darling: Z last\n"
        self.assertGreater(len(data), 2 * D.GC_KEEP + 4096)
        self.assertEqual(parse(data)["Z"], len(data) - len(b"darling: Z last\n"))

    def test_fakes_in_the_kept_ends_do_not_disturb_the_real_marker(self) -> None:
        lines = numbered(2000)
        lines.insert(5, FAKE)  # in the head the cut keeps
        lines.insert(1990, FAKE)  # in the tail it keeps
        original = b"".join(lines)
        head, marker, tail = GC._cut(original[:8000], original[-8000:], len(original))
        self.assertIn(FAKE, head)
        self.assertIn(FAKE, tail)
        seen = parse(head + marker + tail)
        want = starts_of(lines)
        for key, offset in seen.items():
            self.assertEqual(offset, want[key], key)
        self.assertEqual(
            seen["L001999"],
            want["L001999"],
            "the real marker still restores the original offsets",
        )
        self.assertEqual(seen["L000000"], 0)

    def test_a_second_copy_of_the_real_marker_is_ignored_rather_than_guessed(
        self,
    ) -> None:
        original = b"".join(numbered(2000))
        head, marker, tail = GC._cut(original[:8000], original[-8000:], len(original))
        data = head + marker + marker + tail  # the size no longer fits either copy
        self.assertEqual(parse(data)["L001999"], len(data) - len(numbered(2000)[-1]))

    def test_carriage_returns_before_the_marker_do_not_misplace_it(self) -> None:
        lines = [
            f"darling: L{i:06d} progress\rdarling: R{i:06d} more\n".encode()
            for i in range(1500)
        ]
        original = b"".join(lines)
        head, marker, tail = GC._cut(original[:8000], original[-8000:], len(original))
        seen = parse(head + marker + tail)
        self.assertEqual(
            seen["R001499"],
            original.index(b"darling: R001499"),
            "counted as parse() counts lines",
        )


def marker(removed: int, at: int, size: int) -> bytes:
    """a marker in the shape gc writes, with fixed-width numbers so that building a consistent file needs no iteration"""
    return f"frostline gc: {removed:010d} bytes of this log were removed here, the next line is at byte {at:010d} (it was {size:010d} bytes)\n".encode()


def consistent(head: bytes, tail: bytes, removed: int = 500) -> bytes:
    """head + a marker that agrees with the whole file + tail"""
    off = len(head)
    at = off + removed
    return head + marker(removed, at, at + len(tail)) + tail


class Invariants(unittest.TestCase):
    PAD = b"darling: P pad pad pad pad pad pad pad pad pad\n"

    def test_a_marker_that_agrees_with_its_file_is_honoured(self) -> None:
        head = numbered(40)
        tail = [f"darling: T{i:06d} tail text here\n".encode() for i in range(40)]
        data = consistent(b"".join(head), b"".join(tail))
        seen = parse(data)
        self.assertEqual(seen["L000000"], 0)
        self.assertEqual(
            seen["T000039"],
            len(b"".join(head)) + 500 + len(b"".join(tail[:-1])),
            "the next line was 500 bytes on",
        )

    def test_a_marker_with_more_than_the_kept_bytes_after_it_is_ignored(self) -> None:
        head = b"".join(numbered(40))
        tail = self.PAD * ((D.GC_KEEP + 1000) // len(self.PAD) + 1)
        self.assertGreater(len(tail), D.GC_KEEP)
        self.assertLessEqual(len(head) + len(tail), 2 * D.GC_KEEP)
        data = consistent(head, tail) + b"darling: Z end\n"
        self.assertEqual(
            parse(data)["Z"],
            len(data) - len(b"darling: Z end\n"),
            "agrees with the file, but no cut leaves this much",
        )

    def test_a_marker_after_more_than_the_kept_bytes_is_ignored(self) -> None:
        head = self.PAD * ((D.GC_KEEP + 1000) // len(self.PAD) + 1)
        self.assertGreater(len(head), D.GC_KEEP + 1)
        data = consistent(head, b"darling: Z end\n")
        self.assertEqual(parse(data)["Z"], len(data) - len(b"darling: Z end\n"))

    def test_two_markers_that_each_agree_with_the_file_are_both_ignored(self) -> None:
        a, b, c = numbered(10), numbered(10), numbered(10)
        len_a, len_b, len_c = (len(b"".join(x)) for x in (a, b, c))
        m_len = len(marker(0, 0, 0))
        total = len_a + m_len + len_b + m_len + len_c
        m1 = marker(500, len_a + 500, len_a + 500 + (total - len_a - m_len))
        off2 = len_a + m_len + len_b
        m2 = marker(700, off2 + 700, off2 + 700 + len_c)
        data = b"".join(a) + m1 + b"".join(b) + m2 + b"".join(c)
        self.assertEqual(len(data), total)
        self.assertEqual(
            parse(data)["L000009"],
            len(data) - len(c[-1]),
            "two agree: not told apart, neither moves the offsets",
        )


if __name__ == "__main__":
    unittest.main()
