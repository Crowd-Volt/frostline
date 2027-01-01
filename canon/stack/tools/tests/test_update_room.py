"""An update asks for the room it needs until its first phone is up, before it changes anything; a machine that is short says what can
go; and an install whose self-test failed ends with the way back as its last line. MEASURED 12-23: with 13 GB free the new kit went in,
took the old kit's shared cache over, left 8.5 GB, and every launch was refused from then on, the way back too.
Run: PYTHONPATH=.:tests python3 -m unittest tests.test_update_room (from canon/stack/tools)"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_bgbuild as BB  # noqa: E402
import frostline_config as FC  # noqa: E402
import frostline_gc as GC  # noqa: E402
import frostline_store as S  # noqa: E402
import frostline_update as U  # noqa: E402
import frostline_views as V  # noqa: E402

INSTALL = (TOOLS.parent / "kit/install.sh").read_text()
GB = 10**9


def function(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{.*?^\}}\n", INSTALL, re.S | re.M)
    assert found is not None, name
    return found.group(0)


def bash(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", "set -eu\n" + script], capture_output=True, text=True, timeout=60
    )


def first_start() -> str:
    return next(
        line for line in INSTALL.splitlines(True) if line.startswith("first_start() ")
    )


def snippet(name: str) -> str:
    """the text of one of install.sh's Python programs"""
    found = re.search(rf"^{name}='\n(.*?)^'\n", INSTALL, re.S | re.M)
    assert found is not None, name
    return found.group(1)


