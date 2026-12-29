"""iOS 27 ends an app that was built with its SDK and takes up no scene: `up`, relaunch, status and autopsy say so.

The library cache here is made up: two images with a few named functions, laid out as Apple's is (its main file and one more), so that no
file of Apple's is needed. The addresses in the log lines are those of the made-up functions.
"""

import json
import os
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS / "tests")]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_ios_end as E  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # the phone's files are read below a run's folder only

BASE = 0x1C0000000
OTHER, UIKIT = BASE + 0x1000, BASE + 0x40000
LINKS = BASE + 0x100000  # the names lie in the second file
RULE = f"____{E.RULE[1:]}_block_invoke"
FUNCTIONS = {
    "_first": 0x400,
    RULE: 0x800,
    "_after": 0xC00,
}


def image(at: int, functions: dict[str, int], names_at: int) -> tuple[bytes, bytes]:
    """(the header, the names) of an image at the address AT whose names lie at NAMES_AT of the second file"""
    strings, rows = b"\0", b""
    for name, offset in functions.items():
        rows += struct.pack("<IBBHQ", len(strings), 0x1E, 1, 0, at + offset)
        strings += name.encode() + b"\0"
    # an entry of the debugger and a name that lies elsewhere: neither is a function of this image
    rows += struct.pack("<IBBHQ", 1, 0x24, 1, 0, at + 0x810)
    rows += struct.pack("<IBBHQ", 1, 0x01, 0, 0, at + 0x811)
    count = len(functions) + 2

    def segment(name: bytes, start: int, size: int, file_at: int) -> bytes:
        return struct.pack(
            "<II16sQQQQiiII", 0x19, 72, name, start, size, file_at, size, 5, 5, 0, 0
        )

    body = segment(b"__TEXT", at, 0x1000, 0) + segment(
        b"__LINKEDIT", LINKS, 0x8000, 0x5000
    )
    body += struct.pack(
        "<IIIIII",
        2,
        24,
        0x5000 + names_at,
        count,
        0x5000 + names_at + len(rows),
        len(strings),
    )
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 3, len(body), 0, 0)
    return header + body, rows + strings


def library(folder: Path) -> Path:
    main = bytearray(0x41000)
    main[:16] = b"dyld_v1   arm64\0"
    struct.pack_into("<II", main, 16, 0x200, 1)
    struct.pack_into("<QQQ", main, 0x200, BASE, len(main), 0)
    struct.pack_into("<II", main, 0x1C0, 0x240, 2)
    second = bytearray(0x8000)
    second[:16] = main[:16]
    struct.pack_into("<II", second, 16, 0x200, 1)
    struct.pack_into("<QQQ", second, 0x200, LINKS, len(second), 0)
    for i, (at, name, functions) in enumerate(
        ((OTHER, "/other", {RULE: 0x800}), (UIKIT, E.UIKIT, FUNCTIONS))
    ):
        path = 0x300 + 0x100 * i
        struct.pack_into("<QQQI", main, 0x240 + 32 * i, at, 0, 0, path)
        main[path : path + len(name) + 1] = name.encode() + b"\0"
        header, names = image(at, functions, 0x1000 * (i + 1))
        main[at - BASE : at - BASE + len(header)] = header
        second[0x1000 * (i + 1) : 0x1000 * (i + 1) + len(names)] = names
    folder.mkdir(parents=True, exist_ok=True)
    (folder / E.CACHE).write_bytes(main)
    (folder / (E.CACHE + ".01")).write_bytes(second)
    (folder / (E.CACHE + ".map")).write_text("not a part of it")
    return folder


def fault(address: int, signal: int = 5, tid: int = 41, pid: int = 41) -> str:
    return (
        f"darling: native-fault tid={tid} signal={signal} code=1 pc=0x{address:X} lr=0x1 x0=0x0 sp=0x1 fp=0x1 mono_us=9\n"
        f"darling: native-fault-addr tid={tid} pid={pid} signal={signal} code=1 addr=0x{address:X} mono_us=9\n"
    )


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Path(folder.name)
        self.cache = library(self.d / "cache")
        self.app = self.d / "app/expanded/Row.app"
        self.app.mkdir(parents=True)
        self.info({})

    def info(self, more: dict[str, Any]) -> None:
        (self.app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleName": "Row"} | more)
        )


