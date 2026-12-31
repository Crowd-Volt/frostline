"""The installer's handling of the box service (frostline-core).

It is held for the whole kit switch by a lock the units and the core honor, released
and started only on the new kit, as the installing account's own user service."""

import contextlib
import hashlib
import json
import os
import pty
import pwd
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_runs  # noqa: E402

KIT = Path(__file__).resolve().parents[2] / "kit"
GO = Path(__file__).resolve().parents[3] / "go"
LOCK = "/etc/frostline/core-switch.lock"
REMOVES_THE_MARK = '[ "$PHASE" != apply ] || rm -f -- "$KITS/.unfinished"'
INSTALL = (KIT / "install.sh").read_text()
# every bash here reads nothing of the caller's: no rc or profile file (a stdin that is a socket, as over ssh, makes
# bash read /etc/bash.bashrc, whose PS1 line fails under `bash -u`), no stdin, and no env beyond PATH (BASH_ENV, ENV)
BASH = ("bash", "--norc", "--noprofile")
CLEAN_ENV = {"PATH": os.environ["PATH"]}


def pos(text: str) -> int:
    i = INSTALL.find(text)
    if i < 0:
        raise AssertionError(f"install.sh lacks {text!r}")
    return i


class TheStateStoreIsOneWay(unittest.TestCase):
    """ROOT-RULING-engine-1130 "State: SQLite only": nothing moves owners or sessions between a kit with the state store and a
    kit without it any more, so the switch is refused in both directions before anything is touched, and a refusal leaves
    the core up (lab 5: it used to leave it held and stopped). A switch that stays on one side goes on."""

    UPGRADE = "update to alpha-4.38.8 (or newer) first: the one-time move of owner.json/session.json into the state store is gone"
    ROLLBACK = "cannot roll back below the state store (alpha-4.38.8 and newer keep owners and sessions in it)"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for kit, verbs in (
            ("store", '{"_session": {}, "_owner": {}}'),
            ("store2", '{"_session": {}}'),
            ("files", "{}"),
        ):
            (root / kit / "stack/tools").mkdir(parents=True)
            (root / kit / "stack/tools/verbs.json").write_text(verbs)
        (root / "bare").mkdir()  # no verbs.json at all: a kit from before the store

    def switch(self, old: str, new: str) -> tuple[int, str]:
        """install.sh's check, moving from the kit OLD to NEW ('' = a tarball of the installer's own kit)"""
        start = pos("refuse_store_crossing(){")
        code = INSTALL[start : INSTALL.index("\n}\n", start) + 3]
        pick = INSTALL[pos("kit_session_source(){") :].split("\n", 1)[0]
        stubs = (
            'bad(){ echo "FAIL $1 $2"; }\n'
            'rm(){ echo "rm $*"; }; systemctl(){ echo "systemctl $*"; }\n'
        )
        into = f"{self.root}/{new}" if new else ""
        script = (
            f"set -uo pipefail\n{stubs}"
            f'{pick}\n{code}\nrefuse_store_crossing {self.root}/{old} "{into}"\necho went-on\n'
        )
        run = subprocess.run(
            [*BASH, "-c", script],
            env=CLEAN_ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return run.returncode, run.stdout + run.stderr

    def refused(self, got: tuple[int, str], way: str, why: str) -> None:
        code, out = got
        self.assertEqual(code, 1, out)
        self.assertIn(f"FAIL {way} {why}\n", out)
        self.assertNotIn(
            "systemctl", out
        )  # the core is not held yet: nothing to give back
        self.assertNotIn("went-on", out)

    def went_on(self, got: tuple[int, str]) -> None:
        self.assertEqual(got, (0, "went-on\n"))

    def test_an_upgrade_from_a_kit_without_the_store_is_refused(self) -> None:
        for old in ("files", "bare"):
            for new in ("store", "store2", ""):
                with self.subTest(old=old, new=new):
                    self.refused(self.switch(old, new), "upgrade", self.UPGRADE)

    def test_a_rollback_to_a_kit_without_the_store_is_refused(self) -> None:
        for old in ("store", "store2"):
            for new in ("files", "bare"):
                with self.subTest(old=old, new=new):
                    self.refused(self.switch(old, new), "rollback", self.ROLLBACK)

    def test_a_switch_that_stays_on_one_side_of_the_store_goes_on(self) -> None:
        for old, new in (
            ("files", "files"),
            ("files", "bare"),
            ("bare", "files"),
            ("store", "store"),
            ("store", "store2"),
            ("store2", "store"),
            ("store", ""),
        ):
            with self.subTest(old=old, new=new):
                self.went_on(self.switch(old, new))

    def test_the_warm_up_record_is_read_from_the_store(self) -> None:
        start = pos("BG_SESSION_DOC_PY='") + len("BG_SESSION_DOC_PY='")
        code = INSTALL[start : INSTALL.index("\n'\n", start)]

        def doc() -> object:
            out = subprocess.run(
                [sys.executable, "-I", "-c", code, str(self.root)],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            ).stdout.strip()
            return json.loads(out) if out else None

        self.assertIsNone(doc())  # no store yet
        (self.root / "control-socket").mkdir()
        db = sqlite3.connect(self.root / "control-socket/tap-state.sqlite")
        db.execute("CREATE TABLE session_docs (device TEXT, doc TEXT)")
        db.execute(
            "INSERT INTO session_docs VALUES (?, ?)", ("bgcache", '{"id": "live"}')
        )
        db.commit()
        db.close()
        # a session.json beside it is never read
        folder = self.root / "frostline-agent/devices/bgcache"
        folder.mkdir(parents=True)
        (folder / "session.json").write_text('{"id": "in-the-file", "state": "ended"}')
        self.assertEqual(doc(), {"id": "live"})
        self.assertIn(
            'stop_old_cache_session "$RUN_STATE/frostline-agent" "$RUN_ACCOUNT" ""\n',
            INSTALL,
        )

    def test_the_order_of_the_switch(self) -> None:
        refuse = pos('refuse_store_crossing "$old_kit" "$new_kit"')
        stop = pos('doit "Stop the old kit shared-cache warm-up"')
        held = pos('doit "Hold the Frostline core for the switch"')
        # refused before anything is touched; the warm-up is stopped while the core still answers its `down`
        self.assertLess(refuse, pos('doit "Reconcile the background shared-cache job"'))
        self.assertLess(refuse, stop)
        self.assertLess(stop, held)
        # each `down` of the standbys' end makes the core start the job again, so the job is ended after them, with nothing between
        # it and the hold (12-23: the update was refused on the job it had ended 2 s earlier)
        self.assertLess(
            pos('doit "End the free warm-pool standbys" stop_free_standbys'),
            pos('doit "Reconcile the background shared-cache job"'),
        )
        self.assertEqual(INSTALL[stop:held].count("doit "), 1)
        for later in (
            'doit "Stop runtime page prefetch"',
            'doit "Stop the running Frostline (once: unversioned kit)"',
            'doit "Active kit: $PREFIX -> $KITS/$KIT_ID"',
        ):
            self.assertLess(held, pos(later), later)

    def test_nothing_of_the_one_time_move_is_left(self) -> None:
        for gone in (
            "owners_for_old_kit",
            "owners export",
            "LIVE_SESSIONS_PY",
            "session_store_crossing",
            "sessions_must_be_down",
            "check_sessions",
            "crossing=",
        ):
            self.assertNotIn(gone, INSTALL)


class SteppingDownAcrossTheArbiter(unittest.TestCase):
    """canary 12-02: the sealed 4.38.10 could not be put back under the tenancy stack. Its namespace service took the first
    socket systemd handed it, the root socket the newer installer had left enabled, and every account's call timed out."""

    USER = (
        "frostline-serve.service",
        "frostline-mcp-broker.socket",
        "frostline-mcp-broker.service",
        "frostline-forward-broker.socket",
        "frostline-forward-broker.service",
    )

    def step(self, ships: bool) -> tuple[list[str], list[str]]:
        """run the installer's function over scratch unit folders -> (the units left, the manager calls)"""
        body = INSTALL[pos("drop_units_the_kit_lacks() {") :]
        body = body[: body.index("\n}\n") + 3]
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            kit, system, user = root / "kit", root / "system", root / "user"
            for folder in (kit / "install/systemd", system, user):
                folder.mkdir(parents=True)
            units = {
                system: ("frostline-nsd-root.socket", "frostline-nsd.socket"),
                user: self.USER,
            }
            for folder, names in units.items():
                for name in names:
                    (folder / name).write_text("")
                    if ships or name == "frostline-nsd.socket":
                        (kit / "install/systemd" / name).write_text("")
            script = (
                'systemctl() { echo "systemctl $*" >> "$log"; }\n'
                'user_ctl() { echo "user $*" >> "$log"; }\n'
                + body
                + 'log=$1; drop_units_the_kit_lacks "$2" "$3" "$4"\n'
            )
            log = root / "log"
            log.write_text("")
            done = subprocess.run(
                [
                    *BASH,
                    "-euo",
                    "pipefail",
                    "-c",
                    script,
                    "-",
                    str(log),
                    str(kit),
                    str(system),
                    str(user),
                ],
                env=CLEAN_ENV,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            left = sorted(p.name for folder in (system, user) for p in folder.iterdir())
            return left, log.read_text().splitlines()

    def test_an_older_kit_gets_none_of_the_units_it_does_not_ship(self) -> None:
        left, calls = self.step(ships=False)
        self.assertEqual(left, ["frostline-nsd.socket"])
        self.assertIn("systemctl disable --now frostline-nsd-root.socket", calls)
        self.assertIn("systemctl daemon-reload", calls)
        for name in self.USER:
            self.assertIn(f"user stop {name}", calls)
            self.assertIn(f"user disable {name}", calls)

    def test_a_kit_that_ships_them_keeps_them(self) -> None:
        left, calls = self.step(ships=True)
        self.assertEqual(
            left,
            sorted((*self.USER, "frostline-nsd-root.socket", "frostline-nsd.socket")),
        )
        self.assertEqual(calls, [])

    # what systemd does with a unit that used up its starts: every start is refused until its count is cleared, and there is
    # nothing to clear on a unit that never ran
    MANAGER = (
        'user_ctl() { echo "user $*" >> "$log"; case "$*" in\n'
        '  "reset-failed "*) [ -e "$limit" ] || return 1\n'
        '    case "$* " in *" frostline-core.service "*) rm -- "$limit" ;; esac ;;\n'
        '  "start "*|"restart "*) case "$* " in *" frostline-core.service "*) [ ! -e "$limit" ] ;; esac ;;\n'
        "esac; }\n"
    )

    def units(
        self, arbiter: bool, limit_hit: bool = False
    ) -> tuple[list[str], list[str]]:
        """run install_user_units over a scratch kit -> (the user units written, the manager calls)"""
        body = INSTALL[pos("install_user_units() {") :]
        body = body[: body.index("\n}\n") + 3]
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            kit, user = root / "kit", root / "user"
            for folder in (kit / "install/systemd", user):
                folder.mkdir(parents=True)
            core = (
                "frostline-core.socket",
                "frostline-core.service",
                "frostline-gc.service",
                "frostline-gc.timer",
            )
            names = core + (
                (*self.USER, "frostline-nsd-root.socket") if arbiter else ()
            )
            for name in names:
                (kit / "install/systemd" / name).write_text("[Unit]\n")
            body = body.replace("/etc/systemd/user", str(user)).replace(
                "/etc/frostline/core-switch.lock", str(root / "lock")
            )
            script = (
                "install() { :; }\ncore_unit_left() { :; }\n"
                + self.MANAGER
                + body
                + "log=$1 PREFIX=$2 STATE=$3 limit=$3/limit USERNS_OK=1; install_user_units\n"
            )
            log = root / "log"
            log.write_text("")
            if limit_hit:
                (root / "limit").write_text("")
            done = subprocess.run(
                [
                    *BASH,
                    "-euo",
                    "pipefail",
                    "-c",
                    script,
                    "-",
                    str(log),
                    str(kit),
                    str(root),
                ],
                env=CLEAN_ENV,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            return sorted(p.name for p in user.iterdir()), log.read_text().splitlines()

    def test_a_kit_from_before_the_arbiter_installs_without_serve_and_brokers(
        self,
    ) -> None:
        # canary-lite 12-02, rollback to the sealed 4.38.10: `the kit has no unit frostline-serve.service`
        written, calls = self.units(arbiter=False)
        self.assertEqual(
            written,
            [
                "frostline-core.service",
                "frostline-core.socket",
                "frostline-gc.service",
                "frostline-gc.timer",
            ],
        )
        self.assertFalse([c for c in calls if "serve" in c or "broker" in c], calls)

    def test_an_arbiter_kit_installs_and_restarts_them(self) -> None:
        written, calls = self.units(arbiter=True)
        for name in self.USER:
            self.assertIn(name, written)
        self.assertIn(
            "user try-restart frostline-serve.service frostline-mcp-broker.service frostline-forward-broker.service",
            calls,
        )

    def test_a_core_refused_until_its_start_limit_is_started_again(self) -> None:
        # 12-23, a second account's first install: `gc` and `device list` woke its core before its view of the store was made,
        # five starts were refused, and the start at the end was refused for that count
        _, calls = self.units(arbiter=True, limit_hit=True)
        self.assertLess(
            calls.index(
                "user reset-failed frostline-core.service frostline-core.socket"
            ),
            calls.index("user start frostline-core.socket frostline-gc.timer"),
        )
        self.units(arbiter=True)  # nothing to clear: the step goes on

    def test_they_are_ended_before_the_active_kits_setup_runs(self) -> None:
        self.assertLess(
            pos('doit "Units the active kit does not ship"'),
            pos('doit "The account\'s device namespace"'),
        )


class CoreService(unittest.TestCase):
    def test_the_core_is_held_across_the_whole_kit_switch(self) -> None:
        hold = INSTALL[
            pos("CORE_HOLD_SH='") : pos('doit "Hold the Frostline core for the switch"')
        ]
        # /etc/frostline (root's: the lock and the admin's switches) exists before the lock is made
        self.assertLess(
            hold.index("install -d -o root -g root -m 0755 /etc/frostline"),
            hold.index('mv -fT "$lock.new" "$lock"'),
        )
        # the lock first, then stopped, socket included, whether it was running or not (no is-active condition)
        stop = shell_function("hold_core")
        self.assertLess(
            stop.index('sh -c "$CORE_HOLD_SH"'),
            stop.index("user_ctl stop frostline-core.socket frostline-core.service"),
        )
        self.assertNotIn("is-active", hold + stop)
        # a runtime mask in /run loses to the unit files in /etc: it is not the hold
        self.assertNotRegex(INSTALL, r"systemctl (un)?mask")
        held = pos('doit "Hold the Frostline core for the switch"')
        for later in (
            'doit "Stop the running Frostline',  # once, for an unversioned kit (root ruling 9)
            'doit "Old kit to $KITS/$OLD_ID"',
            'doit "Active kit: $PREFIX -> $KITS/$KIT_ID"',
        ):
            self.assertLess(held, pos(later), later)

    def test_the_lock_counts_only_while_its_installer_lives(self) -> None:
        # MEASURED 12-23: after `kill -9` or a power cut a plain file stayed, and no phone started, after a reboot either
        with tempfile.TemporaryDirectory() as d:
            run, lock = Path(d, "run"), Path(d, "etc/core-switch.lock")
            run.mkdir()
            unit = Path(d, "systemd-run")
            unit.write_text(  # what a unit with a RuntimeDirectory does: the folder is there as long as its process
                "#!/bin/bash\nfor a; do case $a in RuntimeDirectory=*) f=$RUN/${a#*=} ;; --pid=*) p=${a#*=} ;; ExecStopPost=*) e=${a#*=} ;; esac; done\n"
                'mkdir -- "$f"; (while kill -0 "$p" 2>/dev/null; do sleep 0.05; done; $e; rmdir -- "$f") > /dev/null 2>&1 &\n'
            )
            unit.chmod(0o755)
            code = (
                code_of("CORE_HOLD_SH")
                .replace("-o root -g root ", "")
                .replace("/etc/frostline", f"{d}/etc")
                .replace("/run/", f"{run}/")
            )
            env = {"PATH": f"{d}:{os.environ['PATH']}", "RUN": str(run)}
            old, new = Path(d, "0.2.0"), Path(d, "new")
            for kit, code_in_it in (
                (old, "import os\n"),
                (new, (KIT.parent / "tools/frostline_update.py").read_text()),
            ):
                (kit / "stack/tools").mkdir(parents=True)
                (kit / "stack/tools/frostline_update.py").write_text(code_in_it)
            mark = Path(d, ".unfinished")
            for active in (new, old):
                installer = self.enterContext(subprocess.Popen(["sleep", "60"]))
                self.addCleanup(installer.kill)
                ids = [str(os.getuid()), d, active.name, "k-to", "k-by"]
                hold = ["sh", "-c", code, "_", str(installer.pid), str(active), *ids]
                subprocess.run(hold, env=env, check=True, timeout=20)
                self.assertTrue(lock.is_symlink() and lock.exists())
                folder = lock.readlink()
                self.assertEqual(folder.name, f"frostline-switch-{installer.pid}")
                # what `doctor` and `update` read when this one is cut off, and the folder that says whether it is
                self.assertEqual(
                    json.loads(mark.read_text()),
                    {
                        "from": active.name,
                        "to": "k-to",
                        "by": "k-by",
                        "runs": str(folder),
                    },
                )
                self.assertEqual(mark.stat().st_mode & 0o777, 0o644)
                installer.kill()
                installer.wait()
                end = time.monotonic() + 20
                while folder.exists() and time.monotonic() < end:
                    time.sleep(0.02)
                self.assertFalse(lock.exists())
                # the core of a kit without this code (0.2.0) does not follow the link (Lstat), so there it goes
                self.assertEqual(lock.is_symlink(), active is new)
            # a plain file was left by an older installer: it stays, as before, and the mark is written all the same
            lock.unlink(missing_ok=True)
            lock.touch()
            mark.unlink()
            another = self.enterContext(subprocess.Popen(["sleep", "60"]))
            self.addCleanup(another.kill)
            hold[4] = str(another.pid)  # one that lives, as every installer that holds
            subprocess.run(hold, env=env, check=True, timeout=20)
            self.assertTrue(lock.is_file() and not lock.is_symlink())
            self.assertTrue(mark.is_file())

    def test_a_machine_without_frostline_gets_the_folder_of_the_mark_first(
        self,
    ) -> None:
        """MEASURED 12-25 on a machine that never had it: "cannot create /opt/frostline-kits/.unfinished.new", and no install at all"""
        with tempfile.TemporaryDirectory() as d:
            kits = Path(d, "frostline-kits")
            script = (
                f"KITS={kits} KIT_ID=b old_kit= LEGACY=0 SELF_KIT=/tmp/copy PREFIX=/p ACCOUNT_UID=1 ROOT_UID={os.getuid()} MARK_BEFORE=\n"
                "CORE_HOLD_SH='echo x > \"$4/.unfinished.new\"'\n"
                f"BEGAN_PY='{code_of('BEGAN_PY')}'\nKIT_SWITCH_PY='{code_of('KIT_SWITCH_PY')}'\n"
                "user_ctl() { :; }; core_jobs_settle() { :; }\n"
                + shell_function("hold_core")
                + "hold_core\n"
            )
            for again in (False, True):
                done = subprocess.run(
                    [*BASH, "-euo", "pipefail", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual((done.returncode, done.stderr), (0, ""), again)
                self.assertEqual(kits.stat().st_mode & 0o777, 0o755)
                self.assertTrue((kits / ".unfinished.new").is_file())
            # one that others can write to is refused, as before, and the hold does not begin
            kits.chmod(0o777)
            (kits / ".unfinished.new").unlink()
            done = subprocess.run(
                [*BASH, "-euo", "pipefail", "-c", script],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(done.returncode, 1)
            self.assertFalse((kits / ".unfinished.new").exists())

    def test_an_install_that_goes_on_keeps_where_it_began(self) -> None:
        """cut off after the switch the new kit is the active one: the same command again must not say that it began there, or
        `update --rollback` would not know the way back when that one is cut off too"""

        def began(
            before: str,
            active: str,
            to: str,
            self_kit: str = "/tmp/copy",
            legacy: str = "LEGACY=0",
        ) -> str:
            script = (
                f"KITS=/k KIT_ID={to} old_kit=/k/{active} {legacy} SELF_KIT={self_kit} PREFIX=/p ACCOUNT_UID=1 MARK_BEFORE='{before}'\n"
                "CORE_HOLD_SH='echo \"$5 $6 $7\"' KIT_SWITCH_PY= ROOT_UID=0\n"
                f"BEGAN_PY='{code_of('BEGAN_PY')}'\n"
                "user_ctl() { :; }; core_jobs_settle() { :; }\n"
                + shell_function("hold_core")
                + "hold_core\n"
            )
            done = subprocess.run(
                [*BASH, "-euo", "pipefail", "-c", script],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return done.stdout.strip()

        cut = '{"from": "a", "to": "b", "by": "b", "runs": "/run/x"}'
        self.assertEqual(began("", "a", "b"), "a b b")
        self.assertEqual(began("", "a", "b", "/k/a"), "a b a", "a rollback")
        self.assertEqual(began(cut, "b", "b"), "a b b", "it goes on")
        self.assertEqual(began(cut, "b", "b", "/k/b"), "a b b", "from its own folder")
        self.assertEqual(began(cut, "b", "c"), "b c c", "another kit")
        self.assertEqual(began(cut, "c", "c"), "c c c", "a mark of other kits")
        self.assertEqual(began("{", "b", "b"), "b b b", "a mark that does not read")
        unversioned = began("", "frostline", "b", legacy="LEGACY=1 OLD_ID=a")
        self.assertEqual(unversioned, "a b b", "the name its folder gets")

    def test_an_install_outlives_whoever_reads_what_it_prints(self) -> None:
        """MEASURED 12-23: an agent's shell ended the install line after 120 s, and root's part died of the closed pipe at its next line"""
        start = pos("SAYS=(); ON_TERMINAL=0\n")
        relay = INSTALL[start : INSTALL.index("\nfirst_setup_ended() {", start)]
        script = (
            f"{relay}\n"
            "trap '[ -z \"${SAYS:-}\" ] || said_all' EXIT; outlive_reader\n"
            'for i in 1 2 3 4; do echo "out $i"; echo "err $i" >&2; sleep 0.1; done\n'
            'echo done > "$1"; [ "$2" != child ] || sleep 4 & echo last; exit 7\n'
        )
        with tempfile.TemporaryDirectory() as d:

            def run(name: str, reader: str) -> tuple[Path, str]:
                end = Path(d, name)
                shell = f'bash -euo pipefail -c "$0" _ {end} {name} {reader}'
                done = subprocess.run(
                    ["bash", "-c", shell, script],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                return end, done.stdout

            end, said = run("gone", "2>&1 | head -n 1")
            self.assertEqual(said, "out 1\n")
            waited = time.monotonic() + 10
            while not end.exists() and time.monotonic() < waited:
                time.sleep(0.05)
            self.assertTrue(end.exists(), "it came to its end with nobody reading")
            both = "".join(f"out {i}\nerr {i}\n" for i in range(1, 5))
            # one file for both keeps the order, the last line is there before it is over, and its answer stays its own
            _, said = run("whole", "2>&1; echo rc $?")
            self.assertEqual(said, f"{both}last\nrc 7\n")
            # two files stay two
            _, said = run("apart", f"2> {d}/errors")
            self.assertEqual(
                said, "".join(f"out {i}\n" for i in range(1, 5)) + "last\n"
            )
            errors = Path(d, "errors").read_text()
            self.assertEqual(errors, "".join(f"err {i}\n" for i in range(1, 5)))
            # a step that keeps the output open is not waited for to its end, and does not change the answer
            before = time.monotonic()
            _, said = run("child", "> /dev/null 2>&1; echo rc $?")
            self.assertEqual(said, "rc 7\n")
            took = time.monotonic() - before
            self.assertLess(took, 3.7)
            self.assertGreater(took, 2, "the last lines had their time")
            # a terminal that closes: every step would get HUP, and every line an error
            pid, terminal = pty.fork()
            if pid == 0:
                os.execvp(
                    "bash",
                    ["bash", "-euo", "pipefail", "-c", script, "_", f"{d}/tty", "tty"],
                )
            os.read(terminal, 5)
            os.close(terminal)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 7)
            self.assertTrue(Path(d, "tty").exists())
            # behind the relay a step on a terminal still shows its time spent
            ticker = INSTALL[pos("doit_tick() {") : pos('doit() { # doit "what"')]
            step = "outlive_reader; tick_start Slow; sleep 1.5; tick_stop; said_all\n"
            shown = f"VERBOSE=0 G= N= D= R= TICK=\n{relay}\n{ticker}{step}"
            pid, terminal = pty.fork()
            if pid == 0:
                os.execvp("bash", ["bash", "-euo", "pipefail", "-c", shown])
            drawn = b""
            with contextlib.suppress(OSError):  # EIO: the terminal's last user is gone
                while piece := os.read(terminal, 4096):
                    drawn += piece
            os.close(terminal)
            os.waitpid(pid, 0)
            self.assertIn(b"Slow", drawn)
        # from the hold on, and before it nothing: a run that is cut off there has changed nothing
        self.assertLess(
            pos("MARK_BEFORE=; outlive_reader; fi"),
            pos('doit "Hold the Frostline core for the switch"'),
        )
        self.assertLess(pos('doit "All of it on the disk"'), pos(REMOVES_THE_MARK))
        self.assertLess(pos(REMOVES_THE_MARK), INSTALL.index("selftest_end; exit 4"))

    def test_what_a_killed_installer_left_behind_goes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            kits, copies = Path(d, "kits"), Path(d, "tmp")
            names = (
                (kits / "4.12.0-new.partial", 0, False),
                (kits / "4.12.0-old", 9999, True),
                (copies / "frostline-update.AbCdEfGh", 9999, False),
                (copies / "frostline-kit.AbCdEfGh", 9999, False),
                (copies / "frostline-update.JustNow1", 0, True),  # another's copy
                (copies / "frostline-update-account", 9999, True),  # not root's
                (copies / "frostline-kit.zzzstuck", 9999, True),  # rm fails: it goes on
            )
            for path, age, _ in names:
                (path / "in").mkdir(parents=True)
                then = time.time() - age
                os.utime(path, (then, then))
            link = copies / "frostline-kit.linklink"
            link.symlink_to(kits / "4.12.0-old")
            os.utime(link, (1, 1), follow_symlinks=False)
            script = (
                'log(){ echo "$*"; }\nrm() { [[ $* != *.zzzstuck ]] && command rm "$@"; }\n'
                + shell_function("broken_off_goes")
                + f"broken_off_goes {kits} {copies}\n"
            )
            done = subprocess.run(
                [*BASH, "-euc", script], capture_output=True, text=True, timeout=20
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            for path, _, stays in names:
                self.assertEqual(path.exists(), stays, path)
                self.assertEqual(f"removed: {path}\n" in done.stdout, not stays, path)
            self.assertTrue(link.is_symlink())  # a link is nobody's leftover
        # under the install lock, before the room is reckoned
        call = pos('|| broken_off_goes "$KITS" /var/tmp')
        self.assertLess(pos('if ! flock -n "$install_lock"; then\n    holder='), call)
        self.assertLess(call, pos('need_gb=0 why_gb=""'))
        # a check and an install that something refused already change nothing
        line = INSTALL[INSTALL.rindex("\n", 0, call) + 1 : INSTALL.index("\n", call)]
        for mode, fail, goes in (
            ("install", 0, "went\n"),
            ("install", 1, ""),
            ("check", 0, ""),
        ):
            script = f"KITS=/k MODE={mode} FAIL={fail}\nbroken_off_goes() {{ echo went; }}\n{line}\n"
            done = subprocess.run(
                [*BASH, "-euc", script], capture_output=True, text=True, timeout=20
            )
            self.assertEqual((done.returncode, done.stdout), (0, goes), (mode, fail))

    def test_both_units_and_the_core_refuse_to_start_while_the_lock_exists(
        self,
    ) -> None:
        for name in ("frostline-core.socket", "frostline-core.service"):
            unit = (KIT / "systemd" / name).read_text()
            head = unit[unit.index("[Unit]") : unit.index("\n[", unit.index("[Unit]"))]
            self.assertIn(f"ConditionPathExists=!{LOCK}", head, name)
        main = (GO / "cmd/frostline-core/main.go").read_text()
        self.assertIn(f'var SwitchLock = "{LOCK}"', main)

    def test_the_lock_is_released_only_after_the_new_units_are_written(
        self,
    ) -> None:
        units = INSTALL[pos("install_user_units() {") :]
        units = units[: units.index("\n}\n")]
        self.assertLess(
            units.index('mv -f -- "/etc/systemd/user/$f.new"'),
            units.index("user_ctl daemon-reload"),
        )
        self.assertLess(
            units.index("user_ctl daemon-reload"), units.index(f"rm -f {LOCK}")
        )
        self.assertLess(
            units.index(f"rm -f {LOCK}"),
            units.index("user_ctl start frostline-core.socket"),
        )
        self.assertLess(
            pos('doit "Active kit: $PREFIX -> $KITS/$KIT_ID"'),
            pos('doit "Frostline core service'),
        )
        # a kit without the units releases it too; uninstall removes it
        self.assertIn(
            f'doit "Release the Frostline core switch lock" rm -f {LOCK}', INSTALL
        )
        # a refused switch (store crossing) is before the hold: it has no lock to give back (the third is uninstall's). 12-14: the
        # hold's own refusal (a process left in the stopped core's unit, before anything is switched) and install_user_units'
        # refusal on one give it back too, with the core's socket started again; so does any other way out before the switch
        # (core_let_go: test_update_room)
        self.assertEqual(len(re.findall(re.escape(f"rm -f {LOCK}"), INSTALL)), 6)
        self.assertIn(f"rm -f {LOCK}", shell_function("core_let_go"))
        hold = shell_function("hold_core")
        self.assertLess(
            hold.index("core_jobs_settle && return 0"), hold.index(f"rm -f {LOCK}")
        )
        self.assertLess(
            hold.index(f"rm -f {LOCK}"),
            hold.index("user_ctl start frostline-core.socket"),
        )
        self.assertLess(
            pos('doit "Hold the Frostline core for the switch"'),
            pos('doit "Active kit: $PREFIX -> $KITS/$KIT_ID"'),
        )
        uninstall = INSTALL[pos("uninstall_account() {") :]
        self.assertIn(f"rm -f {LOCK}", uninstall[: uninstall.index("\n}\n")])

    def test_an_upgrade_restarts_a_serve_that_is_on_and_uninstall_removes_it(
        self,
    ) -> None:
        units = INSTALL[pos("install_user_units() {") :]
        units = units[: units.index("\n}\n")]
        brokers = "frostline-mcp-broker.service frostline-forward-broker.service"
        # try-restart: a serve the owner never switched on stays off
        self.assertIn(f"user_ctl try-restart frostline-serve.service {brokers}", units)
        self.assertNotIn("enable frostline-serve", INSTALL)
        # uninstall disables and removes each of the account's units (test_install_uninstall runs it)
        listed = INSTALL[pos("ACCOUNT_UNITS='") :]
        listed = listed[
            len("ACCOUNT_UNITS='") : listed.index("'", len("ACCOUNT_UNITS='"))
        ].split()
        for name in (
            "frostline-serve.service",
            "frostline-mcp-broker.socket",
            "frostline-forward-broker.socket",
        ):
            self.assertIn(name, listed)

    def test_the_socket_unit_is_the_accounts_alone(self) -> None:
        unit = (KIT / "systemd/frostline-core.socket").read_text()
        for line in (
            "SocketMode=0600",
            "DirectoryMode=0700",
            "PassCredentials=yes",
            "ListenStream=%t/frostline/core.sock",
        ):
            self.assertIn(line, unit)
        for gone in ("SocketUser=", "SocketGroup="):
            self.assertNotIn(gone, unit)


def shell_function(name: str) -> str:
    start = pos(f"{name}() {{")
    return INSTALL[start : INSTALL.index("\n}\n", start) + 3]


def code_of(name: str) -> str:
    """the text of one of the installer's NAME='...' program variables"""
    start = pos(f"{name}='") + len(f"{name}='")
    return INSTALL[start : INSTALL.index("'\n", start)]


class FreeStandbysAndAPinnedCore(unittest.TestCase):
    """root 12-13 (lab 8): a free standby's supervisor runs in the core's unit, so the hold's stop left it there and the core's
    restart failed ("Job failed"), the core left down. The installer ends free standbys before the hold, and a core unit that
    still holds processes fails the install closed with the cause and the recovery, killing nothing."""

    FRONT = "/usr/local/bin/frostline"

    def stop(
        self,
        rows: list[dict[str, object]],
        left: str = "",
        then: list[list[dict[str, object]]] | None = None,
        docs: list[dict[str, object]] | None = None,
        team: dict[str, list[dict[str, object]] | str] | None = None,
        units_up: bool = False,
        registry: str | None = None,
        alone: dict[str, list[dict[str, object]] | str] | None = None,
        setup_stuck: bool = False,
        record: str = "",
        phone_left: bool = False,
    ) -> tuple[int, list[str], str]:
        """run the installer's call site of stop_free_standbys and the hold after it, with the account's front replaced: the
        first `device list` answers ROWS, the next ones THEN in turn (LEFT, raw, once THEN is spent; a core gone quiet when
        empty), the account's session records hold DOCS -> (rc, the front's argv and HOLD for the hold, stderr). TEAM: the
        team registry's other members, each one's `device list` answering its rows (then nothing); their calls are logged
        "MEMBER: argv". ALONE: the same for accounts with their own Frostline on a machine without a team.
        REGISTRY: the registry's text as is (a team box whose registry cannot be read). A member named `gone`
        has no account on the box. RECORD: the first setups an earlier guard ended (FIRST_SETUP_STOPPED); whether a record is
        left after the call is in self.record_left. PHONE_LEFT: the phone of an interrupted build outlives its `down` too. The kit's
        own directory is "KIT" in the calls."""

        def code(name: str) -> str:
            start = pos(f"{name}='") + len(f"{name}='")
            return INSTALL[start : INSTALL.index("'\n", start)]

        site = [
            line
            for line in INSTALL.splitlines()
            if line.startswith(
                (
                    'if [ -e "$PREFIX" ]; then DOIT_RC=3 DOIT_NEXT=',
                    "BUILD_LEFT=$(mktemp)",
                    '[ ! -s "$BUILD_LEFT" ]',
                    '[ "$BUILD_LEFT" = /dev/null ]',
                    'doit "Hold the Frostline core for the switch"',
                )
            )
        ]
        assert len(site) == 5, site
        with tempfile.TemporaryDirectory() as d:
            calls, state = Path(d, "calls"), Path(d, "state")
            calls.touch()
            record_file = Path(d, "first-setup-stopped")
            if record:
                record_file.write_text(record)
            answers = [
                "noise\n" + json.dumps({"devices": r}) for r in [rows, *(then or [])]
            ]
            for i, a in enumerate(answers):
                Path(d, f"list{i}").write_text(a)
            Path(d, f"list{len(answers)}").write_text(left)
            registry_file = Path(d, "team.json")
            if team is not None:
                registry_file.write_text(json.dumps({"members": ["me", *team]}))
            Path(d, "others").write_text(
                "".join(f"{n}\t2000\t{d}/home-{n}/s\n" for n in alone or ())
            )
            for member, member_rows in {**(team or {}), **(alone or {})}.items():
                Path(d, member).mkdir()
                Path(d, member, "list0").write_text(
                    member_rows
                    if isinstance(member_rows, str)
                    else json.dumps({"devices": member_rows})
                )
                Path(d, member, "list1").write_text("")
            if registry is not None:
                registry_file.write_text(registry)
            if docs is not None:
                (state / "control-socket").mkdir(parents=True)
                db = sqlite3.connect(state / "control-socket/tap-state.sqlite")
                db.execute(
                    "CREATE TABLE session_docs (device TEXT PRIMARY KEY, session_id TEXT, doc TEXT)"
                )
                for doc in docs:
                    db.execute(
                        "INSERT INTO session_docs VALUES (?, ?, ?)",
                        (doc.get("device"), doc.get("id"), json.dumps(doc)),
                    )
                db.commit()
                db.close()
            script = (
                'as_user() { a=$1; shift; while [ "${1#*=}" != "$1" ]; do shift; done\n'
                '  if [ "$1" = timeout ] && [ "$3" = python3 ]; then shift 2; fi\n'
                '  if [ "$1" = python3 ]; then "$@"; return; fi\n'
                '  L=$DIR; p=; [ "$a" = me ] || { L=$DIR/$a; p="$a: "; }\n'
                '  shift 2; echo "$p$*" >> "$CALLS"\n'
                '  case "$*" in *"device list"*) n=$(cat "$L/n" 2>/dev/null || echo 0)\n'
                '    if [ -e "$L/list$n" ]; then echo $((n + 1)) > "$L/n"; else n=$((n - 1)); fi; cat "$L/list$n" ;; esac; }\n'
                'id() { case "$3" in gone) return 1 ;; me) echo 1000 ;; *) echo 2000 ;; esac; }\n'
                + (
                    "member_units_up() { true; }\n"
                    if units_up
                    else "member_units_up() { false; }\n"
                )
                + (
                    "first_setup_ended() { false; }\n"
                    if setup_stuck
                    else "first_setup_ended() { true; }\n"
                )
                + 'getent() { echo "$2:x:2000:2000::$DIR/home-$2:/bin/sh"; }\n'
                'doit() { shift; "$@" >> "$DIR/log" || exit 1; }\n'  # a step's output is not on the terminal
                'warn() { echo "WARN $1: $2"; }\n'
                'hold_core() { echo HOLD >> "$CALLS"; }\n'
                "STANDBY_SETTLE_S=0 STORE_VIEWS=/views\n"
                'others_here() { cat "$DIR/others"; }\n'
                + shell_function("guard_accounts")
                + shell_function("device_rows")
                + shell_function("first_setup_stopped")
                + shell_function("first_setup_again")
                # the launch of the record holds programs until it is taken down
                + 'build_phone_left() { ! grep -q -- "--device bgcache down" "$CALLS" || [ -n "$PHONE_LEFT" ] || return 0; echo "$2.service"; }\n'
                + shell_function("end_interrupted_build")
                + shell_function("stop_free_standbys")
                + "\n".join(site)
                + "\n"
            )
            done = subprocess.run(
                [*BASH, "-uo", "pipefail", "-c", script],
                env={  # nothing of the caller's (BASH_ENV would source a bashrc into `bash -u`)
                    "PATH": os.environ["PATH"],
                    "FREE_STANDBYS_PY": code("FREE_STANDBYS_PY"),
                    "KIT_JOBS": code("KIT_JOBS"),
                    "FIRST_SETUP_STOPPED": str(record_file),
                    "STANDBY_DOCS_PY": code("STANDBY_DOCS_PY"),
                    "BG_SESSION_DOC_PY": code("BG_SESSION_DOC_PY"),
                    "BUILD_PHONE_PY": code("BUILD_PHONE_PY"),
                    "PHONE_LEFT": "1" if phone_left else "",
                    "TEAM_MEMBERS_PY": code("TEAM_MEMBERS_PY"),
                    "TEAM_JSON": str(registry_file),
                    "CALLS": str(calls),
                    "DIR": d,
                    "PREFIX": d,
                    "RUN_ACCOUNT": "me",
                    "RUN_UID": "1000",
                    "RUN_STATE": str(state),
                    "WRAP": self.FRONT,
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.record_left = record_file.exists()
            self.said = done.stdout
            return (
                done.returncode,
                calls.read_text().replace(d, "KIT").splitlines(),
                done.stderr,
            )

    SETUP = [
        "systemctl --user kill --kill-whom=all --signal=SIGTERM frostline-first-setup.service",
        "systemctl --user stop frostline-first-setup.service",
    ]
    AGAIN = [  # frostline_arbiter.start_first_setup's start, with the active kit (test_the_start_is_the_arbiters)
        "systemctl --user reset-failed frostline-first-setup.service",
        "/usr/bin/systemd-run --user --collect --quiet --unit=frostline-first-setup --setenv=FROSTLINE_HOME=KIT"
        " --setenv=FROSTLINE_FIRST_START_YIELDS=1 --property=Nice=10 --property=KillMode=process -- KIT/libexec/frostline-client/frostline-linux-arm64 setup",
    ]

    def down(self, device: str, session: str) -> str:
        return (
            f"{self.FRONT} --device {device} down --session {session} --only-unclaimed"
        )

    BUILD: dict[str, object] = {
        "id": "bgcache-20261229T211216",
        "device": "bgcache",
        "state": "launching",
        "unit": "ios-linux-app-h85-I-20261229T211216Z-eb8235",
        "supervisor_pid": 1,  # it runs, and is not this session's supervisor
    }

    def test_the_phone_of_an_interrupted_build_is_ended(self) -> None:
        """12-29: the end of the first setup left the phone that its shared-cache build had started; it ran through the update and held
        UDP 5353, and the account's next `frostline up` without a device name failed"""
        rc, calls, err = self.stop([], docs=[self.BUILD])
        self.assertEqual(rc, 0, err)
        lst = f"{self.FRONT} device list"
        down = (
            f"{self.FRONT} --device bgcache down --session {self.BUILD['id']}"
            " --why kit update: its shared-cache build was interrupted"
        )
        self.assertEqual(calls, [lst, *self.SETUP, down, lst, "HOLD"])
        self.assertEqual(self.said, "")
        # one that stays is told on the terminal, with what to do meanwhile
        rc, calls, err = self.stop([], docs=[self.BUILD], phone_left=True)
        self.assertEqual((rc, calls[-1]), (0, "HOLD"), err)
        self.assertIn(f"still runs ({self.BUILD['unit']}.service)", self.said)
        self.assertIn("frostline up --device NAME", self.said)

    def test_a_build_with_a_supervisor_and_other_records_are_left_alone(self) -> None:
        with (
            subprocess.Popen(["sleep", "60"], executable="/usr/bin/sleep") as other,
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import time; time.sleep(60)",
                    "_supervise",
                    str(self.BUILD["id"]),
                ]
            ) as supervisor,
        ):
            try:
                for change, ended in (
                    ({"supervisor_pid": supervisor.pid}, False),
                    ({"supervisor_pid": other.pid}, True),
                    ({"supervisor_pid": None}, True),
                    ({"id": "agent-20261229T211216-1"}, False),
                    ({"unit": "ios-linux-app-*"}, False),
                    ({"unit": None}, False),
                ):
                    with self.subTest(change=change):
                        rc, calls, err = self.stop([], docs=[{**self.BUILD, **change}])
                        self.assertEqual(rc, 0, err)
                        self.assertEqual(
                            any("--device bgcache down" in c for c in calls), ended
                        )
            finally:
                other.kill()
                supervisor.kill()

    def test_what_is_left_of_a_build_is_read_from_its_control_groups(self) -> None:
        unit = str(self.BUILD["unit"])
        stamp = unit.removeprefix("ios-linux-app-h85-I-")
        with tempfile.TemporaryDirectory() as d:
            slices = Path(
                d,
                "user.slice/user-7.slice/user@7.service/app.slice/app-frostline.slice",
            )
            for name, populated in (
                (f"{unit}.service", 1),
                (f"frostline-helper-{stamp}-run.scope", 1),
                (f"frostline-helper-{stamp}-sample.scope", 0),
                ("ios-linux-app-h85-I-20261229T211216Z-000000.service", 1),
            ):
                (slices / name).mkdir(parents=True)
                (slices / name / "cgroup.events").write_text(
                    f"populated {populated}\nfrozen 0\n"
                )
            left = subprocess.run(
                [
                    *BASH,
                    "-uo",
                    "pipefail",
                    "-c",
                    shell_function("build_phone_left").replace("/sys/fs/cgroup", d)
                    + f"build_phone_left 7 {unit}",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()
        self.assertEqual(
            sorted(left), [f"frostline-helper-{stamp}-run.scope", f"{unit}.service"]
        )

    def test_only_a_free_standby_is_ended_by_its_own_session(self) -> None:
        rc, calls, err = self.stop(
            [
                {
                    "device": "a-2",
                    "state": "standby",
                    "internal": False,
                    "session": "s-2",
                },
                {
                    "device": "bgcache",
                    "state": "standby",
                    "internal": True,
                    "session": "s-4",
                },
                {
                    "device": "a-7",
                    "state": "orphaned",
                    "internal": False,
                    "session": "s-7",
                },
            ],
            then=[[]],
        )
        self.assertEqual(rc, 0, err)
        lst = f"{self.FRONT} device list"
        self.assertEqual(
            calls, [lst, *self.SETUP, self.down("a-2", "s-2"), lst, lst, "HOLD"]
        )

    def test_a_booting_standby_marked_on_its_row_is_ended(self) -> None:
        """a kit with #2897 marks an unclaimed standby `standby: true` in every live state"""
        rc, calls, err = self.stop(
            [
                {
                    "device": "bench",
                    "state": "booting",
                    "session": "s-9",
                    "standby": True,
                }
            ],
            then=[[]],
        )
        self.assertEqual(rc, 0, err)
        self.assertIn(self.down("bench", "s-9"), calls)
        self.assertEqual(calls[-1], "HOLD")

    def test_a_booting_standby_of_an_older_kit_is_ended_by_its_record(self) -> None:
        """canary lab 12-13: 4.38.37's list shows a booting refill as state booting/launching with no mark; its record has the
        standby, unclaimed"""
        row: dict[str, object] = {
            "device": "bench",
            "state": "launching",
            "session": "agent-20261213T190510-869009174-bench",
            "internal": False,
        }
        doc: dict[str, object] = {
            "id": row["session"],
            "device": "bench",
            "state": "launching",
            "standby": {"pool": {"app": "x"}, "profile_app": "x"},
        }
        rc, calls, err = self.stop([row], then=[[]], docs=[doc])
        self.assertEqual(rc, 0, err)
        self.assertIn(self.down("bench", str(row["session"])), calls)
        self.assertEqual(calls[-1], "HOLD")

    def test_a_refill_seen_on_the_re_read_is_ended_too(self) -> None:
        rc, calls, err = self.stop(
            [{"device": "a-2", "state": "standby", "session": "s-2"}],
            then=[
                [
                    {
                        "device": "bench",
                        "state": "booting",
                        "session": "s-3",
                        "standby": True,
                    }
                ],
                [],
            ],
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            [c for c in calls if " down " in c],
            [self.down("a-2", "s-2"), self.down("bench", "s-3")],
        )
        self.assertEqual(calls[-1], "HOLD")

    def test_a_device_up_refuses_before_the_hold(self) -> None:
        """a real device, and a standby claimed for an app (its record has claimed_at), are the account's: never ended, and the
        installer stops here with the core untouched"""
        claimed: dict[str, object] = {
            "id": "s-5",
            "device": "a-5",
            "state": "ready",
            "standby": {"claimed_at": 1765650000.0},
        }
        rc, calls, err = self.stop(
            [
                {"device": "a-3", "state": "ready", "session": "s-3"},
                {"device": "a-5", "state": "ready", "session": "s-5"},
            ],
            docs=[claimed],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [f"{self.FRONT} device list"])
        self.assertIn(
            "2 devices are up (device/session a-3/s-3, a-5/s-5): as me run frostline down --all, then this installer again",
            err,
        )

    def test_the_refusal_exits_3_and_prints_the_down_line(self) -> None:
        """the devices-up refusal leaves the installer with its own exit code (3, a failed install is 1) and the exact next step"""
        self.assertIn(
            'DOIT_RC=3 DOIT_NEXT="as each account named above, frostline down --all, then this installer again (the core was not touched)" doit',
            INSTALL,
        )
        script = (
            "PHASE=apply VERBOSE=0 LOG=/dev/null D= N= R= G= BADM=x OKM=y\n"
            + shell_function("doit")
            + "refuse() { return 1; }\n"
            + 'DOIT_RC=3 DOIT_NEXT="as me, frostline down --all, then this installer again (the core was not touched)" '
            + 'doit "End the free warm-pool standbys" refuse\n'
            + "echo not-reached\n"
        )
        p = subprocess.run(
            [*BASH, "-c", script],
            capture_output=True,
            text=True,
            env={},
            stdin=subprocess.DEVNULL,
            check=False,
        )
        self.assertEqual(p.returncode, 3)
        self.assertIn(
            "Next: as me, frostline down --all, then this installer again (the core was not touched)",
            p.stdout,
        )
        self.assertNotIn("not-reached", p.stdout)

    def test_a_refusal_names_four_devices_and_counts_the_rest(self) -> None:
        rows: list[dict[str, object]] = [
            {"device": f"d-{i}", "state": "booting", "session": f"s-{i}"}
            for i in range(6)
        ]
        rows.append({"device": "d 6;x", "state": "ready"})
        rc, calls, err = self.stop(rows)
        self.assertEqual(rc, 1)
        self.assertNotIn("HOLD", calls)
        self.assertIn(
            "7 devices are up (device/session d-0/s-0, d-1/s-1, d-2/s-2, d-3/s-3 and 3 more)",
            err,
        )

    def test_a_members_device_refuses_too(self) -> None:
        """root 12-14 (team lab, 4.38.38): an admin's update replaced the kit under a member's parked devices; the guard read
        only the admin's. Every account in the team registry is read, as itself, and a member's device up refuses, named with
        its account. SEC-3084 F2: every account is read before anything is ended, so the refusal touches nothing (m1's free
        standby stays, no first setup is stopped)"""
        rc, calls, err = self.stop(
            [],
            team={
                "m1": [{"device": "c-1", "state": "standby", "session": "s-1"}],
                "m2": [{"device": "b-1", "state": "ready", "session": "s-9"}],
                "gone": [{"device": "x-1", "state": "ready", "session": "s-0"}],
            },
        )
        self.assertEqual(rc, 1)
        lst = f"{self.FRONT} device list"
        self.assertEqual(calls, [lst, f"m1: {lst}", f"m2: {lst}"])
        self.assertIn(
            "1 device is up (device/session m2:b-1/s-9): as m2 run frostline down --all, then this installer again",
            err,
        )
        self.assertNotIn("first setup", err)

    def test_a_members_free_standby_is_ended_as_that_member(self) -> None:
        rc, calls, err = self.stop(
            [], team={"m1": [{"device": "c-1", "state": "standby", "session": "s-1"}]}
        )
        self.assertEqual(rc, 0, err)
        lst = f"{self.FRONT} device list"
        self.assertEqual(
            calls,
            [
                lst,
                f"m1: {lst}",
                *self.SETUP,
                lst,  # the unit's end: read once more
                *(f"m1: {c}" for c in self.SETUP),
                "m1: " + self.down("c-1", "s-1"),
                f"m1: {lst}",
                f"m1: {lst}",  # after a down, read once more
                "HOLD",
            ],
        )

    def test_a_members_first_use_warm_up_is_ended_after_its_setup_is_stopped(
        self,
    ) -> None:
        """#2963 (release team leg .39, lab 4): the arbiter's sync after an update starts each member's first setup, whose
        prewarm launch has no device; `update --rollback` counted it as the member's device up and refused. Each account's
        first-setup unit is stopped first (no warm-up starts after the check), then the warm-up is ended by its own session"""
        warm = "prewarm-20261214T180906-0a1b2c"
        rc, calls, err = self.stop(
            [],
            team={"m1": [{"device": None, "state": "booting", "session": warm}]},
        )
        self.assertEqual(rc, 0, err)
        lst = f"{self.FRONT} device list"
        self.assertEqual(
            calls,
            [
                lst,
                f"m1: {lst}",
                *self.SETUP,
                lst,
                *(f"m1: {c}" for c in self.SETUP),
                f"m1: {self.FRONT} down --session {warm} --why kit update: a first-use warm-up",
                f"m1: {lst}",
                f"m1: {lst}",
                "HOLD",
            ],
        )

    def test_every_launch_of_the_kit_with_no_device_is_ended_from_one_list(
        self,
    ) -> None:
        """SEC-3084 F7: setup's order recordings (prewarm-order-*, -again too) launch with no device, as its prewarm does, and
        are ended the same way; the cache build, launch-services prep and first-keyboard profile (bgcache-*, lsprep-*, kbd-*) on
        the internal devices are never counted. One list (KIT_JOBS) names them for every snippet that tells the kit's launches from a caller's."""
        names = [
            "prewarm-order-cde0fb0d-1797278938",
            "prewarm-order-again-cde0fb0d-1797278938",
            "bgcache-20261214T200427",
            "lsprep-20261214T200427",
            "kbd-20261223T040041",
        ]
        rows: list[dict[str, object]] = [
            {"device": None, "state": "ready", "session": n} for n in names
        ]
        rows.append(
            {
                "device": "bgcache",
                "state": "ready",
                "internal": True,
                "session": "bgcache-20261214T200428",
            }
        )
        rc, calls, err = self.stop([], team={"m1": rows})
        self.assertEqual(rc, 0, err)
        downs = [c for c in calls if " down --session " in c]
        self.assertEqual(
            downs,
            [
                f"m1: {self.FRONT} down --session {n} --why kit update: a first-use warm-up"
                for n in names
            ],
        )
        literal = r"(?:bgcache|lsprep|kbd)-\d{8}T\d{6}|prewarm-\d{8}T\d{6}-[0-9a-f]{6}|prewarm-order(?:-again)?-[0-9a-f]{8}-\d{1,12}"
        self.assertEqual(INSTALL.count(literal), 1)
        self.assertEqual(INSTALL.count('os.environ.get("KIT_JOBS") or r"(?!)"'), 3)

    def test_the_list_has_every_name_the_kit_gives_a_launch_of_its_own(self) -> None:
        """12-23: the first-keyboard profile (kbd-*) was on no list, so an update that met it was refused as if a person's phone was
        up. The names are read where the kit makes them; `frostline run list` leaves the same ones out."""
        core = (KIT.parent / "tools/frostline_core.py").read_text()
        kinds = set(re.findall(r"^ +o?name = '([a-z]+(?:-order)?)[-%]", core, re.M))
        self.assertEqual(
            kinds, {"bgcache", "kbd", "lsprep", "prewarm", "prewarm-order"}
        )
        start = pos("KIT_JOBS='") + len("KIT_JOBS='")
        jobs = INSTALL[start : INSTALL.index("'\n", start)]
        tails = {
            "prewarm": "-20261214T180906-0a1b2c",
            "prewarm-order": "-cde0fb0d-1797278938",
        }
        for kind in kinds:
            name = kind + tails.get(kind, "-20261223T040041")
            self.assertRegex(name, rf"\A(?:{jobs})\Z")
            self.assertTrue(frostline_runs.is_internal(name), name)

    def test_a_name_off_the_list_or_no_list_at_all_is_the_accounts(self) -> None:
        """a session that only starts like a kit launch is the account's; and a classifier given no list (KIT_JOBS unset) calls
        nothing the kit's: it fails closed, every such row up"""
        rows: list[dict[str, object]] = [
            {"device": None, "state": "ready", "session": "prewarm-order-mine"},
            {"device": None, "state": "ready", "session": "bgcache-today"},
        ]
        rc, _, err = self.stop([], team={"m1": rows})
        self.assertEqual(rc, 1)
        self.assertIn("m1:?/prewarm-order-mine, m1:?/bgcache-today", err)
        code_start = pos("FREE_STANDBYS_PY='") + len("FREE_STANDBYS_PY='")
        code = INSTALL[code_start : INSTALL.index("'\n", code_start)]
        warm = {
            "device": None,
            "state": "ready",
            "session": "prewarm-20261214T180906-0a1b2c",
        }
        out = subprocess.run(
            [sys.executable, "-I", "-c", code, ""],
            input=json.dumps({"devices": [warm]}),
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=60,
        ).stdout
        self.assertEqual(out, "up ? prewarm-20261214T180906-0a1b2c\n")

    def test_a_first_setup_whose_processes_do_not_end_refuses(self) -> None:
        """SEC-3084 F1: the unit keeps KillMode=process; every process of it gets SIGTERM, and a control group that does not
        empty refuses (its warm-up could start a launch after the check), naming the stopped setup's way back"""
        rc, calls, err = self.stop([], setup_stuck=True)
        self.assertEqual(rc, 1)
        self.assertNotIn("HOLD", calls)
        self.assertEqual(
            calls[-2:], self.AGAIN
        )  # the refusal starts it again (SEC-3084)
        self.assertEqual(
            err.splitlines()[-1],
            "1 device is up (device/session first-setup/-): as me run frostline down --all, then this installer again"
            " (the core was not touched)",
        )
        self.assertFalse(self.record_left)

    def test_every_account_whose_setup_was_ended_gets_it_back_on_a_refusal(
        self,
    ) -> None:
        """SEC-3084: every account whose first setup the guard ended gets it back when the guard refuses, each as itself, and
        the refusal stays the last line (frostline update says it)"""
        rc, calls, err = self.stop([], team={"m1": []}, setup_stuck=True)
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-4:], [*self.AGAIN, *(f"m1: {c}" for c in self.AGAIN)])
        self.assertTrue(
            err.splitlines()[-1].startswith(
                "2 devices are up (device/session first-setup/-, m1:first-setup/-)"
            )
        )
        self.assertFalse(self.record_left)

    def test_a_refusal_that_touched_nothing_starts_what_an_earlier_check_ended(
        self,
    ) -> None:
        """the active kit's --devices-check ended m1's first setup and handed off; this installer refuses on a device up
        (pass 1, nothing touched): m1's first setup starts again"""
        rc, calls, _ = self.stop(
            [{"device": "a-3", "state": "ready", "session": "s-3"}],
            team={"m1": []},
            record="m1 2000\n",
        )
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-2:], [f"m1: {c}" for c in self.AGAIN])
        self.assertNotIn(self.SETUP[0], calls)
        self.assertFalse(self.record_left)

    def test_an_unreadable_registry_starts_them_again_too(self) -> None:
        rc, calls, _ = self.stop([], registry="{", record="m1 2000\n")
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [f"m1: {c}" for c in self.AGAIN])

    def test_an_account_made_again_since_is_not_started(self) -> None:
        """the record names the account and its uid: an account removed and made again (another uid) is not the one ended"""
        rc, calls, _ = self.stop(
            [{"device": "a-3", "state": "ready", "session": "s-3"}],
            record="m1 1234\ngone 2000\n",
        )
        self.assertEqual(rc, 1)
        self.assertFalse([c for c in calls if "first-setup" in c])
        self.assertFalse(self.record_left)

    def test_a_check_that_goes_on_leaves_the_record_for_the_switch(self) -> None:
        """no warm-up may start between the check and the switch: what the guard ended stays ended, named in the record, for
        the install's sync (or its exit) to start again"""
        rc, calls, _ = self.stop([], team={"m1": []})
        self.assertEqual(rc, 0)
        self.assertFalse([c for c in calls if "systemd-run" in c])
        self.assertTrue(self.record_left)

    def test_every_exit_of_an_install_after_the_guard_starts_them_again(self) -> None:
        """on_exit is the installer's EXIT trap from the log on (its private folder), from the guard on and for the private kit
        copy, so none replaces another, and an install that gets to the team sync leaves them to it"""
        self.assertEqual(INSTALL.count("trap on_exit EXIT"), 3)
        self.assertFalse(
            re.search(r"^\s*trap (?!on_exit EXIT\b)[^\n]*\bEXIT\b", INSTALL, re.M)
        )
        trap = pos('[ "$PHASE" != apply ] || trap on_exit EXIT')
        self.assertLess(trap, pos('if [ -e "$PREFIX" ]; then DOIT_RC=3 DOIT_NEXT='))
        self.assertIn('  doit "The members\' cores and serves" team_sync\n', INSTALL)
        self.assertIn("--first-setup-again) MODE=first-setup", INSTALL)
        # SEC-3084 D2: --first-setup-again takes the installers' lock first, and leaves the record when it does not come
        mode = INSTALL[pos('if [ "$MODE" = first-setup ]; then') :]
        mode = mode[: mode.index("\nfi\n")]
        self.assertLess(
            mode.index("  open_install_lock || exit 0\n"),
            mode.index("  first_setup_again\n"),
        )
        self.assertIn('    flock -w 600 "$install_lock" || exit 0\n', mode)
        for phase, started in (("apply", True), ("preflight", False)):
            with tempfile.TemporaryDirectory() as d:
                calls, record = Path(d, "calls"), Path(d, "record")
                record.write_text("m1 2000\n")
                calls.touch()
                script = (
                    'as_user() { a=$1; shift; while [ "${1#*=}" != "$1" ]; do shift; done; shift 2; echo "$a: $*" >> "$CALLS"; }\n'
                    "id() { echo 2000; }\n"
                    + shell_function("first_setup_again")
                    + shell_function("on_exit")
                    + 'KIT_COPY_DIR=$DIR/copy; mkdir "$KIT_COPY_DIR"\n'
                    + "trap on_exit EXIT\nexit 5\n"
                )
                done = subprocess.run(
                    [*BASH, "-uo", "pipefail", "-c", script],
                    env={
                        "PATH": os.environ["PATH"],
                        "CALLS": str(calls),
                        "DIR": d,
                        "PREFIX": d,
                        "PHASE": phase,
                        "FIRST_SETUP_STOPPED": str(record),
                    },
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(done.returncode, 5, done.stderr)
                self.assertFalse(Path(d, "copy").exists())
                said = calls.read_text().replace(d, "KIT").splitlines()
                self.assertEqual(
                    said, [f"m1: {c}" for c in self.AGAIN] if started else [], phase
                )
                self.assertEqual(record.exists(), not started, phase)

    def sync(
        self, answer: str, rc: int = 0, record: str = "m1 2000\nm2 2001\n"
    ) -> tuple[int, str | None, str]:
        """team_sync with the arbiter's sync answering ANSWER (exit RC) -> (rc, the record left or None, what it printed)"""
        with tempfile.TemporaryDirectory() as d:
            tools = Path(d, "stack/tools")
            tools.mkdir(parents=True)
            Path(tools, "frostline_launch.py").write_text(
                f"import sys\nprint({answer!r})\nsys.exit({rc})\n"
            )
            record_file = Path(d, "record")
            record_file.write_text(record)
            script = (
                shell_function("first_setup_synced")
                + shell_function("team_sync")
                + "team_sync\n"
            )
            done = subprocess.run(
                [*BASH, "-uo", "pipefail", "-c", script],
                env={
                    **CLEAN_ENV,
                    "PREFIX": d,
                    "WORK": d,
                    "FIRST_SETUP_STOPPED": str(record_file),
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            silent = Path(d, "silent")
            self.silent = silent.read_text() if silent.exists() else None
            left = record_file.read_text() if record_file.exists() else None
            return done.returncode, left, done.stdout

    def test_the_sync_takes_from_the_record_only_the_members_it_started(self) -> None:
        """SEC-3084 D1: a member the team sync skipped (no manager running, one that did not answer, devices counted) keeps
        its entry, for on_exit to start; those it restarted are its own"""
        answer = json.dumps(
            {"restarted": ["m1"], "skipped": ["m2"], "processes": "hidden"}
        )
        rc, left, said = self.sync(answer)
        self.assertEqual((rc, left), (0, "m2 2001\n"))
        self.assertIn('"restarted"', said)  # the answer still goes to the log
        rc, left, _ = self.sync(json.dumps({"restarted": ["m1", "m2"], "skipped": []}))
        self.assertEqual((rc, left), (0, None))

    def test_a_member_the_sync_deferred_is_the_ticks_to_start_not_on_exits(
        self,
    ) -> None:
        """A member whose own jobs run (a shared-cache build) is deferred: the service's tick restarts its core when they end and
        starts its first setup then. on_exit must not start one against the core it has not restarted yet."""
        answer = json.dumps({"restarted": ["m1"], "deferred": ["m2"], "skipped": []})
        self.assertEqual(self.sync(answer)[:2], (0, None))
        rc, left, _ = self.sync(
            json.dumps({"restarted": [], "deferred": ["m2"], "skipped": ["m1"]})
        )
        self.assertEqual((rc, left), (0, "m1 2000\n"))

    def test_the_members_whose_systemd_did_not_answer_are_named(self) -> None:
        answer = {"restarted": ["m1"], "deferred": [], "skipped": []}
        for silent, named in ((["m2", "m3"], "m2, m3"), ([], ""), (None, "")):
            more = {} if silent is None else {"silent": silent}  # none: an older kit's
            self.assertEqual(self.sync(json.dumps(answer | more))[0], 0)
            self.assertEqual(self.silent, named)

    def test_a_sync_answer_that_cannot_be_read_keeps_the_whole_record(self) -> None:
        for answer in (
            "not json",
            json.dumps({"restarted": "m1"}),
            json.dumps({"skipped": []}),
            json.dumps({"restarted": ["m1"], "deferred": "m2"}),
        ):
            rc, left, _ = self.sync(answer)
            self.assertEqual((rc, left), (0, "m1 2000\nm2 2001\n"), answer)

    def test_a_failed_sync_fails_the_step_and_keeps_the_record(self) -> None:
        rc, left, _ = self.sync(
            json.dumps({"restarted": ["m1", "m2"], "processes": "failed: x"}), rc=1
        )
        self.assertEqual((rc, left), (1, "m1 2000\nm2 2001\n"))

    def test_the_start_is_the_arbiters(self) -> None:
        """the installer starts a first setup again as the arbiter's member sync starts it: the same unit, properties and
        client, so the next sync's start and a member's own `frostline setup` meet the same unit"""
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import frostline_arbiter as ARB  # noqa: PLC0415
        import frostline_nsd as NSD  # noqa: PLC0415

        started: list[list[str]] = []
        with (
            unittest.mock.patch.object(ARB, "N", NSD),
            unittest.mock.patch.object(ARB, "systemctl_user", lambda *a, **k: None),
            unittest.mock.patch.object(
                ARB, "as_member", lambda _pw, argv, _t: started.append(argv)
            ),
        ):
            ARB.start_first_setup(pwd.getpwuid(os.getuid()))
        self.assertEqual(len(started), 1)
        self.assertEqual(" ".join(started[0]).replace(NSD.KIT, "KIT"), self.AGAIN[1])

    def test_a_warm_up_that_will_not_end_refuses(self) -> None:
        """SEC-3084 F3: a warm-up whose down does not take (a core that refuses or hangs) is still up, and refuses"""
        warm = "prewarm-20261214T180906-0a1b2c"
        row: dict[str, object] = {"device": None, "state": "ready", "session": warm}
        rc, calls, err = self.stop([row], left=json.dumps({"devices": [row]}))
        self.assertEqual(rc, 1)
        self.assertNotIn("HOLD", calls)
        self.assertEqual(len([c for c in calls if f"down --session {warm}" in c]), 4)
        self.assertIn(f"1 device is up (device/session -/{warm})", err)

    def test_a_device_that_only_looks_like_a_warm_up_still_refuses(self) -> None:
        """the warm-up is the kit's by both marks: no device and prewarm's own session name; a device the account named, or a
        device-less session of another name, is the account's"""
        rc, calls, err = self.stop(
            [
                {
                    "device": "a-1",
                    "state": "ready",
                    "session": "prewarm-20261214T180906-0a1b2c",
                },
                {"device": None, "state": "ready", "session": "mine"},
                {
                    "device": None,
                    "state": "ready",
                    "session": "prewarm-20261214T180906-0a1b2",
                },
            ]
        )
        self.assertEqual(rc, 1)
        self.assertNotIn("HOLD", calls)
        self.assertEqual([c for c in calls if " down " in c], [])
        self.assertIn(
            "3 devices are up (device/session a-1/prewarm-20261214T180906-0a1b2c, ?/mine, ?/prewarm-",
            err,
        )

    def test_every_account_with_a_device_up_is_named(self) -> None:
        rc, _, err = self.stop(
            [{"device": "a-3", "state": "ready", "session": "s-3"}],
            team={"m2": [{"device": "b-1", "state": "ready", "session": "s-9"}]},
        )
        self.assertEqual(rc, 1)
        self.assertIn(
            "2 devices are up (device/session a-3/s-3, m2:b-1/s-9): as each of me, m2 run frostline down --all",
            err,
        )

    def test_a_members_answer_that_cannot_be_read_refuses(self) -> None:
        """root 12-14: a member's answer is its own processes' output; root reads it bounded and strictly, and an answer that
        cannot be read (not JSON, not a list, nested until the parser gives up) counts as a device that may be up"""
        for answer in ("not json", json.dumps({"devices": {"a": 1}}), "[" * 100000):
            rc, calls, err = self.stop([], team={"m2": answer})
            self.assertEqual(rc, 1, answer[:20])
            self.assertNotIn("HOLD", calls)
            self.assertIn(
                "1 device is up (device/session m2:?/?): as m2 run frostline down --all",
                err,
            )

    def test_a_member_whose_list_does_not_answer_is_judged_by_its_units(self) -> None:
        """no answer at all (a core down, a list that timed out): the kernel's view decides, a populated device unit or
        helper scope of the member's (read as root) refusing"""
        rc, _, err = self.stop([], team={"m2": ""}, units_up=True)
        self.assertEqual(rc, 1)
        self.assertIn("m2:?/?", err)
        rc, calls, err = self.stop([], team={"m2": ""})
        self.assertEqual(rc, 0, err)
        self.assertEqual(calls[-1], "HOLD")

    def test_the_installing_accounts_unreadable_answer_is_as_before(self) -> None:
        """the installing account's own list is read as before (no core answering: nothing to end); only members are strict"""
        rc, calls, err = self.stop([], left="not json", then=[])
        self.assertEqual(rc, 0, err)

    def test_a_team_with_nothing_up_goes_on(self) -> None:
        rc, calls, err = self.stop([], team={"m1": [], "m2": []})
        self.assertEqual(rc, 0, err)
        self.assertEqual(calls[-1], "HOLD")

    def test_without_a_team_the_other_accounts_devices_refuse_it_too(self) -> None:
        """12-23, release 0.2.0: a second account's install did not see the first one's phone, and took its store file away under it"""
        up: list[dict[str, object]] = [
            {"device": "d1", "session": "s1", "standby": False}
        ]
        rc, calls, err = self.stop([], alone={"ana": up})
        self.assertEqual(rc, 1)
        self.assertIn(
            "1 device is up (device/session ana:d1/s1): as ana run frostline down --all, then this installer again",
            err,
        )
        self.assertFalse([c for c in calls if "HOLD" in c or " down " in c], calls)
        rc, calls, _ = self.stop([], alone={"ana": []})
        self.assertEqual(rc, 0)
        self.assertTrue([c for c in calls if c.startswith("ana: ")], calls)

    def test_an_unreadable_registry_refuses(self) -> None:
        for text in ("{", json.dumps({"members": ["me", "m 2;x"]})):
            rc, calls, err = self.stop([], registry=text)
            self.assertEqual(rc, 1, text)
            self.assertNotIn("HOLD", calls)
            self.assertIn("their devices could not be counted", err)

    def test_the_devices_check_runs_before_anything_is_changed(self) -> None:
        """`frostline update` runs the active kit's installer with --devices-check (as root) before it hands off: that mode is
        the guard alone, dispatched before the uninstall and every step that writes"""
        check = pos('if [ "$MODE" = devices ]; then')
        self.assertLess(pos("stop_free_standbys() {"), check)
        self.assertLess(check, pos('if [ "$MODE" = uninstall ]; then'))
        body = INSTALL[check : INSTALL.index("\nfi\n", check)]
        self.assertIn("stop_free_standbys || exit 3", body)
        rows = shell_function("device_rows")
        self.assertIn("head -c 1048576", rows)  # a member's answer is read bounded
        self.assertIn("timeout 60", rows)
        self.assertIn("RUN_ACCOUNT=$ACCOUNT", body)

    def test_no_core_answering_ends_nothing(self) -> None:
        rc, calls, _ = self.stop([])
        self.assertEqual(rc, 0)
        self.assertEqual([c for c in calls if " down" in c], [])
        self.assertEqual(calls[-1], "HOLD")

    def test_a_standby_still_up_fails_while_the_core_answers(self) -> None:
        still = json.dumps(
            {"devices": [{"device": "a-2", "state": "standby", "session": "s-2"}]}
        )
        rc, calls, err = self.stop(
            [{"device": "a-2", "state": "standby", "session": "s-2"}], left=still
        )
        self.assertEqual(rc, 1)
        self.assertEqual(calls.count(self.down("a-2", "s-2")), 4)  # bounded rounds
        self.assertNotIn("HOLD", calls)
        self.assertIn("1 device is up (device/session a-2/s-2)", err)

    def test_the_stop_comes_before_every_stop_of_the_core(self) -> None:
        stop = pos('doit "End the free warm-pool standbys" stop_free_standbys')
        for later in (
            'doit "Hold the Frostline core for the switch"',
            'doit "Stop the running Frostline (once: unversioned kit)"',
            'doit "Frostline core service (user unit',
        ):
            self.assertLess(stop, pos(later), later)

    def left(self, procs: str, arg: str = "") -> tuple[int, str]:
        """run core_unit_left over a scratch cgroup tree -> (rc, stderr)"""
        body = shell_function("core_unit_left")
        with tempfile.TemporaryDirectory() as d:
            unit = Path(d, "user.slice/app.slice/frostline-core.service")
            unit.mkdir(parents=True)
            (unit / "cgroup.procs").write_text(procs)
            script = (
                'user_ctl() { case "$*" in *SubState*) echo dead-resources-pinned ;;'
                " *ControlGroup*) echo /user.slice/app.slice/frostline-core.service ;; esac; }\n"
                + body.replace("/sys/fs/cgroup", d)
                + f"ACCOUNT=me; core_unit_left {arg}\n"
            )
            done = subprocess.run(
                [*BASH, "-uo", "pipefail", "-c", script],
                env={"PATH": os.environ["PATH"]},  # nothing of the caller's (BASH_ENV)
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            return done.returncode, done.stderr

    def test_a_pinned_core_with_a_process_left_fails_closed_with_the_recovery(
        self,
    ) -> None:
        rc, err = self.left(f"{os.getpid()}\n")
        self.assertEqual(rc, 1)
        self.assertIn(
            "processes left in the core's unit frostline-core.service (dead-resources-pinned)",
            err,
        )
        cmdline = Path(f"/proc/{os.getpid()}/cmdline").read_text().replace("\0", " ")
        self.assertIn(f"  {os.getpid()} {cmdline}", err)
        self.assertIn("end it by the pid above (kill PID)", err)
        self.assertIn(
            "systemctl --user clean --what=fdstore frostline-core.service && systemctl --user start frostline-core.socket",
            err,
        )
        self.assertIn("then run the same install command again (it resumes)", err)
        self.assertNotRegex(
            INSTALL, r"user_ctl[^\n]*clean --what=fdstore"
        )  # the account's call, never the installer's

    def test_an_empty_unit_goes_on_and_a_failed_restart_says_the_recovery(self) -> None:
        self.assertEqual(self.left(""), (0, ""))
        rc, err = self.left("", "failed")
        self.assertEqual(rc, 1)
        self.assertIn(
            "the core did not start again (frostline-core.service: dead-resources-pinned)",
            err,
        )
        self.assertIn("clean --what=fdstore", err)

    def test_install_user_units_checks_before_the_lock_goes_and_after_a_failed_restart(
        self,
    ) -> None:
        units = shell_function("install_user_units")
        left = units.index("core_unit_left || {")
        self.assertLess(left, units.index("rm -f /etc/frostline/core-switch.lock\n"))
        # 12-14: the refusal releases the lock and starts the core's socket again (the kit is in place, its units written)
        self.assertIn(
            "core_unit_left || { rm -f /etc/frostline/core-switch.lock; user_ctl start frostline-core.socket",
            units,
        )
        self.assertIn(
            "user_ctl start frostline-core.service || { core_unit_left failed; return 1; }",
            units,
        )

    def test_the_new_core_is_started_and_never_restarted(self) -> None:
        """a call that waited for the switch may already be in it: a restart cut that call"""
        units = shell_function("install_user_units")
        self.assertNotIn("user_ctl restart frostline-core", units)
        for before in (
            "user_ctl daemon-reload",
            "core_unit_left || {",
            f"rm -f {LOCK}\n",
        ):
            self.assertLess(
                units.index(before),
                units.index("user_ctl start frostline-core.service"),
            )


class CoreJobsLeftAtTheHold(unittest.TestCase):
    """12-14 (canary lab 9, 4.38.38): a warm start's bgcache down had the core start `_cache-kick --retention` in its own unit; the
    switch stopped the core 0.7 s later, the job outlived it, the restart refused on it and the switch lock stayed: the core was
    down until a reboot. The hold waits (bounded) for the unit to empty, ends the account's own `frostline.py _cache-kick` jobs
    left in it by pidfd, and refuses anything else with the lock released and the old core's socket started again."""

    def spawn(self, *argv: str) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)", *argv],
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        threading.Thread(
            target=p.wait, daemon=True
        ).start()  # reaped as soon as it ends: no zombie in /proc
        return p

    def hold(
        self,
        *procs: subprocess.Popen[bytes],
        settle: int = 1,
        uid: int | None = None,
        held: bool = False,
    ) -> tuple[int, str, str, bool]:
        """run hold_core over a scratch cgroup tree holding PROCS -> (rc, user_ctl calls, stderr, lock left)"""
        with tempfile.TemporaryDirectory() as d:
            unit = Path(d, "user.slice/app.slice/frostline-core.service")
            unit.mkdir(parents=True)
            (unit / "cgroup.procs").write_text("".join(f"{p.pid}\n" for p in procs))
            lock = Path(d, "core-switch.lock")
            if held:  # an earlier install that did not finish left it
                lock.touch()
            body = "".join(
                shell_function(f)
                for f in (
                    "core_unit_pids",
                    "core_jobs_settle",
                    "core_unit_left",
                    "hold_core",
                )
            )
            script = (
                'user_ctl() { echo "$*" >> "$DIR/ctl"; case "$*" in *SubState*) echo dead ;;'
                " *ControlGroup*) echo /user.slice/app.slice/frostline-core.service ;; esac; }\n"
                + body.replace("/sys/fs/cgroup", d).replace(
                    "/etc/frostline/core-switch.lock", str(lock)
                )
                + "hold_core\n"
            )
            done = subprocess.run(
                [*BASH, "-uo", "pipefail", "-c", script],
                env={
                    "PATH": os.environ["PATH"],
                    "DIR": d,
                    "ACCOUNT": "me",
                    "PREFIX": "/opt/frostline",
                    "ACCOUNT_UID": str(os.getuid() if uid is None else uid),
                    "CORE_SETTLE_S": str(settle),
                    "CORE_END_S": "5",
                    "CORE_HOLD_SH": f'touch {lock}; echo "the lock is of $3"',
                    **{"KIT_SWITCH_PY": "", "ROOT_UID": "0"},
                    "CORE_JOBS_PY": code_of("CORE_JOBS_PY"),
                    # what the mark of the install says (test_an_install_that_goes_on_keeps_where_it_began)
                    **{"KITS": "/k", "old_kit": "/k/old", "LEGACY": "0"},
                    **{"KIT_ID": "new", "SELF_KIT": "/tmp/copy"},
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            ctl = Path(d, "ctl").read_text() if Path(d, "ctl").exists() else ""
            return done.returncode, ctl, done.stderr + done.stdout, lock.exists()

    def test_the_cores_own_cache_job_left_in_its_unit_is_ended(self) -> None:
        job = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py",
            "_cache-kick",
            "--retention",
        )
        rc, ctl, out, held = self.hold(job)
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)  # the switch goes on, the core held
        self.assertEqual(job.wait(timeout=10), -15)  # SIGTERM, by its pidfd
        self.assertIn(f"ended the core job left in its unit: {job.pid}", out)
        self.assertNotIn("start frostline-core.socket", ctl)
        # the front asks the lock whose core is stopped (canon/go/cli/local Client.held)
        self.assertIn(f"the lock is of {os.getuid()}\n", out)

    def test_the_cores_detached_cache_job_left_in_its_unit_is_ended(self) -> None:
        """12-23: `_cache-build` waits up to 30 minutes for a quiet machine to record what is left; nothing of a switch waits for it"""
        job = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py",
            "_cache-build",
            "--reorder-only",
        )
        rc, _, out, held = self.hold(job)
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)
        self.assertEqual(job.wait(timeout=10), -15)
        self.assertIn(f"ended the core job left in its unit: {job.pid}", out)

    def test_the_old_kits_page_prefetch_left_in_its_unit_is_ended(self) -> None:
        """lab 8 12-14: a warm start's `readahead.py replay-order` outlived the prefetch stop and refused the restart"""
        replay = self.spawn(
            "/opt/frostline-kits/k/stack/tools/readahead.py",
            "replay-order",
            "/var/lib/frostline/protected/readahead",
            "o1",
            "v1",
        )
        rc, _, out, held = self.hold(replay)
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)
        self.assertEqual(replay.wait(timeout=10), -15)
        self.assertIn(f"ended the core job left in its unit: {replay.pid}", out)

    def test_the_same_kit_again_ends_a_cache_build_that_runs_in_the_cores_unit(
        self,
    ) -> None:
        """12-23: an install was cut off, the first `up` asked for the shared cache, and the same install command again ended with rc 1:
        the build's phone was left in the core's unit. A build outside of it goes on (setup started it)"""
        tool = "/opt/frostline-kits/k/stack/tools/frostline.py"
        build = self.spawn(tool, "_cache-build", "--app", "x")
        phone = self.spawn(tool, "_supervise", "bgcache-20261223T142416")
        keyboard = self.spawn(tool, "_supervise", "kbd-20261223T142416")
        other = self.spawn(tool, "_supervise", "agent-20261223T142416-1-mine")
        kick = self.spawn(tool, "_cache-kick", "--retention")
        with tempfile.TemporaryDirectory() as d:
            unit = Path(d, "core")
            unit.mkdir()
            script = (
                'user_ctl() { echo "$UNIT"; }\n'
                + (
                    shell_function("core_unit_pids") + shell_function("build_in_core")
                ).replace("/sys/fs/cgroup", d)
                + "build_in_core\n"
            )
            for procs, there, found in (
                ([kick, build], "/core", True),
                ([phone], "/core", True),
                ([keyboard], "/core", True),
                ([kick, other], "/core", False),
                ([], "/core", False),
                ([build], "", False),  # no core here: a first install
            ):
                pids = "".join(f"{p.pid}\n" for p in procs)
                (unit / "cgroup.procs").write_text(pids)
                Path(d, "cgroup.procs").write_text(pids)
                done = subprocess.run(
                    [*BASH, "-uo", "pipefail", "-c", script],
                    env={"PATH": os.environ["PATH"], "UNIT": there},
                    timeout=20,
                )
                self.assertEqual(done.returncode == 0, found, (pids, there))
        start = pos('if [ "$UPGRADE" = 1 ] || build_in_core; then')
        self.assertLess(pos('doit "End the free warm-pool standbys"'), start)
        self.assertLess(start, pos('doit "Reconcile the background shared-cache job"'))

    def test_the_recorder_of_a_refused_start_left_in_its_unit_is_ended(self) -> None:
        """12-23: a start that iOS never came up for leaves `readahead.py trace` for 240 s, and people update just then"""
        trace = self.spawn(
            "/opt/frostline-kits/k/stack/tools/readahead.py",
            "trace",
            "/var/lib/frostline/protected/readahead/o1.order.marshal",
            "/var/lib/frostline/protected/readahead/.trace-1-ab.stop",
        )
        rc, _, out, held = self.hold(trace)
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)
        self.assertEqual(trace.wait(timeout=10), -15)
        self.assertIn(f"ended the core job left in its unit: {trace.pid}", out)

    def recorder(
        self, d: str, up: int, seconds: int = 120, before: list[str] | None = None
    ) -> subprocess.Popen[bytes]:
        """a page recorder that UP started, as frostline_core.readahead_start makes it; it ends by itself after SECONDS"""
        p = subprocess.Popen(
            [
                *(before or []),
                *(sys.executable, "-c", f"import time; time.sleep({seconds})"),
                "/opt/frostline-kits/k/stack/tools/readahead.py",
                *(
                    "trace",
                    f"{d}/o1.order.marshal",
                    f"{d}/.trace-1-ab.stop",
                    f"{d}/v1.marshal",
                ),
            ],
            stdin=subprocess.DEVNULL,
            env={**CLEAN_ENV, "FROSTLINE_READAHEAD_TRACE_PID": str(up)},
        )
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        threading.Thread(target=p.wait, daemon=True).start()
        return p

    def ended_up(self) -> int:
        """the number of an `up` that has ended"""
        up = subprocess.Popen(["true"], stdin=subprocess.DEVNULL)
        up.wait()
        return up.pid

    def test_the_recorder_of_a_phone_that_is_gone_is_ended_at_once(self) -> None:
        """12-23: an update stopped the core 8 s into somebody's `up`; its recorder held the switch for CORE_SETTLE_S, and the
        same `up` typed again was refused for half a minute"""
        with tempfile.TemporaryDirectory() as d:
            trace = self.recorder(d, self.ended_up())
            began = time.monotonic()
            rc, _, out, held = self.hold(trace, settle=20)
            took = time.monotonic() - began
        self.assertEqual((rc, held), (0, True), out)
        self.assertEqual(trace.wait(timeout=10), -15)
        self.assertIn(f"ended the core job left in its unit: {trace.pid}", out)
        self.assertLess(took, 10)

    def test_the_recorder_of_a_phone_that_runs_is_waited_for(self) -> None:
        """the `up` still runs, a supervisor started after the recorder, or the first screen was there (STOP): it ends by itself"""
        for phone in ("up", "supervisor", "first screen"):
            with self.subTest(phone), tempfile.TemporaryDirectory() as d:
                up = self.spawn("up").pid if phone == "up" else self.ended_up()
                trace = self.recorder(d, up, seconds=3)
                if phone == "supervisor":
                    self.spawn("/k/stack/tools/frostline.py", "_supervise", "s-1")
                if phone == "first screen":
                    Path(d, ".trace-1-ab.stop").touch()
                rc, _, out, held = self.hold(trace, settle=20)
                self.assertEqual((rc, held), (0, True), out)
                self.assertEqual(trace.wait(timeout=10), 0)  # not signalled
                self.assertNotIn("ended the core job", out)

    def test_the_stop_file_is_looked_for_where_the_recorder_sees_it(self) -> None:
        """an installed kit mounts the account's state folder in the account's namespace only: from the installer's side the
        recorder's folder is empty (the reader of #338 found it)"""
        apart = ["unshare", "-Urm", "sh", "-c"]
        if subprocess.run([*apart, "true"], capture_output=True).returncode:
            self.skipTest("no user namespace here")
        for first_screen in (True, False):
            with (
                self.subTest(first_screen=first_screen),
                tempfile.TemporaryDirectory() as d,
            ):
                real, seen = Path(d, "real"), Path(d, "seen")
                real.mkdir()
                seen.mkdir()
                if first_screen:
                    (real / ".trace-1-ab.stop").touch()
                trace = self.recorder(
                    str(seen),
                    self.ended_up(),
                    seconds=4,
                    before=[
                        *(*apart, 'mount --bind "$0" "$1"; shift; exec "$@"'),
                        *(str(real), str(seen)),
                    ],
                )
                line = Path(f"/proc/{trace.pid}/cmdline")
                while not line.read_bytes().startswith(sys.executable.encode()):
                    time.sleep(0.02)  # until it is the recorder
                rc, _, out, held = self.hold(trace, settle=20)
                self.assertEqual((rc, held), (0, True), out)
                self.assertEqual(trace.wait(timeout=10), 0 if first_screen else -15)

    def test_a_recorder_whose_folder_cannot_be_seen_is_waited_for(self) -> None:
        trace = self.recorder("/no/such/folder", self.ended_up(), seconds=3)
        rc, _, out, held = self.hold(trace, settle=20)
        self.assertEqual((rc, held), (0, True), out)
        self.assertEqual(trace.wait(timeout=10), 0)

    def test_nothing_else_is_ended_before_the_wait_is_over(self) -> None:
        """beside a gone phone's recorder: a cache job, and a recorder that does not say which `up` made it"""
        code, k = "import time; time.sleep(4)", "/k/stack/tools"
        kick = [sys.executable, "-c", code, f"{k}/frostline.py", "_cache-kick"]
        old = [sys.executable, "-c", code, f"{k}/readahead.py", "trace", "/r", "/s"]
        with tempfile.TemporaryDirectory() as d:
            others = [subprocess.Popen(c, env=CLEAN_ENV) for c in (kick, old)]
            for p in others:
                threading.Thread(target=p.wait, daemon=True).start()
            gone = self.recorder(d, self.ended_up())
            rc, _, out, _ = self.hold(gone, *others, settle=20)
        self.assertEqual(rc, 0, out)
        self.assertEqual([p.wait(timeout=10) for p in others], [0, 0])
        self.assertEqual(out.count("ended the core job"), 1, out)
        self.assertEqual(gone.wait(timeout=10), -15)

    def test_another_readahead_command_or_another_program_is_never_signalled(
        self,
    ) -> None:
        summary = self.spawn(
            "/opt/frostline-kits/k/stack/tools/readahead.py", "summary", "x"
        )
        other = self.spawn(
            "/opt/frostline-kits/k/stack/tools/other.py", "replay-order", "x"
        )
        rc, _, out, _ = self.hold(summary, other)
        self.assertEqual(rc, 1)
        self.assertIsNone(summary.poll())
        self.assertIsNone(other.poll())
        self.assertNotIn("ended the core job", out)

    def test_a_job_that_ends_within_the_wait_is_not_signalled(self) -> None:
        job = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(1)",
                "/k/stack/tools/frostline.py",
                "_cache-kick",
                "--retention",
            ]
        )
        threading.Thread(target=job.wait, daemon=True).start()
        rc, _, out, held = self.hold(job, settle=20)
        self.assertEqual(rc, 0, out)
        self.assertEqual(job.wait(timeout=10), 0)
        self.assertNotIn("ended the core job", out)

    def test_anything_else_left_refuses_with_the_old_core_back(self) -> None:
        other = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py", "_supervise", "s-1"
        )
        rc, ctl, out, held = self.hold(other)
        self.assertEqual(rc, 1)
        self.assertIsNone(other.poll())  # never signalled: not the core's own cache job
        self.assertFalse(held)  # nothing was switched: the lock is released
        self.assertIn("start frostline-core.socket", ctl)
        self.assertIn(f"  {other.pid} ", out)
        self.assertIn(
            "nothing was switched: the core's switch lock is released and its socket started again",
            out,
        )

    def test_a_cache_job_of_another_account_is_never_signalled(self) -> None:
        """SEC-2971 F2: the account's own jobs only (every uid of the process is the account's)"""
        job = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py",
            "_cache-kick",
            "--retention",
        )
        rc, ctl, out, held = self.hold(job, uid=os.getuid() + 1)
        self.assertEqual(rc, 1)
        self.assertIsNone(job.poll())
        self.assertNotIn("ended the core job", out)
        self.assertFalse(held)

    def test_a_cache_kick_word_without_the_kits_program_is_never_signalled(
        self,
    ) -> None:
        """SEC-2971 F2: `_cache-kick` must be an argument of the kit's own frostline.py"""
        job = self.spawn(
            "/opt/frostline-kits/k/stack/tools/other.py", "_cache-kick", "--retention"
        )
        rc, _, out, _ = self.hold(job)
        self.assertEqual(rc, 1)
        self.assertIsNone(job.poll())
        self.assertNotIn("ended the core job", out)

    def test_a_lock_already_there_stays_on_a_refusal_and_no_core_comes_back(
        self,
    ) -> None:
        """SEC-2971 F1: a lock an earlier install left (its kit may be half-switched) is kept on the hold's refusal, and the core's
        socket is not started"""
        other = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py", "_supervise", "s-1"
        )
        rc, ctl, out, held = self.hold(other, held=True)
        self.assertEqual(rc, 1)
        self.assertTrue(held)
        self.assertNotIn("start frostline-core.socket", ctl)
        self.assertIn(
            "the core's switch lock was already there (an earlier install did not finish): it stays",
            out,
        )
        self.assertIsNone(other.poll())

    def test_the_way_on_is_the_command_the_person_typed(self) -> None:
        """who came by `curl ... | bash` has no installer they know of, and get.sh takes its copy away: no path of it is printed"""
        lines = [x for x in INSTALL.splitlines() if "resumes)" in x]
        self.assertGreater(len(lines), 5)
        for line in lines:
            self.assertRegex(
                line, r"[Rr]un the same install command again \(it resumes\)"
            )

    def test_a_kept_lock_names_rerunning_the_installer_not_starting_the_socket(
        self,
    ) -> None:
        """12-14 (lab 7, #2971 proof): while the switch lock stays, both units' ConditionPathExists=! refuse every start, so the
        old recovery's "start frostline-core.socket" brought nothing back: the printed step is to end what is left and run the
        installer again"""
        other = self.spawn(
            "/opt/frostline-kits/k/stack/tools/frostline.py", "_supervise", "s-1"
        )
        rc, _, out, held = self.hold(other, held=True)
        self.assertEqual((rc, held), (1, True))
        self.assertIn("end it by the pid above (kill PID), then", out)
        self.assertIn(
            "run the same install command again: the core's switch lock stays until an install finishes, and no start of"
            " frostline-core.socket or .service runs while it is there",
            out,
        )
        self.assertNotIn("start frostline-core.socket", out)
        self.assertNotIn("clean --what=fdstore", out)

    def test_a_lock_already_there_is_kept_when_the_hold_goes_on(self) -> None:
        rc, _, out, held = self.hold(held=True)
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)

    def test_an_empty_unit_holds_at_once(self) -> None:
        rc, ctl, out, held = self.hold()
        self.assertEqual(rc, 0, out)
        self.assertTrue(held)
        self.assertEqual(
            ctl.splitlines()[:2],
            [
                "stop frostline-core.socket frostline-core.service",
                "show -P ControlGroup frostline-core.service",
            ],
        )