class Room(unittest.TestCase):
    """install.sh's ROOM_PY: the one number"""

    kit = "c" * 64

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(os.path.realpath(tmp.name))
        self.dyld = self.state / "protected/dyld"
        self.dyld.mkdir(parents=True)

    def ask(
        self,
        said: str = "10.0",
        was: str = "",
        new: str = "10.0",
        copies: int = 0,
        kit: str = "",
        view: str = "",
    ) -> dict[str, Any]:
        numbers = [
            "300000000",
            said,
            was,
            new,
            str(BB.CACHE_BUILD_BYTES),
            str(copies),
            view,
        ]
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                snippet("ROOM_PY"),
                str(self.state),
                kit or self.kit,
                *numbers,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(done.stdout)

    def test_it_is_the_launch_floor_the_kit_and_a_cache(self) -> None:
        r = self.ask()
        self.assertEqual(r["launch_bytes"], 10 * GB + 500_000_000)
        self.assertEqual(
            r["need_bytes"], r["launch_bytes"] + 300_000_000 + BB.CACHE_BUILD_BYTES
        )
        self.assertEqual(r["ok"], r["free_bytes"] >= r["need_bytes"])

    def test_the_updates_own_copies_are_said_not_asked_twice(self) -> None:
        one, three = self.ask(), self.ask(copies=3)
        self.assertEqual(one["need_bytes"], three["need_bytes"])
        self.assertAlmostEqual(
            float(three["need"]) - float(one["need"]), 0.9, delta=0.11
        )
        self.assertEqual((one["want"], three["want"]), (17, 18))

    def test_the_accounts_own_floor_counts(self) -> None:
        def floor(said: str, was: str = "", new: str = "10.0") -> float:
            return (self.ask(said, was, new)["launch_bytes"] - 500_000_000) / GB

        self.assertEqual(
            floor(said="1.0"), 1
        )  # FROSTLINE_MIN_FREE_GB on the core, or a runtime image
        self.assertEqual(
            floor(said="10.0", new="12.0"), 12
        )  # the installed kit's plain number: the new kit's counts
        self.assertEqual(floor(said="12.0", was="12.0", new="8.0"), 8)
        self.assertEqual(floor(said=""), 10)  # no answer from the account's gc
        self.assertEqual(floor(said="7.0", new=""), 7)

    def test_a_cache_this_kit_admitted_needs_no_room_again(self) -> None:
        key = "a" * 64
        (self.dyld / S.KITS_FILE).write_text(
            json.dumps({"manifest:" + self.kit: {"key": key}})
        )
        full = self.ask()["need_bytes"]  # recorded, and gone
        (self.dyld / key).mkdir()
        self.assertEqual(self.ask()["need_bytes"], full - BB.CACHE_BUILD_BYTES)
        self.assertEqual(self.ask(kit="d" * 64)["need_bytes"], full)

    def test_the_view_that_the_first_start_builds_is_asked_for(self) -> None:
        """MEASURED 12-23: an update from 0.2.0 with 15.0 GB free went in and left 12.4, too little for the shared cache"""
        plain, asked = self.ask(), self.ask(view=str(V.VIEW_BYTES))
        self.assertEqual(asked["need_bytes"], plain["need_bytes"] + V.VIEW_BYTES)
        self.assertEqual((asked["need"], asked["want"]), ("18.6", 19))
        key = "a" * 64  # this kit's cache is here, so its view is too
        (self.dyld / key).mkdir()
        (self.dyld / S.KITS_FILE).write_text(
            json.dumps({"manifest:" + self.kit: {"key": key}})
        )
        self.assertEqual(
            self.ask(view=str(V.VIEW_BYTES))["need_bytes"],
            plain["need_bytes"] - BB.CACHE_BUILD_BYTES,
        )

    def test_what_lies_on_another_disk_is_not_asked_of_this_one(self) -> None:
        """canon/docs/DEV-BOX.md, "A container": protected/views and protected/dyld on a tmpfs, the rest of the state on the disk"""
        both = self.ask(view=str(V.VIEW_BYTES))["need_bytes"]
        (self.state / "protected/views").symlink_to("/proc")  # another file system
        self.assertEqual(
            self.ask(view=str(V.VIEW_BYTES))["need_bytes"], both - V.VIEW_BYTES
        )
        self.dyld.rmdir()
        self.dyld.symlink_to("/proc")
        self.assertEqual(
            self.ask(view=str(V.VIEW_BYTES))["need_bytes"],
            both - V.VIEW_BYTES - BB.CACHE_BUILD_BYTES,
        )

    def test_a_view_of_another_kit_here_serves_when_the_same_files_make_it(
        self,
    ) -> None:
        maker = "/frostline/runtime/ui-runtime-inputs/resource_view.py\n"
        library = "/derive/additions/files/resources/usr/lib/libA.dylib\n"
        kits = {
            "new": "1  ./bin/a\n2  ." + maker + "5  ." + library,
            "same": "9  ./bin/a\n2  ." + maker + "5  ." + library,
            "other": "1  ./bin/a\n3  ." + maker + "5  ." + library,
            "library": "1  ./bin/a\n2  ." + maker + "6  ." + library,
            "old": "1  ./bin/a\n",  # a kit from before such files
        }
        with tempfile.TemporaryDirectory() as d:

            def view(*here: str, new: str = "new") -> int:
                shutil.rmtree(Path(d, "p-kits"), ignore_errors=True)
                for name in {*here, new}:
                    home = Path(d, "p-kits" if name in here else "archive", name)
                    (home / "stack/tools").mkdir(parents=True, exist_ok=True)
                    (home / "KIT-MANIFEST.sha256").write_text(kits[name])
                    for tool in ("config", "bgbuild", "views"):
                        shutil.copy(
                            TOOLS / f"frostline_{tool}.py", home / "stack/tools"
                        )
                at = Path(d, "p-kits" if new in here else "archive", new)
                with tarfile.open(Path(d, "new.tar"), "w") as t:
                    t.add(at, arcname=".")
                script = (
                    f'KIT_COPY_DIR= FLOOR_SAID=10.0 PREFIX={d}/p KITS={d}/p-kits STATE={self.state}; as_owner(){{ "$@"; }}\n'
                    + f"ROOM_PY='\n{snippet('ROOM_PY')}'\n"
                    + "".join(map(function, ("kit_number", "view_here", "kit_room")))
                )
                asked = []
                for kit in (f"{d}/new.tar", at):
                    done = bash(f"set -euo pipefail\n{script}kit_room {kit}\n")
                    size = Path(kit).stat().st_size if str(kit).endswith("tar") else 0
                    asked.append(
                        json.loads(done.stdout)["need_bytes"]
                        - 10 * GB
                        - 500_000_000
                        - BB.CACHE_BUILD_BYTES
                        - size
                    )
                self.assertEqual(asked[0], asked[1], "the archive and its folder")
                return asked[0]

            self.assertEqual(view(), V.VIEW_BYTES, "no kit here")
            self.assertEqual(view("other", "library", "old"), V.VIEW_BYTES)
            self.assertEqual(view("other", "same"), 0)
            # its own folder, put there by an install that was cut off before the first start
            self.assertEqual(view("new", "other"), V.VIEW_BYTES)
            self.assertEqual(view("same", new="old"), V.VIEW_BYTES)

    def test_a_record_that_means_nothing_is_no_cache(self) -> None:
        full = self.ask()["need_bytes"]
        for text in (
            "[]",
            "{",
            json.dumps({"manifest:" + self.kit: {"key": 3, "keys": 4}}),
        ):
            (self.dyld / S.KITS_FILE).write_text(text)
            self.assertEqual(self.ask()["need_bytes"], full)

    def test_its_numbers_are_read_as_text_and_nothing_of_the_archive_runs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tools = Path(d, "kit/stack/tools")
            tools.mkdir(parents=True)
            for name in (
                "frostline_config.py",
                "frostline_bgbuild.py",
                "frostline_store.py",
            ):
                (tools / name).write_text(
                    f"open({str(Path(d, 'ran'))!r}, 'w')\n" + (TOOLS / name).read_text()
                )
            Path(d, "kit/KIT-MANIFEST.sha256").write_text("m\n")
            with tarfile.open(Path(d, "kit.tar"), "w") as t:
                t.add(Path(d, "kit"), arcname=".")
            script = (
                f'KIT_COPY_DIR= FLOOR_SAID=10.0 PREFIX=/none KITS=/none STATE={self.state}; as_owner(){{ "$@"; }}\n'
                + f"ROOM_PY='\n{snippet('ROOM_PY')}'\n"
                + function("kit_number")
                + function("view_here")
                + function("kit_room")
            )
            for kit in ("kit.tar", "kit"):
                done = bash(
                    f"{script}kit_room {d}/{kit}\nkit_number {d}/{kit} frostline_bgbuild.py CACHE_BUILD_BYTES\n"
                )
                answer, cache = done.stdout.splitlines()
                self.assertEqual(int(cache), BB.CACHE_BUILD_BYTES, done.stderr)
                self.assertEqual(
                    json.loads(answer)["launch_bytes"], 10 * GB + 500_000_000
                )
            self.assertFalse(Path(d, "ran").exists())
            # a kit up to 0.3.0 knows only what a finished cache takes: that is asked for, not nothing
            (tools / "frostline_bgbuild.py").write_text("CACHE_BYTES = 3_300_000_000\n")
            done = bash(f"{script}kit_room {d}/kit\n")
            self.assertEqual(
                json.loads(done.stdout)["need_bytes"], 10 * GB + 3_800_000_000
            )


