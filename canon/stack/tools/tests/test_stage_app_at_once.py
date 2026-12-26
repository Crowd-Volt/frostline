"""Several launches of one app that this machine has never seen: each copies it, one copy is put in place, every phone starts from
that one. Each launch is a process of its own here, and the test holds it at the moment that matters, so nothing hangs on luck.

Run: cd canon/stack/tools/tests && python3 -m unittest test_stage_app_at_once"""

import fcntl
import multiprocessing
import os
import plistlib
import shutil
import sys
import unittest
from collections.abc import Callable
from multiprocessing.connection import Connection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-at-once-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402

COPIED = "has its own copy, has not looked again"
PLACES = "is about to put its copy in place"
CLEARS = "is about to clear what a dead launch left"
WAITS = "waits for another launch"
LONG_S = 60
Said = tuple[
    str, str, int
]  # where it stands, then its folder and which folder that is, or why it failed


def launch(app: Path, stops: tuple[str, ...], line: Connection) -> None:
    """one launch's copy of APP. It says on LINE when it is at one of STOPS and goes on when it is told to; it says when it has to
    wait for another launch's lock, and how it ended."""
    write_bytes, rename, rmtree, flock = (
        Path.write_bytes,
        os.rename,
        shutil.rmtree,
        fcntl.flock,
    )

    def stop(where: str) -> None:
        if where in stops:
            line.send((where, "", 0))
            line.recv()

    def writes(path: Path, data: bytes) -> int:
        written = write_bytes(path, data)  # the receipt: the last file of its own copy
        stop(COPIED)
        return written

    def renames(src: Path, dst: Path) -> None:
        stop(PLACES)
        rename(src, dst)

    def removes(
        path: Path,
        *,
        onexc: Callable[[Callable[..., object], str, BaseException], object],
    ) -> None:
        if path.name.startswith(".stage-999999999"):
            stop(CLEARS)
        rmtree(path, onexc=onexc)

    def locks(fd: int, operation: int) -> None:
        try:
            flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            line.send((WAITS, "", 0))
            flock(fd, operation)

    with (
        patch.object(Path, "write_bytes", writes),
        patch.object(os, "rename", renames),
        patch.object(shutil, "rmtree", removes),
        patch.object(fcntl, "flock", locks),
    ):
        try:
            d = F.stage_app(app)[0]
            line.send(("done", str(d), d.stat().st_ino))
        except Exception as e:  # noqa: BLE001 - the test compares it
            line.send(("failed", repr(e), 0))