class TheLibraryIsAsked(Case):
    def test_the_function_at_an_address(self) -> None:
        for offset, name in (
            (0x400, "_first"),
            (0x7FC, "_first"),
            (0x800, RULE),
            (0x810, RULE),
            (0xBFC, RULE),
            (0xC00, "_after"),
        ):
            with self.subTest(offset=hex(offset)):
                self.assertEqual(
                    E.function_at(self.cache, E.UIKIT, UIKIT + offset), name
                )

    def test_an_address_that_is_not_in_the_image(self) -> None:
        for address in (UIKIT + 0x1000, UIKIT + 0x10, OTHER + 0x800, 0):
            with self.subTest(address=hex(address)):
                self.assertIsNone(E.function_at(self.cache, E.UIKIT, address))

    def reason(self, log: str, cache: Path | None = None) -> dict[str, str] | None:
        return E.reason(log, 41, cache or self.cache, self.app)

    def test_only_the_function_of_the_rule_is_the_reason(self) -> None:
        because = {"why": E.ENDED + E.WITHOUT, "hint": E.HINT}
        self.assertEqual(self.reason(fault(UIKIT + 0x820)), because)
        for address in (UIKIT + 0x500, UIKIT + 0xC10, OTHER + 0x820):
            with self.subTest(address=hex(address)):
                self.assertIsNone(self.reason(fault(address)))
        self.assertEqual(
            self.reason(fault(UIKIT + 0x500) + fault(UIKIT + 0x820)), because
        )

    def test_the_trap_is_the_app_s_own(self) -> None:
        """another program of the phone that iOS ends the same way is not the app; a thread of the app is"""
        self.assertIsNone(self.reason(fault(UIKIT + 0x820, tid=50, pid=50)))
        self.assertIsNotNone(self.reason(fault(UIKIT + 0x820, tid=50, pid=41)))

    def test_a_library_that_cannot_be_read_says_nothing(self) -> None:
        trap = fault(UIKIT + 0x820)
        self.assertIsNone(E.reason(trap, 41, None, self.app))
        self.assertIsNone(self.reason(trap, self.d / "none"))
        self.assertIsNone(self.reason(trap, self.app))
        whole = (self.cache / E.CACHE).read_bytes()
        for size in (0, 8, 0x100, 0x1C4, 0x250, 0x40010):
            with self.subTest(size=size):
                (self.cache / E.CACHE).write_bytes(whole[:size])
                self.assertIsNone(self.reason(trap))

    def test_a_long_list_of_traps_is_not_looked_up_one_by_one(self) -> None:
        with mock.patch.object(E, "function_at", return_value=None) as asked:
            self.reason("".join(fault(UIKIT + 4 * i) for i in range(500)))
            self.assertEqual(asked.call_count, E.MOST_TRAPS)


class TheWords(Case):
    def test_they_name_the_missing_entry(self) -> None:
        why = E.sentence(self.app)
        self.assertIn("iOS 27 itself ended it", why)
        self.assertIn("has no UIApplicationSceneManifest", why)
        self.assertIn("add UIApplicationSceneManifest", E.HINT)

    def test_an_app_that_has_the_entry_is_not_told_that_it_lacks_it(self) -> None:
        self.info({E.KEY: {"UIApplicationSupportsMultipleScenes": False}})
        why = E.sentence(self.app)
        self.assertNotIn("has no", why)
        self.assertIn("though its Info.plist has UIApplicationSceneManifest", why)

    def test_an_app_whose_list_cannot_be_read(self) -> None:
        for text in (b"", b"no list", plistlib.dumps(["a"])):
            (self.app / "Info.plist").write_bytes(text)
            with self.subTest(text=text[:8]):
                self.assertEqual(E.sentence(self.app), E.ENDED + E.UNREAD)
        self.assertEqual(E.sentence(None), E.ENDED + E.UNREAD)
        self.assertEqual(E.sentence(self.d / "none"), E.ENDED + E.UNREAD)

    def test_only_a_trap_counts(self) -> None:
        self.assertEqual(E.traps(fault(0x1C47C6C48), 41), [0x1C47C6C48])
        self.assertEqual(E.traps(fault(0x1C47C6C48, signal=11), 41), [])
        self.assertEqual(E.traps("the app says: " + fault(0x1C47C6C48), 41), [])