class WantFree(unittest.TestCase):
    """prune --want-free: a cache goes only when that brings the disk to what is wanted"""

    def prune(self, free: float, want: float, *more: str) -> list[bool]:
        runs: list[bool] = []

        def published(*a: object) -> dict[str, object]:
            runs.append(bool(a[5]))
            return {"ok": True, "count": 1, "gb": 3.3, "accounts": []}

        with (
            mock.patch.object(S, "require_root"),
            mock.patch.object(S, "prune_published", published),
            mock.patch.object(S, "free_bytes", return_value=int(free * GB)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            argv = ["prune", "--prefix", "/p", "--kits", "/k", "--active-only"]
            self.assertEqual(
                S.main([*argv, "--want-free", str(int(want * GB)), *more]), 0
            )
        return runs

    def test_it_removes_only_what_helps(self) -> None:
        self.assertEqual(self.prune(9, 10.5), [True, False])
        self.assertEqual(
            self.prune(11, 10.5), [True]
        )  # room enough: asked, nothing removed
        self.assertEqual(self.prune(4, 10.5), [True])  # it would not be enough
        self.assertEqual(self.prune(9, 10.5, "--dry-run"), [True, True])


class Installer(unittest.TestCase):
    """install.sh's own part: what it asks, says and removes"""

    def room(
        self,
        answers: list[dict[str, Any]],
        records: float = 0,
        caches: float = 0,
        prev: float = 0,
        mode: str = "install",
        fail: int = 0,
        late: bool = False,
        gc: dict[str, Any] | None = None,
    ) -> str:
        """update_room against a disk whose answers change with each prune; prev: what the previous kit's cache would bring; fail: another
        check has refused already; late: the answers change with each question after a prune that removed something; gc: its answer, in place
        of RECORDS and CACHES"""
        with tempfile.TemporaryDirectory() as d:
            for n, answer in enumerate(answers):
                Path(d, str(n)).write_text(json.dumps(answer) if answer else "")
            can = {
                "count": 3,
                "would_free_gb": records + caches,
                "shared_caches": {"gb": caches},
            }
            Path(d, "gc").write_text(json.dumps(gc or can) + "\n")
            script = (
                f"cd {d}; MODE={mode} FAIL={fail} KIT_ID=new KIT=/kit.tar STATE=/s WRAP=w free_gb=13 D= N= GONE= FLOOR_BAD= LATE={int(late)}\n"
                'sleep(){ echo "waits" >> asked; echo $(($(cat next) + 1)) > next; }; ask_floor(){ :; }\n'
                'ok(){ echo "ok $*"; }; warn(){ echo "warn $*"; }; bad(){ echo "bad $*"; FAIL=1; }\n'
                'prune_retired_kits(){ echo "retired $*"; }; prune_shared_caches(){ echo "caches $*"; echo $(($(cat next 2>/dev/null || echo 0) + 1)) > next; [ $LATE = 0 ] || GONE=1; }\n'
                f'run_cache_prune(){{ echo \'{{"count": 1, "gb": {prev}}}\'; echo "$*" >> asked; }}\n'
                'kit_room(){ n=$(cat next 2>/dev/null || echo 0); while [ ! -e "$n" ]; do n=$((n - 1)); done; cat "$n"; }; as_owner(){ cat gc; }\n'
                + "".join(
                    line
                    for line in INSTALL.splitlines(True)
                    if line.startswith(("json_word()", "room_ok()"))
                )
                + f"CAN_GO_PY='\n{snippet('CAN_GO_PY')}'\n"
                + "".join(
                    line
                    for line in INSTALL.splitlines(True)
                    if line.startswith("no_reckoning()")
                )
                + "".join(
                    map(function, ("room_after", "update_room", "room_from_prev"))
                )
                + 'ROOM_NEXT="" ROOM_CAN="" PREV_CACHE=""; update_room /kit.tar; echo "can: $ROOM_CAN"; echo "next: $ROOM_NEXT"\n'
                'echo "GOES ON"; room_from_prev || echo "stopped"; cat asked 2>/dev/null || true\n'
            )
            done = bash(script)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    @staticmethod
    def disk(free: float, need: float = 15.0) -> dict[str, Any]:
        return {
            "ok": free >= need,
            "need": f"{need:.1f}",
            "free": f"{free:.1f}",
            "want": 15,
            "need_bytes": int(need * GB),
            "free_bytes": int(free * GB),
        }

    def test_enough_room_goes_on(self) -> None:
        self.assertEqual(
            self.room([self.disk(40)]),
            "ok disk 40.0 GB free for /s (this update needs about 15.0)\ncan: \nnext: \nGOES ON\n",
        )

    def test_too_little_room_is_refused_with_one_number_and_what_can_go(self) -> None:
        said = self.room([self.disk(13), self.disk(13)], records=1.1, caches=3.3)
        self.assertIn(
            "bad disk This update needs about 15.0 GB free and there are 13.0. Nothing was changed.",
            said,
        )
        self.assertIn("next: frostline gc --free-to 15   (it lists", said)
        self.assertIn(
            "can: Can go: 3.3 GB old shared caches, 1.1 GB 3 records of ended sessions.\n",
            said,
        )
        self.assertIn(
            "1.0 GB too little", self.room([self.disk(13), self.disk(13)], records=1)
        )

    def test_with_nothing_of_ours_to_free_it_says_how_much_is_missing(self) -> None:
        said = self.room([self.disk(13), self.disk(13)])
        self.assertIn(
            "next: free 2.0 GB on the disk that holds /s, then this update", said
        )
        self.assertNotIn("gc --yes", said)

    def test_a_gc_that_refuses_is_not_a_gc_with_nothing_to_free(self) -> None:
        """what it says is the account's own word, and root's terminal repeats none of it"""
        refusal = {"ok": False, "error": "error", "message": "MINE", "next": "MINE"}
        for more, words in (
            ({}, ""),
            ({"unreadable": "MINE"}, ""),
            (
                {"unreadable": "gc-pins.json"},
                ": /s/gc-pins.json, which names the runs to keep, cannot be read",
            ),
        ):
            said = self.room([self.disk(13), self.disk(13)], gc={**refusal, **more})
            self.assertIn(
                f"can: What of Frostline can go could not be listed{words}.\n", said
            )
            self.assertIn(
                "next: frostline gc --dry-run (it says why), then this update again\n",
                said,
            )
            self.assertNotIn("MINE", said)
            self.assertNotIn("nothing there", said)

    def test_the_kits_before_the_previous_one_make_room_first(self) -> None:
        said = self.room([self.disk(13), self.disk(16)])
        self.assertIn("16.0 GB free now", said)
        self.assertIn("ok disk 16.0 GB free", said)
        self.assertNotIn("--active-only", said)
        still = self.room([self.disk(13), self.disk(14)])
        self.assertIn(
            "there are 14.0. Your kit and the one before it (frostline update --rollback) are as they were.",
            still,
        )

    def test_the_previous_kits_cache_goes_only_when_the_update_goes_on(self) -> None:
        said = self.room([self.disk(13), self.disk(13)], prev=3.3)
        before, after = said.split("GOES ON\n")
        self.assertIn(
            "removes the previous kit's shared cache (3.3 GB) when it starts", before
        )
        self.assertNotIn("bad ", before)
        self.assertNotIn(
            "--active-only", before
        )  # asked with --dry-run (below), not removed
        self.assertIn("caches /kit.tar --active-only --want-free 15000000000\n", after)
        self.assertIn("/kit.tar --active-only --dry-run --want-free 15000000000", after)
        self.assertIn("stopped", after)  # the disk still says 13: nothing goes in

    def test_a_late_refusal_names_only_what_really_went(self) -> None:
        script = (
            'KIT=/k PREV_CACHE=1 N= D=; bad(){ echo "$2"; }; room_ok(){ false; }; json_word(){ echo 9.0; }\n'
            "prune_shared_caches(){ GONE=$WENT; }; room_after(){ echo room; }\n"
            + function("room_from_prev")
            + "GONE=before; room_from_prev\n"
        )
        cache = "; only the shared cache of the kit before it went"
        for went, words in (("", ""), ("1", cache)):
            done = bash(f"WENT={went}\n{script}")
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn(f"Your kit is as it was{words}.\n", done.stdout)
        refused = self.room([self.disk(9), self.disk(9)])
        self.assertIn("bad disk", refused)
        self.assertNotIn("caches /kit.tar --active-only", refused)

    def test_a_short_update_never_takes_the_kit_before(self) -> None:
        said = self.room([self.disk(13), self.disk(13)])
        self.assertIn("retired 1 new\n", said)  # 1: the previous kit stays
        self.assertNotIn("retired 0", said)

    def test_nothing_goes_when_another_check_refused_already(self) -> None:
        said = self.room([self.disk(13), self.disk(40)], prev=3.3, fail=1)
        self.assertNotIn("retired ", said)
        self.assertNotIn("caches /kit.tar", said)
        self.assertIn("bad disk This update needs", said)

    def test_a_reckoning_that_fails_says_so_and_the_update_goes_on(self) -> None:
        words = (
            "ok disk 13 GB free for /s (what this update needs could not be reckoned)\n"
        )
        for answers, prev in (
            ([{}], 0.0),  # at once
            ([self.disk(13), {}], 0.0),  # after the retired kits went
            ([self.disk(13), self.disk(13), {}], 3.3),  # after the previous cache went
        ):
            said = self.room(answers, prev=prev)
            self.assertIn(words, said)
            self.assertNotIn("needs about  GB", said)
            self.assertNotIn("bad ", said)
            self.assertNotIn("stopped", said)

    def test_room_that_the_disk_counts_late_is_waited_for(self) -> None:
        # MEASURED 12-23, ZFS: 0 of 419 MB at once, all of it 0.3 to 2.5 s later
        said = self.room([self.disk(13), self.disk(13), self.disk(16)], late=True)
        self.assertEqual(said.count("waits"), 1)
        self.assertIn("ok disk 16.0 GB free", said)
        self.assertNotIn("bad ", said)
        # nothing went, so there is nothing to wait for
        self.assertNotIn("waits", self.room([self.disk(13), self.disk(13)]))

    def test_that_removal_is_the_last_refusal_and_the_core_is_not_held_yet(
        self,
    ) -> None:
        call = INSTALL.index("room_from_prev || exit 1")
        self.assertEqual(
            INSTALL.count("room_from_prev"), 3
        )  # the comment, the function and this call
        standbys = 'doit "End the free warm-pool standbys" stop_free_standbys'
        self.assertLess(INSTALL.index(standbys), call)
        self.assertLess(call, INSTALL.index('doit "Hold the Frostline core'))
        self.assertLess(call, INSTALL.index("\n    stage_kit\n"))

    def test_a_way_out_before_the_switch_lets_the_core_go(self) -> None:
        # MEASURED 12-23: an install refused after the hold left the lock in /etc, so no phone started, after a reboot either
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            for kit in ("old", "new"):
                (top / "kits" / kit).mkdir(parents=True)
            lock = top / "core-switch.lock"
            script = (
                f"PREFIX={d}/active KITS={d}/kits OLD_ID=old PHASE=preflight KIT_COPY_DIR= WORK=\n"
                f'user_ctl(){{ echo "$*" > {d}/asked; }}\n'
                + function("core_let_go").replace("/etc/frostline/", f"{d}/")
                + function("on_exit")
                + "trap on_exit EXIT\nexit 7\n"
            )
            for link, held, legacy, goes in (
                ("old", 1, 0, True),
                ("new", 1, 0, False),  # switched: held until an install finishes
                ("old", 0, 0, False),  # an earlier install left the hold
                ("old", 1, 1, True),  # an unversioned kit, adopted and not replaced yet
                (None, 1, 0, True),  # a first install
            ):
                (top / "active").unlink(missing_ok=True)
                if link:
                    (top / "active").symlink_to(top / "kits" / link)
                lock.touch()
                mark = top / "kits/.unfinished"
                mark.write_text("mine\n")
                asked = top / "asked"
                asked.write_text("")
                was = f"{d}/active" if legacy else f"{d}/kits/old" if link else ""
                done = bash(f"CORE_HELD={held} LEGACY={legacy} old_kit={was}\n{script}")
                self.assertEqual(done.returncode, 7, done.stderr)
                case = (link, held, legacy, done.stdout, done.stderr)
                self.assertEqual(lock.exists(), not goes, case)
                started = asked.read_text() == "start frostline-core.socket\n"
                self.assertEqual(started, goes, case)
                # the mark of this install goes with it, and one that was there before is there again
                self.assertEqual(mark.exists(), not goes, case)
                if goes:
                    lock.touch()
                    head = f"CORE_HELD={held} LEGACY={legacy} old_kit={was} MARK_BEFORE=earlier\n"
                    bash(head + script)
                    self.assertEqual(mark.read_text(), "earlier\n", case)
                    # that cannot be written, as on a full disk: the core comes back all the same
                    mark.unlink()
                    mark.mkdir()
                    lock.touch()
                    asked.write_text("")
                    self.assertEqual(bash(head + script).returncode, 7, case)
                    self.assertFalse(lock.exists(), case)
                    self.assertEqual(asked.read_text(), "start frostline-core.socket\n")
                    mark.rmdir()
        # it counts from the hold until the units of the new kit are in
        held_at = INSTALL.index('CORE_HELD=1; fi\ndoit "Hold the Frostline core')
        self.assertIn(
            "[ ! -e /etc/frostline/core-switch.lock ]",
            INSTALL[INSTALL.rindex("\n", 0, held_at) : held_at],
        )
        self.assertLess(
            INSTALL.index('doit "Frostline core service'),
            INSTALL.index("\nCORE_HELD=0\n"),
        )

    def test_the_command_the_updater_and_the_units_reach_the_disk_too(self) -> None:
        # an updater that is empty after a power cut says nothing and ends 0
        flush = INSTALL.index('doit "All of it on the disk" sync -f -- /etc ')
        for written in (
            'doit "The frostline command"',
            'doit "The frostline update command"',
            'doit "Frostline core service',
        ):
            self.assertLess(INSTALL.index(written), flush)
        self.assertIn('sync -- "$t" && mv -f -- "$t" "$WRAP"', INSTALL)
        self.assertIn(
            "sync .frostline_update.new && mv -f .frostline_update.new frostline_update.py",
            INSTALL,
        )

    def test_a_check_removes_nothing(self) -> None:
        said = self.room([self.disk(13)], mode="check")
        self.assertNotIn("retired ", said)
        self.assertNotIn("caches ", said.replace("old shared caches", ""))
        self.assertIn("bad disk This update needs", said)

    def test_no_lack_of_room_refuses_a_rollback(self) -> None:
        start = INSTALL.index('need_gb=0 why_gb=""')
        block = INSTALL[start : INSTALL.index("\nelif [ ", start)] + "\nfi\n"
        done = bash(
            "runtime_here(){ return 0; }; ok(){ echo ok; }; update_room(){ echo asked; }; kit_room(){ :; }; json_word(){ :; }\n"
            f"STATE=/s KIT=/bin/true KIT_DIR=1 free_gb=2\n{block}"
        )
        self.assertEqual(done.stdout, "ok\n", done.stderr)
        # and the cache of the kit it leaves goes when that lets a phone start
        line = (
            'prune_shared_caches "$SELF_KIT" --active-only --want-free "$LAUNCH_BYTES"'
        )
        self.assertIn(
            'if [ "$KIT_DIR" = 1 ] && [ -n "${LAUNCH_BYTES:-}" ]; then ' + line, INSTALL
        )
        self.assertLess(INSTALL.index(line), INSTALL.index('log "RUN frostline setup"'))

    def test_a_failed_self_test_is_said_in_words_and_ends_with_the_way_back(
        self,
    ) -> None:
        disk = {
            "name": "disk floor",
            "saw": "9 GB free; launches refuse below 10 GB",
            "status": "fail",
            "fix": "frostline gc --yes --free-to 12",
        }
        kit = {
            "name": "kit",
            "saw": "3 files differ",
            "status": "fail",
            "fix": "reinstall the kit",
        }
        arch = {"name": "arch", "saw": "aarch64", "status": "ok"}
        answer: dict[str, Any] = {"message": "a", "checks": [arch, kit, disk]}
        with tempfile.TemporaryDirectory() as d:
            Path(d, "prev/stack/tools").mkdir(parents=True)
            Path(d, "prev/stack/tools/frostline_nsd.py").touch()
            Path(d, "answer").write_text(json.dumps(answer) + "\n")
            full = {**answer, "checks": [arch, disk]}
            Path(d, "full").write_text(json.dumps(full) + "\n")
            quoted = re.search(r"^SELFTEST_PY='.*?^'\n", INSTALL, re.S | re.M)
            assert quoted is not None
            head = (
                f"PHASE=apply VERBOSE=0 LOG={d}/log G= R= D= N= B= OKM=ok BADM=x WORK={d} KITS={d} WRAP=w OLD_LAYOUT=0\n"
                f"as_account(){{ cat {d}/answer; return 1; }}; log(){{ :; }}; tick_start(){{ :; }}; tick_stop(){{ :; }}; exec {{LOGFD}}>>{d}/log\n"
                + quoted.group(0)
                + "".join(map(function, ("selftest", "selftest_end", "doit")))
            )
            step = (
                head + f'(DOIT_SAID="{d}/selftest" doit "Self-test" selftest) || true\n'
            )
            forward = bash(step + "selftest_end\n")
            back = bash(step + "KIT_DIR=1; selftest_end\n")
            room = bash(step.replace("/answer;", "/full;") + "selftest_end\n")
        self.assertEqual(forward.returncode, 0, forward.stderr)
        lines = forward.stdout.strip().splitlines()
        self.assertEqual(lines[-1].split(None, 2)[2], "frostline update --rollback")
        self.assertIn("reinstall the kit", lines[-2])
        self.assertIn("kit: 3 files differ", lines[-3])
        # a disk that is too full is no fault of the kit, and the kit before would not start a phone either
        said = room.stdout.strip().splitlines()
        self.assertEqual(
            said[-1].split(None, 1), ["Next:", "frostline gc --yes --free-to 12"]
        )
        self.assertIn(
            "no phone starts until the disk has room: 9 GB free; launches refuse below 10 GB",
            said[-2],
        )
        self.assertNotIn("--rollback", room.stdout)
        for said in (forward.stdout, back.stdout):
            self.assertNotIn("{", said)
        self.assertNotIn(
            "--rollback", back.stdout
        )  # the kit before a rollback is the one just left

    def test_an_update_whose_own_first_start_failed_is_a_failed_self_test(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "stack").mkdir()
            Path(d, "stack/KIT-FILES.json").write_text('{"content_sha256": "new"}')
            script = (
                f"FIRST_START_PY='\n{snippet('FIRST_START_PY')}'\nWORK={d} STATE={d} PREFIX={d} WRAP=w\n"
                'as_account(){ if [ "$1" = w ]; then echo "{}"; else "$@"; fi; }\n'
                "R= N= B= D= BADM=x OLD_LAYOUT=0 KIT_DIR=0\n"
                + first_start()
                + function("selftest")
                + function("selftest_end")
                + "selftest && echo passed || selftest_end\n"
            )
            Path(d, "kits/prev/stack").mkdir(parents=True)
            Path(d, "kits/prev/stack/KIT-FILES.json").touch()
            Path(d, "kits/prev/stack/tools").mkdir()
            Path(d, "kits/prev/stack/tools/frostline_nsd.py").touch()
            for kit, kits, prewarm, passed in (
                ("new", "kits", 1, False),  # installed over another, or once more
                ("new", "none", 1, True),  # a first install has no kit to go back to
                ("new", "kits", 0, True),  # this install made no first start
                ("old", "kits", 1, True),  # a rollback from the kit that failed
                (None, "kits", 1, True),
            ):
                for slow, what in (
                    (False, "its self-test failed"),
                    (True, "no phone has started on it yet"),
                ):
                    noted = {"kit": kit, "why": "its unit\n stopped"}
                    Path(d, "prewarm-core.json").write_text(
                        json.dumps(
                            {
                                "kits": ["old"],
                                "failed": {**noted, "slow": slow} if kit else None,
                            }
                        )
                    )
                    done = bash(
                        f"UPGRADE=0 KITS={d}/{kits} PREWARM={prewarm}\n{script}"
                    )
                    self.assertEqual(
                        done.stdout.endswith("passed\n"), passed, (kit, done)
                    )
                    if not passed:
                        self.assertEqual(
                            [line.split() for line in done.stdout.splitlines()[-3:]],
                            [
                                f"x The kit is in, but {what}: its unit stopped".split(),
                                "Next: frostline up settings (it says what stops it)".split(),
                                "Go back: frostline update --rollback".split(),
                            ],
                        )

    def test_only_a_first_start_that_worked_proves_the_kit(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "stack").mkdir()
            Path(d, "stack/KIT-FILES.json").write_text('{"content_sha256": "new"}')
            script = (
                f"FIRST_START_PY='\n{snippet('FIRST_START_PY')}'\nSTATE={d} PREFIX={d}\n"
                'as_account(){ "$@"; }\n'
                + first_start()
                + 'echo "worked: $(first_start worked)"\n'
            )
            for noted, worked in (
                ('{"kits": ["new", "old"]}', "yes"),
                ('{"kits": ["old"]}', ""),  # none made, no place, or out of time
                ('{"core_sha256": "c"}', ""),  # by a kit that kept no list
                ("{", ""),
                (None, ""),
            ):
                Path(d, "prewarm-core.json").unlink(missing_ok=True)
                if noted:
                    Path(d, "prewarm-core.json").write_text(noted)
                self.assertEqual(bash(script).stdout, f"worked: {worked}\n", noted)

    def test_an_install_that_only_adds_something_keeps_the_way_back(self) -> None:
        start = INSTALL.index("  keep=$(( KEEP_PREV ||")
        lines = INSTALL[start : INSTALL.index('  prune_retired_kits "$keep"', start)]
        for asked, resume, worked, keep in (
            (0, 0, "yes", "0"),  # a new kit, and a phone started on it
            (0, 0, "", "1"),
            (1, 0, "yes", "1"),  # frostline update
            (0, 1, "yes", "1"),  # the same kit again, as with --xctest-platform
        ):
            script = f"KEEP_PREV={asked} RESUME={resume}\nfirst_start() {{ echo '{worked}'; }}\n{lines}echo $keep\n"
            with self.subTest(asked=asked, resume=resume, worked=worked):
                self.assertEqual(bash(script).stdout.strip(), keep)

    def test_a_floor_set_on_the_core_is_everyones(self) -> None:
        # MEASURED 12-23: with 1 GB set on the core's unit, gc (which runs beside the core) and the installer still asked for 10
        cfg = SimpleNamespace(installed=True, state="/nonexistent")
        shown = subprocess.CompletedProcess(
            [], 0, "A=b FROSTLINE_MIN_FREE_GB=1.5 C=d\n"
        )
        for step, floor in ((None, 1.5), ("1", FC.LAUNCH_FLOOR_GB)):
            env = {
                "FROSTLINE_MIN_FREE_GB": "",
                "FROSTLINE_CORE_NONDUMPABLE": step or "",
            }
            FC.core_floor.cache_clear()
            self.addCleanup(FC.core_floor.cache_clear)
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(FC.subprocess, "run", return_value=shown),
            ):
                self.assertEqual(FC.min_free_gb(cfg), floor)
        script = (
            "KIT_COPY_DIR= FLOOR_SAID= FLOOR_BAD= PREFIX=/none WRAP=false STATE=/tmp ROOM_PY=\n"
            'as_owner(){ case "$*" in (*frostline-core.service*) echo "A=b FROSTLINE_MIN_FREE_GB=1.5 C=d" ;; esac; }\n'
            + function("json_word")
            + function("kit_number")
            + function("ask_floor")
            + function("kit_room")
        )
        done = bash(f'{script}kit_room /none || true; echo "$FLOOR_SAID"')
        self.assertEqual(done.stdout.strip(), "1.5", done.stderr)
        for said, floor, bad in (
            ("0", "0", ""),
            ("ten", "", "ten"),
            ("1e3", "", "1e3"),
        ):
            ask = script.replace("FREE_GB=1.5", f"FREE_GB={said}")
            done = bash(f'{ask}ask_floor; echo "$FLOOR_SAID/$FLOOR_BAD"')
            self.assertEqual(done.stdout.strip(), f"{floor}/{bad}", done.stderr)

    def test_no_floor_at_all_is_a_floor_and_words_are_none(self) -> None:
        cfg = SimpleNamespace(installed=True, state="/nonexistent")
        self.addCleanup(FC.floor_number.cache_clear)
        for said, floor in (
            ("0", 0),
            ("0.5", 0.5),
            ("ten", 10),
            ("-3", 10),
            ("nan", 10),
        ):
            FC.floor_number.cache_clear()
            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"FROSTLINE_MIN_FREE_GB": said}),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(
                    [FC.min_free_gb(cfg)] * 2, [floor, FC.min_free_gb(cfg)]
                )
            told = "is no number of GB" in err.getvalue()
            self.assertEqual(told, said in ("ten", "-3", "nan"), said)