class TheAccountsDeviceNamespace(unittest.TestCase):
    """A kit that ships the launcher gets the account's own namespace; a kit without it runs the core directly."""

    def test_the_core_unit_always_runs_through_the_launcher(self) -> None:
        block = INSTALL[pos("install_user_units() {") :]
        block = block[: block.index("\n}\n")]
        at = block.index('[ "$f" = frostline-core.service ]; then')
        self.assertIn(
            "frostline_launch.py core --state %h/.local/state/frostline -- serve",
            block[at:],
        )
        self.assertLess(block.index("@PREFIX@"), at)

    def test_the_namespace_is_prepared_by_root_before_the_units_and_a_kit_without_it_is_refused(
        self,
    ) -> None:
        setup = INSTALL.index(
            'doit "The account\'s device namespace" bash "$PREFIX/install/userns-setup.sh"'
        )
        before = INSTALL[setup - 400 : setup]
        self.assertIn('-f "$PREFIX/stack/tools/frostline_launch.py"', before)
        self.assertIn("exit 1", before)
        self.assertLess(setup, INSTALL.index('doit "Frostline core service (user unit'))
        self.assertNotIn("USERNS_OK", INSTALL)

    def test_the_store_is_built_before_setup_and_published_after_the_self_test(
        self,
    ) -> None:
        build = INSTALL.index('frostline_store.py" build')
        setup = INSTALL.index('log "RUN frostline setup"')
        selftest = INSTALL.index('doit_soft "Self-test"')
        publish = INSTALL.index('publish --account "$ACCOUNT"', selftest)
        self.assertLess(build, setup)
        attach = INSTALL.index('frostline_store.py" attach --account "$ACCOUNT"')
        self.assertLess(
            build, attach
        )  # the account's view of the store exists before its namespace, and so its core, starts
        self.assertLess(
            attach, INSTALL.index('doit "Frostline core service (user unit')
        )
        self.assertLess(selftest, publish)
        self.assertIn("attach --account", INSTALL[publish : publish + 900])
        self.assertNotIn(" down --all", INSTALL[selftest : publish + 900])

    def publish_views(
        self,
        publish_rc: int = 0,
        app: str = "/app/Preferences.app",
        stop_rc: int = 0,
        tool: str = "def left_behind(trees):\n",
        kind: str = "pass",
        rc: int | None = None,
    ) -> list[str]:
        """The installer's publish_views, run by bash with every command it calls replaced by a recorder."""
        start = INSTALL.index("  publish_views() {")
        body = INSTALL[start : INSTALL.index("\n  }\n", start) + 5]
        script = (
            r"""
python3() { case "$*" in
  *STOP*) echo stop-worker >> "$CALLS"; return "$STOP_RC" ;;
  *"frostline_store.py publish"*) echo publish >> "$CALLS"; return "$PUBLISH_RC" ;;
  *"frostline_store.py attach"*) echo attach >> "$CALLS" ;;
esac; }
stop_old_cache_session() { echo "down-session OLD_STATE=[$OLD_STATE]" >> "$CALLS"; }
as_account() { case "$*" in *--release-stable*) echo release-stable >> "$CALLS" ;; *_cache-kick*) echo "kick ${!#}" >> "$CALLS" ;; *PASS*) [ -z "$APP" ] || echo "$KIND $APP" ;; esac; }
sleep() { echo sleep >> "$CALLS"; }
STOP_BG_PY=STOP BG_PASS_APP_PY=PASS ACCOUNT=me WRAP=/usr/local/bin/frostline OLD_STATE=/var/lib/old
"""
            + body
            + "\npublish_views\n"
        )
        with tempfile.TemporaryDirectory() as d:
            agent = Path(d, "frostline-agent")
            agent.mkdir()
            (agent / "bgcache.holder").write_text("{}")
            Path(d, "stack/tools").mkdir(parents=True)
            Path(d, "stack/tools/frostline_store.py").write_text(tool)
            calls = Path(d, "calls")
            calls.touch()
            done = subprocess.run(
                [*BASH, "-c", script],
                env={
                    **CLEAN_ENV,
                    "STATE": d,
                    "PREFIX": d,
                    "CALLS": str(calls),
                    "PUBLISH_RC": str(publish_rc),
                    "STOP_RC": str(stop_rc),
                    "APP": app,
                    "KIND": kind,
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
            want = publish_rc if rc is None else rc
            self.assertEqual(done.returncode, want, done.stderr)
            return calls.read_text().splitlines()

    def last_words(self, upgrade: int, by_folder: int) -> str:
        """what the installer says of the kit it leaves: `frostline update --rollback` gives it the previous kit as a folder"""
        start = pos("newver=$(python3 -I -c ")
        end = INSTALL.index("; fi\n", start) + len("; fi\n")
        script = (
            f"UPGRADE={upgrade} KIT_DIR={by_folder} curver=9.9.9 PREFIX=$1 G= B= D= N= OKM=+\n"
            + "older_tools() { :; }\n"  # test_install_older_tools
            + INSTALL[start:end]
        )
        with tempfile.TemporaryDirectory() as kit:
            Path(kit, "stack").mkdir()
            Path(kit, "stack/KIT-FILES.json").write_text('{"release": "9.9.8"}')
            done = subprocess.run(
                [*BASH, "-euo", "pipefail", "-c", script, "-", kit],
                env=CLEAN_ENV,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        return done.stdout

    def test_a_rollback_is_not_called_an_upgrade(self) -> None:
        self.assertEqual(
            self.last_words(1, 1),
            "+ Went back to 9.9.8  (from 9.9.9; your apps and their data are kept)\n",
        )
        self.assertEqual(
            self.last_words(1, 0),
            "+ Upgraded from 9.9.9 to 9.9.8  (your apps and their data are kept)\n",
        )
        self.assertEqual(self.last_words(0, 0), "")

    def test_publish_ends_the_installs_own_users_first_and_runs_once(self) -> None:
        self.assertEqual(
            self.publish_views(),
            [
                "stop-worker",
                "down-session OLD_STATE=[]",
                "release-stable",
                "publish",
                "attach",
                "kick /app/Preferences.app",
            ],
        )

    def test_this_kits_shared_cache_build_goes_on_and_is_not_started_again(
        self,
    ) -> None:
        """12-16 onboarding-2: stopping the build the first launch just started cost 20 s and the first up ran uncached"""
        self.assertEqual(
            self.publish_views(kind="build"), ["release-stable", "publish", "attach"]
        )

    def test_a_refused_publish_is_not_retried_and_the_stopped_pass_starts_again(
        self,
    ) -> None:
        calls = self.publish_views(publish_rc=1)
        self.assertEqual(calls.count("publish"), 1)
        self.assertNotIn("sleep", calls)
        self.assertNotIn("attach", calls)
        self.assertEqual(calls[-1], "kick /app/Preferences.app")

    def test_nothing_is_started_when_no_pass_was_running(self) -> None:
        self.assertEqual(self.publish_views(app="")[-1], "attach")

    def test_a_pass_that_will_not_stop_means_no_publish(self) -> None:
        self.assertEqual(self.publish_views(stop_rc=1, rc=1), ["stop-worker"])

    def test_a_rollback_to_a_publish_without_linked_keys_publishes_nothing(
        self,
    ) -> None:
        self.assertEqual(self.publish_views(tool="def publish(args):\n"), [])
        store = Path(__file__).resolve().parents[1] / "frostline_store.py"
        self.assertIn("\ndef left_behind(", store.read_text())

    def test_a_pass_is_restarted_only_while_it_runs_or_is_starting(self) -> None:
        code = re.search(r"^BG_PASS_APP_PY='(.*?)^'$", INSTALL, re.M | re.S)
        assert code is not None
        with tempfile.TemporaryDirectory() as d:
            agent = Path(d)
            (agent / "bgcache.json").write_text('{"app": "/app/Record.app"}')

            def app(*kit: str) -> str:
                return subprocess.run(
                    [sys.executable, "-I", "-c", code[1], d, *kit],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()

            self.assertEqual(app(), "")
            worker = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "input()",
                    "/opt/frostline-kits/k1/stack/tools/frostline.py",
                    "_cache-build",
                    "--app",
                    "/app/Argv.app",
                ],
                stdin=subprocess.PIPE,
            )
            try:
                (agent / "bgcache.starting").write_text(str(worker.pid))
                self.assertEqual(app(), "pass " + "/app/Record.app")
                (agent / "bgcache.starting").unlink()
                (agent / "bgcache.holder").write_text(f'{{"pid": {worker.pid}}}')
                self.assertEqual(app(), "pass " + "/app/Record.app")
                # a build queued behind an order pass
                (agent / "bgcache.want").write_text('{"app": "/app/Want.app"}')
                self.assertEqual(app(), "pass " + "/app/Want.app")
                # the update's first stop removed the record and the new kit's pass has not written one
                (agent / "bgcache.want").unlink()
                (agent / "bgcache.json").unlink()
                self.assertEqual(app(), "pass " + "/app/Argv.app")
                # this kit's own build (its frostline.py is under the kit) is told apart from another kit's
                self.assertEqual(app("/opt/frostline-kits/k1"), "build /app/Argv.app")
                self.assertEqual(app("/opt/frostline-kits/k0"), "pass /app/Argv.app")
            finally:
                worker.communicate(b"\n")
            self.assertEqual(app(), "")


if __name__ == "__main__":
    unittest.main()


class TheReplacedMachineJsonIsMountedAgain(unittest.TestCase):
    """lab 2 12-14: a same-kit reinstall's derive replaced the store's machine.json by a rename, the account's live namespace held the
    deleted file and every launch's bind of it failed. The attach after the build asks frostline-nsd to mount the new file there
    (frostline_store.refresh_namespace -> ns.refresh), so it must come after the build and not be the boot unit's --no-unit call."""

    def test_the_attach_that_refreshes_the_namespace_follows_the_build(self) -> None:
        build = pos('python3 -B "$PREFIX/stack/tools/frostline_store.py" build')
        attach = pos('doit "The account\'s view of the shared store"')
        self.assertLess(build, attach)
        line = INSTALL[attach : INSTALL.index("\n", attach)]
        self.assertIn("attach --account", line)
        self.assertNotIn("--no-unit", line)

    # The guard (root 12-15): the attach above is the one heal of a live namespace, so the store's machine.json may change only
    # where it follows. A second writer must run `frostline_store.py attach` after it, or every later launch is refused.
    CANON = Path(__file__).resolve().parents[3]

    def sources(self) -> dict[str, str]:
        out = {}
        for p in (self.CANON / "stack").rglob("*"):
            if p.suffix in (".py", ".sh") and "tests" not in p.parts and p.is_file():
                out[str(p.relative_to(self.CANON))] = p.read_text(errors="replace")
        for p in (self.CANON / "go").rglob("*.go"):
            if not p.name.endswith("_test.go"):
                out[str(p.relative_to(self.CANON))] = p.read_text(errors="replace")
        return out

    def test_only_derive_writes_machine_json(self) -> None:
        write = re.compile(
            r"machine\.json['\"]\)?\.write_(?:text|bytes)|(?:replace|rename)\([^)]*machine\.json|open\([^)]*machine\.json[^)]*['\"][wax]"
        )
        got = sorted(f for f, text in self.sources().items() if write.search(text))
        self.assertEqual(
            got,
            ["stack/tools/frostline_derive.py"],
            "a new writer of machine.json: run frostline_store.py attach after it",
        )

    def test_derive_runs_on_the_store_only_through_the_store_build(self) -> None:
        run = re.compile(r"/ ['\"]stack/tools/frostline_derive\.py['\"]\)")
        got = sorted(f for f, text in self.sources().items() if run.search(text))
        # setup is what `frostline_store.py build` runs on the store; update derives into the account's own state, never the store
        self.assertEqual(
            got,
            ["stack/tools/frostline_setup.py", "stack/tools/frostline_update.py"],
            "a new caller of derive: if it writes the store, run frostline_store.py attach after it",
        )
        build = re.compile(r"frostline_store\.py\"?\s+build\b")
        got = sorted(
            f
            for f, text in self.sources().items()
            if build.search(text) and not f.endswith("frostline_store.py")
        )
        self.assertEqual(
            got,
            ["stack/kit/install.sh"],
            "a new caller of the store build: run frostline_store.py attach after it",
        )


class TheCompilerLaneCopy(unittest.TestCase):
    """A4: --toolchain DIR copies the compiler lane to root's read-only folder. The lane is archived as its account (tar, links
    kept as links) and root unpacks the stream through TOOLCHAIN_UNPACK_PY: anything that would leave the lane refuses the copy."""

    def copy(self, src: Path, dest: Path) -> "subprocess.CompletedProcess[bytes]":
        tar = subprocess.run(
            ["tar", "-C", str(src), "--one-file-system", "-cf", "-", "."],
            capture_output=True,
            check=True,
        )
        return subprocess.run(
            [sys.executable, "-I", "-c", code_of("TOOLCHAIN_UNPACK_PY"), str(dest)],
            input=tar.stdout,
            capture_output=True,
            env=CLEAN_ENV,
        )

    def lane(self, root: Path) -> Path:
        src = root / "lane"
        (src / "tools" / "bin").mkdir(parents=True)
        (src / "tools" / "lib").mkdir()
        (src / "tools" / "bin" / "clang").write_text("#!/bin/sh\necho clang\n")
        (src / "tools" / "bin" / "clang").chmod(0o777)
        (src / "tools" / "lib" / "libx.so").write_text("lib")
        (src / "tools" / "lib" / "libx.so").chmod(0o666)
        (src / "tools" / "lib" / "setid").write_text("s")
        (src / "tools" / "lib" / "setid").chmod(0o6755)
        (src / "tools" / "bin" / "cc").symlink_to("clang")
        (src / "tools" / "bin" / "libdir").symlink_to("../lib")
        return src

    def test_a_lane_is_copied_read_only_with_its_inner_links(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, dest = self.lane(Path(d)), Path(d) / "dest"
            dest.mkdir()
            out = self.copy(src, dest)
            self.assertEqual(out.returncode, 0, out.stderr)
            modes = {
                str(p.relative_to(dest)): p.lstat().st_mode & 0o7777
                for p in dest.rglob("*")
                if not p.is_symlink()
            }
            self.assertEqual(
                modes,
                {
                    "tools": 0o755,
                    "tools/bin": 0o755,
                    "tools/lib": 0o755,
                    "tools/bin/clang": 0o755,
                    "tools/lib/libx.so": 0o644,
                    "tools/lib/setid": 0o755,
                },
            )
            self.assertEqual(os.readlink(dest / "tools/bin/cc"), "clang")
            self.assertEqual((dest / "tools/bin/libdir/libx.so").read_text(), "lib")

    def test_a_link_that_leaves_the_lane_refuses_the_copy(self) -> None:
        for name, target in (
            ("shadow", "/etc/shadow"),
            ("passwd", "/etc/passwd"),
            ("up", "../../../etc/passwd"),
            ("top", "../.."),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as d:
                src, dest = self.lane(Path(d)), Path(d) / "dest"
                dest.mkdir()
                (src / "tools" / name).symlink_to(target)
                out = self.copy(src, dest)
                self.assertNotEqual(out.returncode, 0)
                self.assertFalse(
                    os.path.lexists(dest / "tools" / name),
                    "the escaping link was not made",
                )
                for p in dest.rglob("*"):
                    if p.is_symlink():
                        self.assertTrue(
                            os.path.realpath(p).startswith(str(dest.resolve()) + "/"), p
                        )

    def test_the_trees_are_the_ones_the_lock_pins(self) -> None:
        lock = json.loads(
            (KIT.parents[2] / "runtime/arm-hello/hello.lock.json").read_text()
        )["compiler"]
        trees = re.search(r'^TOOLCHAIN_TREES="([^"]*)"$', INSTALL, re.M)
        assert trees
        want = sorted("/".join(Path(lock[k]).parts[:2]) for k in ("sdk", "clang", "ld"))
        self.assertEqual(sorted(trees.group(1).split()), want)
        self.assertEqual(len(lock["trees"]), 3)

    def test_a_fifo_refuses_the_copy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, dest = self.lane(Path(d)), Path(d) / "dest"
            dest.mkdir()
            os.mkfifo(src / "tools" / "pipe")
            self.assertNotEqual(self.copy(src, dest).returncode, 0)
            self.assertFalse(os.path.lexists(dest / "tools" / "pipe"))

    def built_lane(self, root: Path, runpath: str) -> Path:
        """A lane whose tool finds its library through runpath ({lane} is the lane's absolute path), as cctools/bin does."""
        src = root / "lane"
        lib, bin_ = src / "tools/cctools/lib", src / "tools/cctools/bin"
        lib.mkdir(parents=True)
        bin_.mkdir()
        (root / "f.c").write_text("int f(void) { return 7; }\n")
        (root / "t.c").write_text(
            "int f(void);\nint main(void) { return f() == 7 ? 0 : 1; }\n"
        )
        cc = ["cc", "-o"]
        subprocess.run(
            cc + [str(lib / "libf.so"), "-shared", "-fPIC", str(root / "f.c")],
            check=True,
        )
        subprocess.run(
            cc
            + [str(bin_ / "tool"), str(root / "t.c"), f"-L{lib}", "-lf"]
            + [f"-Wl,--enable-new-dtags,-rpath,{runpath.format(lane=src)}"],
            check=True,
        )
        return src

    def rewrite(self, part: Path, src: Path) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                code_of("TOOLCHAIN_RPATH_PY"),
                str(part),
                str(src),
                str(part),
                "tools/cctools",
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_runpath_into_the_lane_becomes_relative_and_is_logged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = self.built_lane(root, "{lane}/tools/cctools/lib")
            part = root / "part"
            shutil.copytree(src, part, symlinks=True)
            out = self.rewrite(part, src)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(
                out.stdout,
                f"runpath tools/cctools/bin/tool: {src}/tools/cctools/lib -> $ORIGIN/../lib\n",
            )
            shutil.rmtree(src)
            run = subprocess.run([str(part / "tools/cctools/bin/tool")], env=CLEAN_ENV)
            self.assertEqual(
                run.returncode, 0, "the tool finds its library with the lane gone"
            )
            again = self.rewrite(part, src)
            self.assertEqual(
                (again.returncode, again.stdout),
                (0, ""),
                "a relative runpath is left as it is",
            )

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_runpath_that_leaves_the_lane_refuses_the_copy(self) -> None:
        for runpath in (
            "/usr/lib/x86_64-linux-gnu",
            "/home/other/.local/lib",
            "{lane}/elsewhere/lib",
            "{lane}/tools/cctools/../../../lib",
            "$ORIGIN/../../../../lib",
            "$ORIGIN/../lib:/tmp/lib",
        ):
            with self.subTest(runpath=runpath), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                src = self.built_lane(root, runpath)
                part = root / "part"
                shutil.copytree(src, part, symlinks=True)
                before = (part / "tools/cctools/bin/tool").read_bytes()
                out = self.rewrite(part, src)
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertEqual((part / "tools/cctools/bin/tool").read_bytes(), before)

    def test_a_python_without_the_tarfile_fixes_copies_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, dest = self.lane(Path(d)), Path(d) / "dest"
            dest.mkdir()
            tar = subprocess.run(
                ["tar", "-C", str(src), "-cf", "-", "."],
                capture_output=True,
                check=True,
            )
            old = "import os, sys; del os.path.ALLOW_MISSING; code = sys.argv.pop(1); exec(compile(code, 'unpack', 'exec'))"
            out = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    old,
                    code_of("TOOLCHAIN_UNPACK_PY"),
                    str(dest),
                ],
                input=tar.stdout,
                capture_output=True,
                env=CLEAN_ENV,
            )
            self.assertNotEqual(out.returncode, 0)
            self.assertIn(b"June 2025 tarfile fixes", out.stderr)
            self.assertEqual(list(dest.iterdir()), [])

    def test_a_name_and_link_over_1024_bytes_refuse_the_copy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, dest = self.lane(Path(d)), Path(d) / "dest"
            dest.mkdir()
            deep = (
                src
                / "tools"
                / ("d" * 200)
                / ("e" * 200)
                / ("f" * 200)
                / ("g" * 200)
                / ("i" * 200)
            )
            deep.mkdir(parents=True)
            (deep / ("h" * 200)).write_text("x")
            out = self.copy(src, dest)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn(b"over 1024 bytes", out.stderr)

    def test_a_file_others_cannot_read_refuses_the_copy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, dest = self.lane(Path(d)), Path(d) / "dest"
            dest.mkdir()
            (src / "tools" / "lib" / "key").write_text("secret")
            (src / "tools" / "lib" / "key").chmod(0o600)
            out = self.copy(src, dest)
            self.assertNotEqual(out.returncode, 0)
            self.assertFalse(os.path.lexists(dest / "tools" / "lib" / "key"))

    def test_the_copy_goes_only_into_a_folder_of_root_closed_to_others(self) -> None:
        fn = shell_function("copy_toolchain")
        loop = fn[fn.index("  local d; for d in") : fn.index('  rm -rf -- "$part"')]
        for dest, ok in (
            (
                "/opt/frostline-toolchain",
                os.path.isdir("/opt")
                and os.stat("/opt").st_uid == 0
                and not os.stat("/opt").st_mode & 0o022
                and not os.path.islink("/opt"),
            ),
            ("/tmp/frostline-toolchain", False),  # root's, but others can write it
            (
                self.enterContext(tempfile.TemporaryDirectory())
                + "/frostline-toolchain",
                False,
            ),
        ):  # this account's own
            with self.subTest(dest=dest):
                out = subprocess.run(
                    ["bash", "-c", "f() {\n" + loop + "  return 0\n}\nf", "x"],
                    env={**CLEAN_ENV, "TOOLCHAIN_DEST": dest},
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(out.returncode == 0, ok, out.stderr)

    @staticmethod
    def dynamic(
        data: bytes,
    ) -> "tuple[tuple[int, int], list[tuple[int, int, int]], int]":
        """(the loader string's (offset, size), [(entry offset, tag, value)] of the dynamic section, the string table's offset)"""
        phoff = struct.unpack_from("<Q", data, 0x20)[0]
        phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
        loads, dyn, interp = [], (0, 0), (0, 0)
        for i in range(phnum):
            kind, _, off, vaddr, _, size = struct.unpack_from(
                "<IIQQQQ", data, phoff + i * phentsize
            )
            loads += [(vaddr, size, off)] if kind == 1 else []
            dyn = (off, size) if kind == 2 else dyn
            interp = (off, size) if kind == 3 else interp
        entries = [
            (o, *struct.unpack_from("<qQ", data, o))
            for o in range(dyn[0], dyn[0] + dyn[1], 16)
        ]
        strtab = next(v for _, t, v in entries if t == 5)
        strtab = next(
            off + strtab - v for v, size, off in loads if v <= strtab < v + size
        )
        return interp, entries, strtab

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_foreign_loader_a_library_by_path_or_shared_runpath_bytes_refuse_the_copy(
        self,
    ) -> None:
        def loader(data: bytearray, entries: list, strtab: int, interp: tuple) -> None:
            data[interp[0] : interp[0] + interp[1]] = b"/tmp/ld.so".ljust(
                interp[1], b"\0"
            )

        def by_path(data: bytearray, entries: list, strtab: int, interp: tuple) -> None:
            off, _, val = next(e for e in entries if e[1] == 1)
            rp = next(e for e in entries if e[1] in (15, 29))[2]
            struct.pack_into(
                "<Q", data, off + 8, rp
            )  # the needed library is now the runpath string: an absolute path

        def shared(data: bytearray, entries: list, strtab: int, interp: tuple) -> None:
            off, _, val = next(e for e in entries if e[1] == 1)
            rp = next(e for e in entries if e[1] in (15, 29))[2]
            text = data[strtab + rp : data.index(b"\0", strtab + rp)]
            struct.pack_into(
                "<Q", data, off + 8, rp + len(text) - 3
            )  # "lib", the runpath's last bytes: no slash in it

        for name, mutate, says in (
            ("loader", loader, "loader"),
            ("by path", by_path, "by path"),
            ("shared", shared, "shares"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                src = self.built_lane(root, "{lane}/tools/cctools/lib")
                part = root / "part"
                shutil.copytree(src, part, symlinks=True)
                tool = part / "tools/cctools/bin/tool"
                data = bytearray(tool.read_bytes())
                interp, entries, strtab = self.dynamic(bytes(data))
                mutate(data, entries, strtab, interp)
                tool.write_bytes(data)
                out = self.rewrite(part, src)
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn(says, out.stderr)
                self.assertEqual(
                    tool.read_bytes(), data, "a refused file is left as it was"
                )

    def test_the_runpath_rewrite_runs_on_roots_copy_before_it_is_moved_in(self) -> None:
        fn = shell_function("copy_toolchain")
        self.assertIn(
            'python3 -I -c "$TOOLCHAIN_RPATH_PY" "$part" "$src" "$TOOLCHAIN_DEST" $TOOLCHAIN_TREES',
            fn,
        )
        self.assertLess(
            fn.index("$TOOLCHAIN_UNPACK_PY"), fn.index("$TOOLCHAIN_RPATH_PY")
        )
        self.assertLess(
            fn.index("$TOOLCHAIN_RPATH_PY"),
            fn.index('mv -T -- "$part" "$TOOLCHAIN_DEST"'),
        )

    def test_the_copy_is_read_as_the_account_and_refuses_a_lane_not_its_own(
        self,
    ) -> None:
        fn = shell_function("copy_toolchain")
        self.assertIn(
            'as_user "$ACCOUNT" tar -C "$src" --one-file-system -cf - -- $TOOLCHAIN_TREES',
            fn,
        )
        self.assertIn('[ "$(stat -c %u -- "$src")" != "$ACCOUNT_UID" ]', fn)
        self.assertIn('[ -L "$src" ]', fn)
        self.assertIn(
            'rm -rf -- "$part"; echo', fn, "a refused copy leaves no partial tree"
        )
        self.assertLess(
            pos('doit "The kit prefix in /etc/frostline/home"'),
            pos('doit "The compiler lane in $TOOLCHAIN_DEST" copy_toolchain'),
        )


class TheRunnerFolderMovesOnce(unittest.TestCase):
    """4.38.39 and older keep the runner's state in a folder of another name, with STATE/launch a link to it. The update moves only
    that folder (matched by the sha256 of its name, which install.sh does not spell; here a sample name stands in for it) to
    STATE/launch, as each account: a check pass before the hold, the move after it."""

    OLD = "old-runner"
    WANT = hashlib.sha256(OLD.encode()).hexdigest()

    def run_move(
        self, state: Path, mode: str = "move"
    ) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            ["sh", "-c", code_of("MOVE_RUNNER_SH"), "sh", str(state), mode, self.WANT],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )

    def old_state(self, root: Path, link: bool = True) -> Path:
        st = root / "st"
        (st / self.OLD / "r" / "run-1").mkdir(parents=True)
        (st / self.OLD / "r" / "run-1" / "stderr.log").write_text("x")
        (st / "protected").mkdir()
        if link:
            (st / "launch").symlink_to(self.OLD)
        return st

    def tree(self, st: Path) -> list[str]:
        return sorted(str(p.relative_to(st)) for p in st.rglob("*"))

    def test_the_linked_folder_becomes_the_folder_and_a_rerun_is_quiet(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = self.old_state(Path(d))
            before = self.tree(st)
            self.assertEqual(self.run_move(st, "check").returncode, 0)
            self.assertEqual(self.tree(st), before, "the check moves nothing")
            self.assertEqual(self.run_move(st).returncode, 0)
            self.assertFalse((st / "launch").is_symlink())
            self.assertEqual((st / "launch/r/run-1/stderr.log").read_text(), "x")
            self.assertEqual(sorted(os.listdir(st)), ["launch", "protected"])
            out = self.run_move(st)
            self.assertEqual((out.returncode, out.stderr), (0, ""))

    def test_a_move_cut_after_the_link_went_or_never_linked_is_finished(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = self.old_state(Path(d), link=False)
            self.assertEqual(self.run_move(st).returncode, 0)
            self.assertEqual((st / "launch/r/run-1/stderr.log").read_text(), "x")
            self.assertEqual(sorted(os.listdir(st)), ["launch", "protected"])

    def test_a_dangling_link_of_the_old_name_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = Path(d) / "st"
            st.mkdir()
            (st / "launch").symlink_to(self.OLD)
            self.assertEqual(self.run_move(st).returncode, 0)
            self.assertEqual(os.listdir(st), [])

    def test_both_folders_are_left_as_they_are_and_said(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = self.old_state(Path(d), link=False)
            (st / "launch" / "r").mkdir(parents=True)
            before = self.tree(st)
            for mode in ("check", "move"):
                out = self.run_move(st, mode)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("both folders", out.stderr)
                self.assertEqual(self.tree(st), before)

    def test_a_name_whose_digest_differs_in_its_last_character_is_not_moved(
        self,
    ) -> None:
        near = self.WANT[:-1] + ("0" if self.WANT[-1] != "0" else "1")
        for link in (True, False):
            with self.subTest(link=link), tempfile.TemporaryDirectory() as d:
                st = self.old_state(Path(d), link=link)
                before = self.tree(st)
                out = subprocess.run(
                    [
                        "sh",
                        "-c",
                        code_of("MOVE_RUNNER_SH"),
                        "sh",
                        str(st),
                        "move",
                        near,
                    ],
                    capture_output=True,
                    text=True,
                    env=CLEAN_ENV,
                )
                self.assertEqual(self.tree(st), before, out.stderr)

    def test_a_launch_file_beside_the_old_folder_is_left_and_named_as_a_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = self.old_state(Path(d), link=False)
            (st / "launch").write_text("not a folder")
            before = self.tree(st)
            out = self.run_move(st)
            self.assertEqual(out.returncode, 0)
            self.assertIn("is not a folder", out.stderr)
            self.assertNotIn("both folders", out.stderr)
            self.assertEqual(self.tree(st), before)

    def test_a_box_with_nothing_old_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = Path(d)
            self.assertEqual(self.run_move(st).returncode, 0)
            self.assertEqual(os.listdir(st), [])
            (st / "launch" / "r").mkdir(parents=True)
            self.assertEqual(self.run_move(st).returncode, 0)
            self.assertTrue((st / "launch" / "r").is_dir())

    def test_an_account_that_never_had_frostline_has_nothing_to_move(self) -> None:
        # 12-23: a second account's first install was refused with "is not a folder of this account"
        with tempfile.TemporaryDirectory() as d:
            for st in (Path(d) / "frostline", Path(d) / ".local/state/frostline"):
                for mode in ("check", "move"):
                    with self.subTest(st=st, mode=mode):
                        out = self.run_move(st, mode)
                        self.assertEqual((out.returncode, out.stderr), (0, ""))
                        self.assertEqual(os.listdir(d), [], "nothing is made")

    def test_a_state_that_is_there_and_not_the_accounts_folder_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            (top / "file").write_text("x")
            (top / "gone").symlink_to("nowhere")
            (top / "real").mkdir()
            (top / "link").symlink_to("real")
            (top / "shut" / "frostline").mkdir(parents=True)
            (top / "shut").chmod(0)
            states = [
                top / "file",
                top / "file" / "frostline",
                top / "gone",
                top / "gone" / "frostline",
                top / "link",
            ]
            if os.getuid() != 0:  # root may look anywhere, and owns /etc
                states += [top / "shut" / "frostline", Path("/etc")]
            try:
                for st in states:
                    for mode in ("check", "move"):
                        with self.subTest(st=st, mode=mode):
                            out = self.run_move(st, mode)
                            self.assertEqual(out.returncode, 1)
                            self.assertIn("nothing was moved", out.stderr)
            finally:
                (top / "shut").chmod(0o700)

    def test_a_link_to_anything_but_the_old_folder_is_refused_and_nothing_moves(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            other = Path(d) / "member-b" / "state"
            (other / "launch" / "r" / "theirs").mkdir(parents=True)
            targets = (
                "/etc",
                str(other),
                str(other / "launch"),
                "../member-b/state/launch",
                "sub/../../member-b/state/launch",
                self.OLD + "/r",
                "protected",
                "gone",
                "a-file",
                "a-link",
                ".",
                "..",
                ".hidden",
                "launch",
            )
            for target in targets:
                for mode in ("check", "move"):
                    with self.subTest(target=target, mode=mode):
                        st = self.old_state(Path(d), link=False)
                        (st / "a-file").write_text("keep")
                        (st / ".hidden").mkdir()
                        (st / "sub").mkdir()
                        (st / "a-link").symlink_to(other / "launch")
                        (st / "launch").symlink_to(target)
                        before = self.tree(st)
                        out = self.run_move(st, mode)
                        self.assertNotEqual(out.returncode, 0)
                        self.assertIn("nothing was moved", out.stderr)
                        self.assertEqual(self.tree(st), before)
                        self.assertTrue((other / "launch" / "r" / "theirs").is_dir())
                        shutil.rmtree(st)

    def test_an_old_folder_that_is_a_link_or_a_state_that_is_a_link_is_refused(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            elsewhere = Path(d) / "big-disk"
            (elsewhere / "r").mkdir(parents=True)
            st = Path(d) / "st"
            st.mkdir()
            (st / self.OLD).symlink_to(elsewhere)
            (st / "launch").symlink_to(self.OLD)
            for mode in ("check", "move"):
                self.assertNotEqual(self.run_move(st, mode).returncode, 0)
            self.assertTrue((st / "launch").is_symlink() and (elsewhere / "r").is_dir())
            real = self.old_state(Path(d) / "real")
            (Path(d) / "via").symlink_to(real)
            self.assertNotEqual(self.run_move(Path(d) / "via").returncode, 0)
            self.assertTrue((real / "launch").is_symlink())

    def test_the_link_text_is_never_printed_raw(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = Path(d) / "st"
            st.mkdir()
            (st / "launch").symlink_to("x\x1b]0;owned\x07\nNext: run rm -rf")
            out = self.run_move(st, "check")
            self.assertNotEqual(out.returncode, 0)
            self.assertNotIn("\x1b", out.stderr)
            self.assertNotIn("\x07", out.stderr)
            self.assertEqual(out.stderr.count("\n"), 1, out.stderr)

    def test_every_account_is_checked_before_the_hold_and_moved_after_it(self) -> None:
        check = pos(
            'DOIT_NEXT="as the account named above, fix its runner folder, then this installer again (the core was not touched)"'
            ' doit "Check each account\'s runner folder" move_runner_state check'
        )
        self.assertIn("DOIT_RC=3", INSTALL[INSTALL.rindex("\n", 0, check) : check])
        self.assertLess(
            check, pos('doit "Hold the Frostline core for the switch" hold_core')
        )
        self.assertLess(
            check, pos('doit "End the free warm-pool standbys" stop_free_standbys')
        )
        self.assertLess(
            pos('doit "Hold the Frostline core for the switch" hold_core'),
            pos('doit "Move the runner folder to STATE/launch" move_runner_state move'),
        )
        fn = shell_function("move_runner_state")
        self.assertIn("guard_accounts", fn)
        self.assertIn(
            'as_user "$acct" sh -c "$MOVE_RUNNER_SH" sh "$st" "$1" "$OLD_RUNNER_SHA256"',
            fn,
        )
        code = code_of("MOVE_RUNNER_SH")
        self.assertIn('[ -O "$st" ]', code)
        self.assertIn('[ -O "$o" ]', code)

    def test_the_old_name_is_one_digest_in_the_installer_and_nsd(self) -> None:
        sha = re.search(r"^OLD_RUNNER_SHA256=([0-9a-f]{64})$", INSTALL, re.M)
        assert sha
        nsd = (KIT.parent / "tools" / "frostline_nsd.py").read_text()
        got = re.search(r'^OLD_RUNNER_DIR_SHA256 = \(?\s*"([0-9a-f]{64})"', nsd, re.M)
        assert got
        self.assertEqual(got.group(1), sha.group(1))
