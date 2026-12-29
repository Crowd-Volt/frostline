"""A download that was cut off goes on where it stopped and ends right (frostline_stream.stream_to_dmg).

The archive here has the form of Apple's: an outer entry that is a PBZX stream, in it one entry with the disk image, and behind the image the
bytes of error correction (YEC). MEASURED 2026-12-29 with iOS 27.2: every download that had a checkpoint ended with "expected an AA01 header",
after the last byte and at each further try, since the resume did not step over them. The encryption is left out; nothing is fetched.
Run: python3 canon/stack/tools/tests/test_setup_resume.py"""

import collections
import hashlib
import io
import itertools
import os
import random
import struct
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_fetch as FF  # noqa: E402
import frostline_stream as FS  # noqa: E402
import frostline_ui as U  # noqa: E402

MEMBER, BLOCK, PIECE = "AssetData/Restore/a.dmg", 64 << 10, 10_007


def field(key: str, value: int, size: str = "8") -> bytes:
    return (key + size).encode() + value.to_bytes(FS.AA_SIZES[size], "little")


def entry(*fields: bytes) -> bytes:
    body = b"".join(fields)
    return b"AA01" + struct.pack("<H", 6 + len(body)) + body


def archive(image: bytes, after: int) -> bytes:
    path = MEMBER.encode()
    named = entry(
        field("TYP", ord("F"), "1"),
        b"PATP" + struct.pack("<H", len(path)) + path,
        field("DAT", len(image)),
        *([field("YEC", after)] if after else []),
    )
    inner = named + image + b"\xff" * after
    blocks = [inner[i : i + BLOCK] for i in range(0, len(inner), BLOCK)]
    pbzx = b"pbzx" + bytes(8)
    pbzx += b"".join(struct.pack(">QQ", len(b), len(b)) + b for b in blocks)
    return (
        entry(field("YOP", ord("M"), "1"), field("DAT", 7))
        + b"x" * 7
        + (entry(field("YOP", ord("E"), "1"), field("DAT", len(pbzx))) + pbzx)
    )


class Plaintext:
    """AEA's place in the driver, for an archive that is not encrypted: a cluster is a piece"""

    prologue = "00"

    def __init__(
        self,
        reader: FS.HashingReader,
        *_: object,
        resume: dict[str, Any] | None = None,
        **__: object,
    ) -> None:
        self.r, self.plain = reader, resume["plain"] if resume else 0
        self.clusters: collections.deque[dict[str, Any]] = collections.deque(maxlen=64)
        self.cluster = resume["cluster"] if resume else 0

    def segments(self) -> Iterator[bytes]:
        while self.plain < self.r.src.total:
            self.clusters.append(
                {
                    "cluster": self.cluster,
                    "cipher": self.r.offset,
                    "plain": self.plain,
                    "cmac": "",
                    "sha": self.r.sha.midstate(),
                }
            )
            piece = self.r.read(min(PIECE, self.r.src.total - self.plain))
            self.plain += len(piece)
            self.cluster += 1
            yield piece


class CutOff(Exception):
    pass