class CacheRoom(unittest.TestCase):
    def test_no_cache_is_made_that_shuts_the_launches_out(self) -> None:
        def why(free: float) -> str | None:
            blocks = os.statvfs_result((1, 1, 0, 0, int(free * GB), 0, 0, 0, 0, 0))
            with mock.patch.object(BB.os, "statvfs", return_value=blocks):
                return BB.no_room(Path("/x"), 10)

        self.assertIsNone(why(15.7))
        said = why(14.3)  # MEASURED 12-23: the finished cache fits, its build does not
        assert said is not None
        self.assertTrue(said.startswith(BB.NO_ROOM))
        self.assertIn("its build takes 5.6 GB, 14.3 GB are free", said)
        self.assertEqual(BB.make_room(10).said()["next"], "frostline gc --free-to 16")
        runtime = TOOLS.parents[2] / "runtime/ui-runtime-inputs/dyld_store_carry.py"
        self.assertIn(f"NO_ROOM = '{BB.NO_ROOM}'", runtime.read_text())


class CacheRoomElsewhere(unittest.TestCase):
    def test_the_disk_that_the_cache_lies_on_is_asked(self) -> None:
        """canon/docs/DEV-BOX.md, "A container": protected/dyld on a tmpfs, the rest of the state on the disk"""
        with tempfile.TemporaryDirectory() as d:
            protected = Path(d)
            free = {protected: 14.5, protected / "dyld": 16.2}

            def statvfs(path: Path) -> os.statvfs_result:
                return os.statvfs_result(
                    (1, 1, 0, 0, int(free[Path(path)] * GB), 0, 0, 0, 0, 0)
                )

            with mock.patch.object(BB.os, "statvfs", side_effect=statvfs):
                self.assertIn("14.5 GB are free", BB.no_room(protected, 10) or "")
                (protected / "dyld").mkdir()
                self.assertIsNone(BB.no_room(protected, 10))
                free[protected], free[protected / "dyld"] = 100, 12
                self.assertIn("12.0 GB are free", BB.no_room(protected, 10) or "")


