"""An update asks for the room it needs until its first phone is up, before it changes anything; a machine that is short says what can
go; and an install whose self-test failed ends with the way back as its last line. MEASURED 12-23: with 13 GB free the new kit went in,
took the old kit's shared cache over, left 8.5 GB, and every launch was refused from then on, the way back too.
Run: PYTHONPATH=.:tests python3 -m unittest tests.test_update_room (from canon/stack/tools)"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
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
    ) -> dict[str, Any]:
        numbers = ["300000000", said, was, new, str(BB.CACHE_BYTES), str(copies)]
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
            r["need_bytes"], r["launch_bytes"] + 300_000_000 + BB.CACHE_BYTES
        )
        self.assertEqual(r["ok"], r["free_bytes"] >= r["need_bytes"])

    def test_the_updates_own_copies_are_said_not_asked_twice(self) -> None:
        one, three = self.ask(), self.ask(copies=3)
        self.assertEqual(one["need_bytes"], three["need_bytes"])
        self.assertAlmostEqual(
            float(three["need"]) - float(one["need"]), 0.9, delta=0.11
        )
        self.assertEqual((one["want"], three["want"]), (15, 15))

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
        self.assertEqual(self.ask()["need_bytes"], full - BB.CACHE_BYTES)
        self.assertEqual(self.ask(kit="d" * 64)["need_bytes"], full)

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
                f'KIT_COPY_DIR= FLOOR_SAID=10.0 PREFIX=/none STATE={self.state}; as_owner(){{ "$@"; }}\n'
                + f"ROOM_PY='\n{snippet('ROOM_PY')}'\n"
                + function("kit_number")
                + function("kit_room")
            )
            for kit in ("kit.tar", "kit"):
                done = bash(
                    f"{script}kit_room {d}/{kit}\nkit_number {d}/{kit} frostline_bgbuild.py CACHE_BYTES\n"
                )
                answer, cache = done.stdout.splitlines()
                self.assertEqual(int(cache), BB.CACHE_BYTES, done.stderr)
                self.assertEqual(
                    json.loads(answer)["launch_bytes"], 10 * GB + 500_000_000
                )
            self.assertFalse(Path(d, "ran").exists())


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
    ) -> str:
        """update_room against a disk whose answers change with each prune; prev: what the previous kit's cache would bring"""
        with tempfile.TemporaryDirectory() as d:
            for n, answer in enumerate(answers):
                Path(d, str(n)).write_text(json.dumps(answer))
            can = {
                "count": 3,
                "would_free_gb": records + caches,
                "shared_caches": {"gb": caches},
            }
            Path(d, "gc").write_text(json.dumps(can) + "\n")
            script = (
                f"cd {d}; MODE={mode} FAIL=0 KIT_ID=new KIT=/kit.tar STATE=/s WRAP=w free_gb=13 D= N=\n"
                'ok(){ echo "ok $*"; }; warn(){ echo "warn $*"; }; bad(){ echo "bad $*"; FAIL=1; }\n'
                'prune_retired_kits(){ echo "retired $*"; }; prune_shared_caches(){ echo "caches $*"; echo 1 > next; }\n'
                f'run_cache_prune(){{ echo \'{{"count": 1, "gb": {prev}}}\'; echo "$*" >> asked; }}\n'
                'kit_room(){ cat "$(cat next 2>/dev/null || echo 0)"; }; as_owner(){ cat gc; }\n'
                + "".join(
                    line
                    for line in INSTALL.splitlines(True)
                    if line.startswith(("json_word()", "room_ok()"))
                )
                + f"CAN_GO_PY='\n{snippet('CAN_GO_PY')}'\n"
                + function("update_room")
                + function("room_from_prev")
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
        self.assertIn("next: frostline gc --yes --free-to 15,", said)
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
        refused = self.room([self.disk(9), self.disk(9)])
        self.assertIn("bad disk", refused)
        self.assertNotIn("caches /kit.tar --active-only", refused)

    def test_that_removal_is_the_last_thing_before_the_kit_goes_in(self) -> None:
        call = INSTALL.index("    room_from_prev || exit 1\n    stage_kit\n")
        self.assertEqual(
            INSTALL.count("room_from_prev"), 3
        )  # the comment, the function and this call
        for refusal in (
            'doit "End the free warm-pool standbys" stop_free_standbys',
            'doit "Hold the Frostline core for the switch"',
        ):
            self.assertLess(INSTALL.index(refusal), call)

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
        answer = {
            "message": "a",
            "checks": [
                {"name": "arch", "saw": "aarch64", "status": "ok"},
                {
                    "name": "disk floor",
                    "saw": "9 GB free",
                    "status": "fail",
                    "fix": "frostline gc --yes --free-to 12",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            Path(d, "prev/stack/tools").mkdir(parents=True)
            Path(d, "prev/stack/tools/frostline_nsd.py").touch()
            Path(d, "answer").write_text(json.dumps(answer) + "\n")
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
        self.assertEqual(forward.returncode, 0, forward.stderr)
        lines = forward.stdout.strip().splitlines()
        self.assertEqual(lines[-1].split(None, 2)[2], "frostline update --rollback")
        self.assertIn("frostline gc --yes --free-to 12", lines[-2])
        self.assertIn("disk floor: 9 GB free", lines[-3])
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
                + function("selftest")
                + "selftest && echo passed || cat $WORK/selftest $WORK/selftest.fix\n"
            )
            for kit, upgrade, passed in (
                ("new", 1, False),
                ("new", 0, True),  # a first install has no kit to go back to
                ("old", 1, True),  # a rollback from the kit that failed
                (None, 1, True),
            ):
                noted = {"kit": kit, "why": "its unit\n stopped"} if kit else None
                Path(d, "prewarm-core.json").write_text(
                    json.dumps({"kits": ["old"], "failed": noted})
                )
                done = bash(f"UPGRADE={upgrade}\n{script}")
                self.assertEqual(done.stdout.endswith("passed\n"), passed, (kit, done))
                if not passed:
                    self.assertIn(
                        "did not reach the home screen: its unit stopped\nfrostline up settings",
                        done.stdout,
                    )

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
            "KIT_COPY_DIR= FLOOR_SAID= PREFIX=/none WRAP=false STATE=/tmp ROOM_PY=\n"
            'as_owner(){ case "$*" in (*frostline-core.service*) echo "A=b FROSTLINE_MIN_FREE_GB=1.5 C=d" ;; esac; }\n'
            + function("json_word")
            + function("kit_number")
            + function("kit_room")
        )
        done = bash(f'{script}kit_room /none || true; echo "$FLOOR_SAID"')
        self.assertEqual(done.stdout.strip(), "1.5", done.stderr)


class CacheRoom(unittest.TestCase):
    def test_no_cache_is_made_that_shuts_the_launches_out(self) -> None:
        def why(free: float) -> str | None:
            blocks = os.statvfs_result((1, 1, 0, 0, int(free * GB), 0, 0, 0, 0, 0))
            with mock.patch.object(BB.os, "statvfs", return_value=blocks):
                return BB.no_room(Path("/x"), 10)

        self.assertIsNone(why(13.4))
        said = why(13.2)
        assert said is not None
        self.assertTrue(said.startswith(BB.NO_ROOM))
        self.assertIn("13.2 GB are free", said)
        self.assertIn("frostline gc --yes --free-to 14", BB.make_room(10))
        runtime = TOOLS.parents[2] / "runtime/ui-runtime-inputs/dyld_store_carry.py"
        self.assertIn(f"NO_ROOM = '{BB.NO_ROOM}'", runtime.read_text())


class WayOut(unittest.TestCase):
    """what a refused launch says on a full disk"""

    def say(
        self, unused: float, before: float, records: float, free: float = 9
    ) -> tuple[str, str]:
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
        self.assertTrue(way.startswith("frostline gc --yes --free-to 12 "), way)

    def test_the_kit_befores_cache_is_named_only_when_the_unused_ones_do_not_do(
        self,
    ) -> None:
        self.assertIn("4.0 GB shared caches no kit uses", self.say(4, 7.3, 0)[0])

    def test_it_says_when_that_is_not_enough_or_nothing(self) -> None:
        self.assertIn("8.0 GB less than a launch wants", self.say(1, 1, 0, free=3)[0])
        self.assertEqual(self.say(0, 0, 0)[1], "free 3.0 GB, then retry")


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
            "    Next: frostline gc --yes --free-to 15",
            "      x a package manager's line",
            "x another",
            "      Next: its advice",
        ]
        self.assertEqual(
            U.installer_said(heard),
            (
                "disk This update needs about 15 GB free and there are 13. Nothing was changed.",
                "frostline gc --yes --free-to 15",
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
                rc = U._root(
                    ["sh", "-c", "echo one; echo two >&2; exit 4"], False, heard
                )
        self.assertEqual((rc, heard, err.getvalue()), (4, ["one", "two"], "one\ntwo\n"))


if __name__ == "__main__":
    unittest.main()