class AtOnce(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        self.staged = root / "frostline-apps"
        self.staged.mkdir()
        for name, value in {
            "CFG": SimpleNamespace(state=root),
            "APPS": self.staged,
            "_verdict_helper": lambda: None,
        }.items():
            self.enterContext(patch.object(F, name, value))
        self.app = root / "Fresh.app"
        (self.app / "Frameworks").mkdir(parents=True)
        plist = {"CFBundleIdentifier": "com.example.fresh", "CFBundleExecutable": "F"}
        (self.app / "Info.plist").write_bytes(plistlib.dumps(plist))
        (self.app / "F").write_bytes(b"code")
        (self.app / "Frameworks/lib.dylib").write_bytes(b"lib")
        os.chmod(self.app / "Frameworks", 0o555)  # as in Apple's own apps

    def start(self, *stops: str) -> tuple[Callable[[], Said], Callable[[], None]]:
        """starts one launch; (what it says next, let it go on)"""
        fork = multiprocessing.get_context("fork")
        ours, theirs = fork.Pipe()
        process = fork.Process(target=launch, args=(self.app, stops, theirs))
        process.start()
        theirs.close()

        def end() -> None:
            process.kill()
            process.join()
            ours.close()

        self.addCleanup(end)

        def says() -> Said:
            self.assertTrue(ours.poll(LONG_S), "the launch says nothing")
            said: Said = ours.recv()
            return said

        return says, lambda: ours.send("go on")

    def ends(
        self, says: Callable[[], Said], said: Said | None = None
    ) -> tuple[Path, int]:
        """the folder that this launch starts its phone from, and which folder it was then (SAID: what it has said already)"""
        what, folder, inode = said or says()
        while what == WAITS:
            what, folder, inode = says()
        self.assertEqual(what, "done", folder)
        return Path(folder), inode

    def assert_one_whole_copy(self, d: Path, inode: int) -> None:
        self.assertEqual([p.name for p in self.staged.iterdir()], [d.name])
        self.assertEqual(d.stat().st_ino, inode, "the copy in use was replaced")
        copy = d / "expanded/Fresh.app"
        self.assertEqual((copy / "F").read_bytes(), b"code")
        self.assertEqual((copy / "Frameworks/lib.dylib").read_bytes(), b"lib")

    def test_a_copy_that_came_after_the_last_look(self) -> None:
        # was: "Directory not empty", and that phone did not start
        first, first_goes_on = self.start(PLACES)
        self.assertEqual(first()[0], PLACES)
        second, _ = self.start()
        said = second()
        first_goes_on()
        d, inode = self.ends(first)
        self.assertEqual(self.ends(second, said), (d, inode))
        self.assert_one_whole_copy(d, inode)

    def test_a_copy_that_a_phone_has_started_from_stays(self) -> None:
        # was: the slower launch removed it and put its own there
        slow, slow_goes_on = self.start(COPIED)
        self.assertEqual(slow()[0], COPIED)
        quick, _ = self.start()
        d, inode = self.ends(quick)
        slow_goes_on()
        self.assertEqual(self.ends(slow), (d, inode))
        self.assert_one_whole_copy(d, inode)

    def test_a_broken_copy_is_replaced_once(self) -> None:
        d = F.stage_app(self.app)[0]
        for name, harm in {
            "another receipt": lambda: (d / "receipt.json").write_text("{}"),
            "no receipt": lambda: (d / "receipt.json").unlink(),
        }.items():
            with self.subTest(name):
                harm()
                (d / "expanded/Fresh.app/F").write_bytes(b"harm")
                slow, slow_goes_on = self.start(COPIED)
                self.assertEqual(slow()[0], COPIED)
                quick, _ = self.start()
                self.assertEqual(self.ends(quick)[0], d)
                inode = d.stat().st_ino
                self.assert_one_copy_beside_the_slow_one(d)
                slow_goes_on()
                self.assertEqual(self.ends(slow), (d, inode))
                self.assert_one_whole_copy(d, inode)

    def assert_one_copy_beside_the_slow_one(self, d: Path) -> None:
        names = [p.name for p in self.staged.iterdir() if p != d]
        self.assertEqual(len(names), 1, names)
        self.assertTrue(names[0].startswith(".stage-"), names)
        self.assertEqual((d / "expanded/Fresh.app/F").read_bytes(), b"code")

    def test_two_that_clear_a_dead_launch_s_copy(self) -> None:
        (self.staged / ".stage-999999999-7" / "expanded").mkdir(parents=True)
        one, one_goes_on = self.start(COPIED, CLEARS)
        two, two_goes_on = self.start(COPIED)
        self.assertEqual((one()[0], two()[0]), (COPIED, COPIED))
        quick, _ = self.start()
        d, inode = self.ends(quick)
        one_goes_on()
        self.assertEqual(one()[0], CLEARS)
        two_goes_on()
        said = two()
        one_goes_on()
        self.assertEqual(self.ends(one), (d, inode))
        self.assertEqual(self.ends(two, said), (d, inode))
        self.assert_one_whole_copy(d, inode)

    def test_eight_at_once(self) -> None:
        launches = [self.start(COPIED) for _ in range(8)]
        self.assertEqual([says()[0] for says, _ in launches], [COPIED] * 8)
        for _, goes_on in launches:
            goes_on()
        ended = {self.ends(says) for says, _ in launches}
        self.assertEqual(len(ended), 1, ended)
        self.assert_one_whole_copy(*ended.pop())


if __name__ == "__main__":
    unittest.main()