class WayOut(unittest.TestCase):
    """what a refused launch says on a full disk"""

    def say(
        self, unused: float, before: float, records: float, free: float = 9
    ) -> tuple[str, Any]:
        def ask(_dry: bool, active_only: bool = False) -> dict[str, object]:
            return {"ok": True, "count": 1, "gb": before if active_only else unused}

        plan = {"remove": [{"bytes": records * GB}] if records else []}
        with (
            mock.patch.object(S, "ask_to_prune", ask),
            mock.patch.object(GC, "plan", return_value=plan),
        ):
            return GC.way_out(True, free, 10, "/r", "/l", [], set())

    def test_it_names_what_can_go_largest_first_and_the_command(self) -> None:
        why, way = self.say(0, 3.3, 5)
        self.assertEqual(
            why,
            "Can go: 5.0 GB 1 run and launch records of ended sessions, 3.3 GB the shared cache of the kit before this one.",
        )
        self.assertEqual(way.said()["next"], "frostline gc --free-to 12")
        self.assertIn(
            "its last line is the command that deletes it", way.said()["hint"]
        )

    def test_the_kit_befores_cache_is_named_only_when_the_unused_ones_do_not_do(
        self,
    ) -> None:
        self.assertIn("4.0 GB shared caches no kit uses", self.say(4, 7.3, 0)[0])

    def test_it_says_when_that_is_not_enough_or_nothing(self) -> None:
        self.assertIn("8.0 GB less than a launch wants", self.say(1, 1, 0, free=3)[0])
        self.assertEqual(
            self.say(0, 0, 0)[1].said(),
            {"hint": "free 3.0 GB, then type the same line again"},
        )