class Resume(unittest.TestCase):
    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dmg = Path(t.name) / "runtime.dmg"
        self.image = random.Random(7).randbytes(1 << 20)
        self.state: dict[str, Any] = {}
        self.gone: BaseException | None = None

    def download(
        self, whole: bytes, cut_after: int = 0, gone_at: int = 0, tick: int = 30
    ) -> dict[str, Any]:
        """one run; it ends by CutOff at its CUT_AFTERth checkpoint, or at byte GONE_AT of the archive. With TICK 30 the clock moves so fast that every
        block has a checkpoint, with 0 it stands still and none has"""
        saved = itertools.count(1)

        def save() -> None:
            if "stream" in self.state and next(saved) == cut_after:
                raise CutOff

        class Fetched(io.BytesIO):
            total, attempts = len(whole), 0

            def __init__(
                self, _url: object, start: int, total: int, **_: object
            ) -> None:
                super().__init__(whole)
                self.seek(start)
                asked.append(start)

            def read(self, size: int | None = -1, /) -> bytes:
                if gone_at and self.tell() + (size or 0) > gone_at:
                    raise self.gone
                return super().read(size)

            gone: BaseException = CutOff()

        if gone_at > 0 and self.gone:
            Fetched.gone = self.gone
        asked: list[int] = []
        row = {
            "archive_bytes": len(whole),
            "archive_sha256": hashlib.sha256(whole).hexdigest(),
            "dmg_member": MEMBER,
            "dmg_bytes": len(self.image),
        }
        clock = itertools.count(0, tick)
        with (
            mock.patch.object(FS, "Fetcher", Fetched),
            mock.patch.object(FS, "AEA", Plaintext),
            mock.patch.object(FS.time, "monotonic", lambda: float(next(clock))),
        ):
            got = FS.stream_to_dmg(
                None, lambda: b"", row, str(self.dmg), self.state, save, 2
            )
        return dict(got, asked=asked)

    def test_one_that_was_cut_off_goes_on_and_ends_right(self) -> None:
        for after in (0, 5, 3 * BLOCK + 17):
            whole = archive(self.image, after)
            for cuts in ((1,), (3, 4), (2, 1, 5)):
                self.state.clear()
                for at in cuts:
                    with self.assertRaises(CutOff):
                        self.download(whole, at)
                    self.assertFalse(self.dmg.exists())
                got = self.download(whole)
                self.assertGreater(got["asked"][0], 0, "it began anew")
                self.assertEqual(self.dmg.read_bytes(), self.image, (after, cuts))
                self.assertNotIn("stream", self.state)
                os.unlink(self.dmg)

    def test_a_stop_by_hand_and_a_lost_connection_keep_all_that_came(self) -> None:
        """8 GB came in 19 s, before the first checkpoint, and all of it was fetched again (MEASURED 2026-12-29)"""
        whole = archive(self.image, 5)
        for self.gone in (
            KeyboardInterrupt(),
            FS.StreamError("download failed: the range at 7.58 GB failed 12 times"),
        ):
            self.state.clear()
            for at in (len(whole) // 2, len(whole) * 3 // 4):  # twice on the way
                with self.assertRaises(type(self.gone)):
                    self.download(whole, gone_at=at, tick=0)
            got = self.download(whole, tick=0)
            self.assertGreater(got["asked"][0], len(whole) * 3 // 4 - 10 * BLOCK)
            self.assertEqual(self.dmg.read_bytes(), self.image)

    def test_a_checkpoint_of_an_earlier_kit_is_not_taken(self) -> None:
        whole = archive(self.image, 5)
        with self.assertRaises(CutOff):
            self.download(whole, 3)
        del self.state["stream"]["after"]  # it does not say what follows the image
        self.assertEqual(self.download(whole)["asked"], [0])
        self.assertEqual(self.dmg.read_bytes(), self.image)

    def test_one_that_does_not_go_on_begins_anew_the_next_time(self) -> None:
        whole = archive(self.image, 5)
        with self.assertRaises(CutOff):
            self.download(whole, 3)
        self.state["stream"]["after"] = 4
        with self.assertRaisesRegex(FS.StreamError, "the next one begins anew"):
            self.download(whole)
        self.assertEqual(self.download(whole)["asked"], [0])
        self.assertEqual(self.dmg.read_bytes(), self.image)

    def test_a_connection_that_is_gone_is_said_where_the_bar_stands_still(self) -> None:
        out = io.StringIO()
        with U.UI(json_out=False, out=out, err=out).stage(
            "Download from Apple", 100, "bytes"
        ) as stg:
            stg.progress(40, 100, "")
            FF.heard(stg, "resuming at 7.58 GB of the archive")
            self.assertNotIn("again", stg._status())
            FF.heard(stg, "range 7.58 GB retry 6 (URLError)")
            self.assertIn("no answer from Apple, trying again", stg._status())
            stg.progress(41, 100, "")
            self.assertNotIn("again", stg._status())
        text = Path(FF.__file__).read_text()
        self.assertEqual(text.count("log=lambda text: heard(stg, text)"), 2)
        self.assertEqual(text.count("log=stg.note"), 2, "of the two unpacks")


if __name__ == "__main__":
    unittest.main()
