"""An update asks for the room it needs until its first phone is up, before it changes anything; a machine that is short says what can
go; and an install whose self-test failed ends with the way back as its last line. MEASURED 12-23: with 13 GB free the new kit went in,
took the old kit's shared cache over, left 8.5 GB, and every launch was refused from then on, the way back too.
Run: PYTHONPATH=.:tests python3 -m unittest tests.test_update_room (from canon/stack/tools)"""

import argparse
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
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_bgbuild as BB  # noqa: E402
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


class Room(unittest.TestCase):
    """frostline_store.py room: the one number"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(os.path.realpath(tmp.name))
        (self.d / "state/protected/dyld").mkdir(parents=True)
        self.archive = self.d / "kit.tar"
        with self.archive.open("wb") as f:
            f.truncate(300_000_000)

    def ask(self, free: int, env: str = "", **more: Any) -> dict[str, Any]:
        args = argparse.Namespace(
            store=str(self.d / "store"),
            state=str(self.d / "state"),
            account="me",
            archive=str(self.archive),
            manifest=None,
        )
        vars(args).update(more)
        said = io.StringIO()
        with (
            mock.patch.object(S.pwd, "getpwnam", return_value=mock.Mock(pw_uid=1)),
            mock.patch.object(S, "free_bytes", return_value=free),
            mock.patch.dict(os.environ, {"FROSTLINE_MIN_FREE_GB": env}),
            contextlib.redirect_stdout(said),
        ):
            self.assertEqual(S.room(args), 0)
        return json.loads(said.getvalue())

    def test_it_is_the_launch_floor_the_kit_and_a_cache(self) -> None:
        r = self.ask(13 * GB)
        self.assertEqual(
            r["need_bytes"],
            10 * GB + 600_000_000 + BB.CACHE_BYTES + S.ROOM_SLACK_BYTES,
        )
        self.assertEqual((r["ok"], r["need_gb"], r["free_gb"]), (False, 15, 13))
        self.assertTrue(self.ask(15 * GB)["ok"])

    def test_it_follows_the_floor_launches_use(self) -> None:
        self.assertEqual(self.ask(GB, env="4")["floor_gb"], 4)

    def test_a_cache_this_kit_admitted_needs_no_room_again(self) -> None:
        import hashlib

        key = "a" * 64
        manifest = self.d / "KIT-MANIFEST.sha256"
        manifest.write_text("this kit\n")
        dyld = self.d / "state/protected/dyld"
        (dyld / key).mkdir()
        (dyld / key / "dyld_sim_shared_cache_arm64").write_bytes(b"x")
        kit = "manifest:" + hashlib.sha256(b"this kit\n").hexdigest()
        with mock.patch.object(S, "admissions", return_value={kit: {"key": key}}):
            with mock.patch.object(
                S, "open_chain", side_effect=lambda *_: os.open(dyld, os.O_RDONLY)
            ):
                here = self.ask(12 * GB, manifest=str(manifest))
                manifest.write_text("another kit\n")
                other = self.ask(12 * GB, manifest=str(manifest))
        self.assertEqual((here["cache_bytes"], here["ok"]), (0, True))
        self.assertEqual((other["cache_bytes"], other["ok"]), (BB.CACHE_BYTES, False))


class WantFree(unittest.TestCase):
    """prune --want-free: a cache goes only when that brings the disk to what is wanted"""

    def prune(self, free: float, want: str) -> list[bool]:
        runs: list[bool] = []

        def published(*a: object) -> dict[str, object]:
            runs.append(bool(a[5]))
            return {"ok": True, "count": 1, "gb": 3.3, "accounts": []}

        with (
            mock.patch.object(S, "require_root"),
            mock.patch.object(S, "prune_published", published),
            mock.patch.object(S, "free_bytes", return_value=int(free * GB)),
            mock.patch.dict(os.environ, {"FROSTLINE_MIN_FREE_GB": "10"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            argv = ["prune", "--prefix", "/p", "--kits", "/k", "--active-only"]
            self.assertEqual(S.main([*argv, "--want-free", want]), 0)
        return runs

    def test_it_removes_only_what_helps(self) -> None:
        self.assertEqual(self.prune(9, "launch"), [True, False])
        self.assertEqual(self.prune(11, "launch"), [True])  # room enough: asked, nothing removed
        self.assertEqual(self.prune(4, "launch"), [True])  # it would not be enough
        self.assertEqual(self.prune(12, str(15 * GB)), [True, False])


class Installer(unittest.TestCase):
    """install.sh's own part: what it asks, says and removes"""

    def room(self, answers: list[dict[str, Any]], records: float = 0, caches: float = 0, mode: str = "install") -> str:
        with tempfile.TemporaryDirectory() as d:
            for n, answer in enumerate(answers):
                Path(d, str(n)).write_text(json.dumps(answer))
            can = {"count": 3, "would_free_gb": records + caches, "shared_caches": {"gb": caches}}
            Path(d, "gc").write_text(json.dumps(can) + "\n")
            words = re.search(r"^CAN_GO_PY='.*?^'\n", INSTALL, re.S | re.M)
            assert words is not None
            script = (
                f"cd {d}; n=0; MODE={mode} FAIL=0 KIT_ID=new STATE=/s WRAP=w free_gb=13\n"
                'ok(){ echo "ok $*"; }; warn(){ echo "warn $*"; }; bad(){ echo "bad $*"; FAIL=1; }\n'
                'prune_retired_kits(){ echo "retired $*"; }; prune_shared_caches(){ echo "caches $*"; echo 1 > next; }\n'
                'kit_room(){ cat "$(cat next 2>/dev/null || echo 0)"; }; as_account(){ cat gc; }\n'
                + next(
                    line for line in INSTALL.splitlines(True) if line.startswith("json_word()")
                )
                + words.group(0)
                + function("update_room")
                + 'ROOM_NEXT="" ROOM_CAN=""; update_room /kit.tar; echo "can: $ROOM_CAN"; echo "next: $ROOM_NEXT"\n'
            )
            done = bash(script)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    short = {"ok": False, "need_gb": 15, "free_gb": 13, "need_bytes": 14_400_000_000}

    def test_enough_room_goes_on(self) -> None:
        said = self.room([dict(self.short, ok=True, free_gb=40)])
        self.assertEqual(
            said, "ok disk 40 GB free for /s (this update needs about 15)\ncan: \nnext: \n"
        )

    def test_too_little_room_is_refused_with_one_number_and_what_can_go(self) -> None:
        said = self.room([self.short, self.short], records=1.1, caches=3.3)
        self.assertIn(
            "bad disk This update needs about 15 GB free and there are 13. Nothing was changed.",
            said,
        )
        self.assertIn("next: frostline gc --yes --free-to 15,", said)
        self.assertIn("can: Can go: 3.3 GB old shared caches, 1.1 GB 3 records of ended sessions.\n", said)
        self.assertIn("1.0 GB too little", self.room([self.short, self.short], records=1))

    def test_with_nothing_of_ours_to_free_it_says_how_much_is_missing(self) -> None:
        said = self.room([self.short, self.short])
        self.assertIn("next: free 2 GB on the disk that holds /s, then this update", said)
        self.assertNotIn("gc --yes", said)

    def test_the_kits_this_update_retires_make_room_first(self) -> None:
        said = self.room([self.short, dict(self.short, ok=True, free_gb=16)])
        self.assertIn("caches /kit.tar --active-only --want-free 14400000000", said)
        self.assertIn("16 GB free now", said)
        self.assertIn("ok disk 16 GB free", said)
        still = self.room([self.short, dict(self.short, free_gb=14)])
        self.assertIn("there are 14. Your kit was not changed.", still)

    def test_a_check_removes_nothing(self) -> None:
        said = self.room([self.short], mode="check")
        self.assertNotIn("retired ", said)
        self.assertNotIn("caches ", said)
        self.assertIn("bad disk This update needs", said)

    def test_the_kit_that_goes_in_says_what_it_needs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d, "kit/stack/tools/frostline_store.py")
            tool.parent.mkdir(parents=True)
            Path(d, "kit/KIT-MANIFEST.sha256").write_text("m\n")
            for text, said in (
                ("def room(): pass\nimport sys\nprint(sys.argv[1:4])\n", "['room', '--account', 'me']"),
                ("raise SystemExit(3)\n", "it does not say"),
            ):
                tool.write_text(text)
                with tarfile.open(Path(d, "kit.tar"), "w") as t:
                    t.add(Path(d, "kit"), arcname=".")
                script = function("kit_room").replace("/run/frostline-room", d + "/room")
                done = bash(
                    f'ACCOUNT=me STATE=/s\n{script}kit_room {d}/kit.tar || echo "it does not say"\n'
                )
                self.assertEqual(done.stdout.strip(), said, done.stderr)
                self.assertEqual(list(Path(d).glob("room.*")), [])

    def test_no_lack_of_room_refuses_a_rollback(self) -> None:
        start = INSTALL.index('need_gb=0 why_gb=""')
        block = INSTALL[start : INSTALL.index("\nelif [ ", start)] + "\nfi\n"
        done = bash(
            "runtime_here(){ return 0; }; ok(){ echo ok; }; update_room(){ echo asked; }\n"
            f"STATE=/s KIT=/bin/true KIT_DIR=1 free_gb=2\n{block}"
        )
        self.assertEqual(done.stdout, "ok\n", done.stderr)
        # and the cache of the kit it leaves goes when that lets a phone start
        line = 'prune_shared_caches "$SELF_KIT" --active-only --want-free launch'
        self.assertIn('if [ "$KIT_DIR" = 1 ]; then ' + line, INSTALL)
        self.assertLess(INSTALL.index(line), INSTALL.index('log "RUN frostline setup"'))

    def test_a_failed_self_test_is_said_in_words_and_ends_with_the_way_back(self) -> None:
        answer = {
            "message": "a",
            "checks": [
                {"name": "arch", "saw": "aarch64", "status": "ok"},
                {"name": "disk floor", "saw": "9 GB free", "status": "fail", "fix": "frostline gc --yes --free-to 12"},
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
            step = head + f'(DOIT_SAID="{d}/selftest" doit "Self-test" selftest) || true\n'
            forward = bash(step + "selftest_end\n")
            back = bash(step + "KIT_DIR=1; selftest_end\n")
        self.assertEqual(forward.returncode, 0, forward.stderr)
        lines = forward.stdout.strip().splitlines()
        self.assertEqual(lines[-1].split(None, 2)[2], "frostline update --rollback")
        self.assertIn("frostline gc --yes --free-to 12", lines[-2])
        self.assertIn("disk floor: 9 GB free", lines[-3])
        for said in (forward.stdout, back.stdout):
            self.assertNotIn("{", said)
        self.assertNotIn("--rollback", back.stdout)  # the kit before a rollback is the one just left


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

    def say(self, unused: float, before: float, records: float, free: float = 9) -> tuple[str, str]:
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

    def test_the_kit_befores_cache_is_named_only_when_the_unused_ones_do_not_do(self) -> None:
        self.assertIn("4.0 GB shared caches no kit uses", self.say(4, 7.3, 0)[0])

    def test_it_says_when_that_is_not_enough_or_nothing(self) -> None:
        self.assertIn("8.0 GB less than a launch wants", self.say(1, 1, 0, free=3)[0])
        self.assertEqual(self.say(0, 0, 0)[1], "free 3.0 GB, then retry")


class UpdaterWords(unittest.TestCase):
    """on a terminal an answer is words; a script, a pipe and --json get the JSON object"""

    def answer(self, out: dict[str, Any], *argv: str, tty: bool = True, **env: str) -> tuple[str, str]:
        said, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(U, "installed_home", return_value=Path("/opt/frostline")),
            mock.patch.object(U.os, "geteuid", return_value=1000),
            mock.patch.object(U, "installed_update", side_effect=lambda *_: self.result(out)),
            mock.patch.dict(os.environ, {"FROSTLINE_OUTPUT": "", **env}),
            mock.patch.object(said, "isatty", return_value=tty),
            contextlib.redirect_stdout(said),
            contextlib.redirect_stderr(err),
        ):
            U.main(list(argv))
        return said.getvalue(), err.getvalue()

    @staticmethod
    def result(out: Any) -> Any:
        if isinstance(out, Exception):
            raise out
        return out

    back = {"ok": True, "cmd": "rollback", "from": "new", "to": "canon4.38.48", "seconds": 26.7}

    def test_words_on_a_terminal_only(self) -> None:
        self.assertEqual(self.answer(self.back)[0], "Went back to canon4.38.48 in 27 s.\n")
        for argv, tty, env in ((("--json",), True, {}), ((), False, {}), ((), True, {"FROSTLINE_OUTPUT": "json"})):
            said = self.answer(self.back, *argv, tty=tty, **env)[0]
            self.assertEqual(json.loads(said)["to"], "canon4.38.48")

    def test_no_answer_of_the_installed_route_is_json_on_a_terminal(self) -> None:
        for out in (
            {"ok": True, "cmd": "update", "from": "a", "to": "b", "seconds": 91.0, "next": "frostline up NAME"},
            {"ok": True, "cmd": "update", "to": "b", "unchanged": True},
            {"ok": True, "cmd": "list", "active": "/opt/frostline", "active_kit": "b", "prev_kit": "a"},
            U.UpdateError("a device is up"),
        ):
            said, err = self.answer(out)
            self.assertNotIn("{", said + err)
            self.assertTrue(said + err)

    def test_nothing_goes_under_an_installer_that_said_the_way_back(self) -> None:
        said = U.UpdateError("the kit installer failed", next="frostline update --rollback", said=True)
        self.assertEqual(self.answer(said), ("", ""))
        self.assertEqual(json.loads(self.answer(said, tty=False)[0])["next"], "frostline update --rollback")

    def test_an_agent_gets_the_installers_last_refusal_and_its_step(self) -> None:
        heard = [
            "✓ memory    16 GiB",
            "✗ disk      This update needs about 15 GB free and there are 13. Nothing was changed.",
            "",
            "Next: frostline gc --yes --free-to 15",
        ]
        self.assertEqual(
            U.installer_said(heard),
            ("disk This update needs about 15 GB free and there are 13. Nothing was changed.", "frostline gc --yes --free-to 15"),
        )
        self.assertEqual(U.installer_said(["all good"]), ("", ""))

    def test_the_installers_lines_are_passed_on_and_heard(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sudo = Path(d, "sudo")
            sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
            sudo.chmod(0o755)
            err, heard = io.StringIO(), []  # type: tuple[io.StringIO, list[str]]
            with mock.patch.object(U, "SUDO", str(sudo)), contextlib.redirect_stderr(err):
                rc = U._root(["sh", "-c", "echo one; echo two >&2; exit 4"], False, heard)
        self.assertEqual((rc, heard, err.getvalue()), (4, ["one", "two"], "one\ntwo\n"))


if __name__ == "__main__":
    unittest.main()