class UpdaterWords(unittest.TestCase):
    """on a terminal an answer is words; a script, a pipe and --json get the JSON object"""

    def answer(
        self, out: dict[str, Any] | Exception, *argv: str, tty: bool = True, **env: str
    ) -> tuple[str, str]:
        said, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(U, "installed_home", return_value=Path("/opt/frostline")),
            mock.patch.object(U.os, "geteuid", return_value=1000),
            mock.patch.object(
                U, "installed_update", side_effect=lambda *_: self.result(out)
            ),
            mock.patch.dict(os.environ, {"FROSTLINE_OUTPUT": "", **env}),
            mock.patch.object(said, "isatty", return_value=tty),
            contextlib.redirect_stdout(said),
            contextlib.redirect_stderr(err),
        ):
            U.main(list(argv))
        return said.getvalue(), err.getvalue()

    @staticmethod
    def result(out: dict[str, Any] | Exception) -> dict[str, Any]:
        if isinstance(out, Exception):
            raise out
        return out

    back = {
        "ok": True,
        "cmd": "rollback",
        "from": "new",
        "to": "canon4.38.48",
        "seconds": 26.7,
    }

    def test_words_on_a_terminal_only(self) -> None:
        self.assertEqual(
            self.answer(self.back)[0], "Went back to canon4.38.48 in 27 s.\n"
        )
        for argv, tty, env in (
            (("--json",), True, {}),
            ((), False, {}),
            ((), True, {"FROSTLINE_OUTPUT": "json"}),
        ):
            said = self.answer(self.back, *argv, tty=tty, **env)[0]
            self.assertEqual(json.loads(said)["to"], "canon4.38.48")

    def test_no_answer_of_the_installed_route_is_json_on_a_terminal(self) -> None:
        for out in (
            {
                "ok": True,
                "cmd": "update",
                "from": "a",
                "to": "b",
                "seconds": 91.0,
                "next": "frostline up NAME",
            },
            {"ok": True, "cmd": "update", "to": "b", "unchanged": True},
            {
                "ok": True,
                "cmd": "list",
                "active": "/opt/frostline",
                "active_kit": "b",
                "prev_kit": "a",
            },
            U.UpdateError("a device is up"),
        ):
            said, err = self.answer(out)
            self.assertNotIn("{", said + err)
            self.assertTrue(said + err)

    def test_nothing_goes_under_an_installer_that_said_the_way_back(self) -> None:
        said = U.UpdateError(
            "the kit installer failed", next="frostline update --rollback", said=True
        )
        self.assertEqual(self.answer(said), ("", ""))
        self.assertEqual(
            json.loads(self.answer(said, tty=False)[0])["next"],
            "frostline update --rollback",
        )

    def test_an_agent_gets_the_installers_last_refusal_and_its_step(self) -> None:
        heard = [
            "  ✓ memory    16 GiB",
            "  ✗ disk      This update needs about 15 GB free and there are 13. Nothing was changed.",
            "",
            "    Next: frostline gc --dry-run --free-to 15",
            "      x a package manager's line",
            "x another",
            "      Next: its advice",
        ]
        self.assertEqual(
            U.installer_said(heard),
            (
                "disk This update needs about 15 GB free and there are 13. Nothing was changed.",
                "frostline gc --dry-run --free-to 15",
            ),
        )
        self.assertEqual(U.installer_said(["all good"]), ("", ""))

    def test_the_installers_lines_are_passed_on_and_heard(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sudo = Path(d, "sudo")
            sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
            sudo.chmod(0o755)
            err = io.StringIO()
            heard: list[str] = []
            with (
                mock.patch.object(U, "SUDO", str(sudo)),
                contextlib.redirect_stderr(err),
            ):
                said = "echo one; echo two >&2; echo three >> /dev/stderr; echo four; exit 4"
                rc = U._root(["sh", "-c", said], False, heard)
                with mock.patch.object(U.os, "memfd_create", side_effect=OSError):
                    self.assertEqual(U._root(["echo", "five"], False, heard), 0)
        lines = ["one", "two", "three", "four", "five"]
        self.assertEqual((rc, heard, err.getvalue().split()), (4, lines, lines))

    def test_an_updater_that_is_killed_leaves_the_installer_running(self) -> None:
        # MEASURED 12-23: the installer wrote into the updater's pipe and stopped at its next line, half-way through a switch
        steps = 'for i in 1 2 3 4 5 6; do echo step $i; echo $i >> "$0"; sleep 0.1; done; echo done >> "$0"'
        with tempfile.TemporaryDirectory() as d:
            sudo, log = Path(d, "sudo"), Path(d, "log")
            sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
            sudo.chmod(0o755)
            run = (
                f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import frostline_update as U; "
                f"U.SUDO = {str(sudo)!r}; U._root(['sh', '-c', {steps!r}, {str(log)!r}], False, [])"
            )
            updater = subprocess.Popen(
                [sys.executable, "-B", "-c", run],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            until = time.monotonic() + 30
            while not log.exists() and time.monotonic() < until:
                time.sleep(0.02)
            updater.kill()
            updater.communicate()
            self.assertNotIn("done", log.read_text())
            while "done" not in log.read_text() and time.monotonic() < until:
                time.sleep(0.05)
            self.assertIn("done", log.read_text())


if __name__ == "__main__":
    unittest.main()