class WhereItIsSaid(Case):
    def setUp(self) -> None:
        super().setUp()
        self.run_dir = self.d / "run"
        self.run_dir.mkdir()
        self.record = {
            "dyld_cache": {"directory": str(self.cache)},
            "app_input": {"path": str(self.app)},
        }
        (self.run_dir / "result.json").write_text(json.dumps(self.record))
        self.session = {
            "app_run": str(self.run_dir),
            "app": {"dir": str(self.d / "app"), "app_name": "Row.app"},
            "device": "d1",
        }

    def ended(self, log: str, **exit_: object) -> dict[str, Any]:
        """the record of an app's end, with LOG in the phone's log"""
        (self.run_dir / "stderr.log").write_text("before\n" + log + "after\n")
        seen = {"pid": 41, "exit_signal": "SIGTRAP", **exit_}
        with (
            mock.patch.object(FRU, "app_exit", return_value=seen),
            mock.patch.object(FRU, "pid_reaped", return_value=True),
        ):
            return F._how_app_ended(self.session, 41, self.run_dir)

    def test_up_says_it(self) -> None:
        end = self.ended(fault(UIKIT + 0x820))
        self.assertEqual(
            end["ended_by_ios"], {"why": E.ENDED + E.WITHOUT, "hint": E.HINT}
        )
        told = FRU.app_ended(41, end, "before its first picture")
        self.assertEqual(
            told["what"],
            "the app (pid 41) exited before its first picture (SIGTRAP): iOS 27 itself ended it: an app built with the iOS 27 SDK has to "
            "use scenes, and the Info.plist of this one has no UIApplicationSceneManifest",
        )
        said = ERR.settled(told, "d1")
        self.assertEqual(
            (said["why"], said.get("next"), said["hint"]), ("app-exited", None, E.HINT)
        )

    def test_the_command_starts_the_app_on_ios_26_where_it_runs_there(self) -> None:
        for lowest, command in (
            ("17.0", "frostline --device auto up Row"),
            ("26.4", "frostline --device auto up Row"),
            ("27.0", None),
            ("", None),
            (["17"], None),
        ):
            self.info({"MinimumOSVersion": lowest})
            with self.subTest(lowest=lowest):
                end = self.ended(fault(UIKIT + 0x820))
                said = ERR.settled(FRU.app_ended(41, end), "d1")
                self.assertEqual(said.get("next"), command)
                self.assertEqual(said["hint"], E.ON_26 if command else E.HINT)
                self.assertNotIn("on_26", end["ended_by_ios"])
        # the phone without a name has the whole machine until it is gone
        self.info({"MinimumOSVersion": "17.0"})
        del self.session["device"]
        said = ERR.settled(FRU.app_ended(41, self.ended(fault(UIKIT + 0x820))), None)
        self.assertEqual(said["next"], "frostline up Row --queue 120")

    def test_another_end_stays_what_it_was(self) -> None:
        for log, exit_ in (
            ("", {}),
            (fault(UIKIT + 0x500), {}),
            (fault(UIKIT + 0x820), {"exit_signal": "SIGABRT"}),
            (fault(UIKIT + 0x820), {"abort_reason": "Fatal error: found nil"}),
        ):
            with self.subTest(log=log[:60], exit_=exit_):
                end = self.ended(log, **exit_)
                self.assertNotIn("ended_by_ios", end)
                self.assertEqual(
                    ERR.settled(FRU.app_ended(41, end), None)["next"],
                    "frostline autopsy",
                )

    def test_a_record_that_says_nonsense(self) -> None:
        for record in (
            {},
            [],
            {"dyld_cache": None},
            {"dyld_cache": []},
            {"dyld_cache": {"directory": 7}},
            {"dyld_cache": {"directory": str(self.d)}},
        ):
            (self.run_dir / "result.json").write_text(json.dumps(record))
            with self.subTest(record=record):
                self.assertNotIn("ended_by_ios", self.ended(fault(UIKIT + 0x820)))


class AFolderOfThePhones(unittest.TestCase):
    """The folder of the library cache is named by the run's record, which the phone can write: whatever lies there, the answer comes."""

    def ask(self, make: Callable[[Path], object]) -> tuple[int, str]:
        log = f"darling: native-fault tid=7 signal=5 code=1 pc=0x{UIKIT + 0x810:x} \n"
        with tempfile.TemporaryDirectory() as t:
            make(Path(t) / E.CACHE)
            code = "import sys; sys.path.insert(0, sys.argv[1]); import frostline_ios_end as E; from pathlib import Path; "
            code += "print(E.reason(sys.argv[2], 7, Path(sys.argv[3]), None))"
            said = subprocess.run(
                [sys.executable, "-c", code, str(TOOLS), log, t],
                capture_output=True,
                text=True,
                timeout=20,
            )
        return said.returncode, said.stdout.strip()

    @staticmethod
    def head(images: int) -> bytearray:
        b = bytearray(0x400)
        b[:16] = b"dyld_v1   arm64\0"
        struct.pack_into("<II", b, 16, 0x200, 1)
        struct.pack_into("<QQQ", b, 0x200, UIKIT - 0x300, 0x1000000, 0)
        struct.pack_into("<II", b, 0x1C0, 0x240, images)
        name = E.UIKIT.encode() + b"\0"
        struct.pack_into("<QQQI", b, 0x240, UIKIT, 0, 0, 0x280)
        b[0x280 : 0x280 + len(name)] = name
        return b

    def test_a_pipe_is_not_waited_for(self) -> None:
        self.assertEqual(self.ask(os.mkfifo), (0, "None"))

    def test_a_count_is_not_believed(self) -> None:
        b = self.head(images=1)
        struct.pack_into("<II", b, 0x300 + 16, 0xFFFFFFFF, 8)
        self.assertEqual(self.ask(lambda p: p.write_bytes(b)), (0, "None"))
        b = self.head(images=0xFFFFFFFF)
        self.assertEqual(self.ask(lambda p: p.write_bytes(b)), (0, "None"))


if __name__ == "__main__":
    unittest.main()
