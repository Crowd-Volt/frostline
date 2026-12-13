"""The installer's handling of the box service (frostline-core).

It is held for the whole kit switch by a lock the units and the core honor, released
and started only on the new kit, as the installing account's own user service."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2] / "kit"
GO = Path(__file__).resolve().parents[3] / "go"
LOCK = "/etc/frostline/core-switch.lock"
INSTALL = (KIT / "install.sh").read_text()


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
            ["bash", "-c", script], capture_output=True, text=True, timeout=30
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
                    "bash",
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

    def units(self, arbiter: bool) -> tuple[list[str], list[str]]:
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
                'user_ctl() { echo "user $*" >> "$log"; }\n'
                + body
                + "log=$1 PREFIX=$2 STATE=$3 USERNS_OK=1; install_user_units\n"
            )
            log = root / "log"
            log.write_text("")
            done = subprocess.run(
                [
                    "bash",
                    "-euo",
                    "pipefail",
                    "-c",
                    script,
                    "-",
                    str(log),
                    str(kit),
                    str(root),
                ],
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
            hold.index(f"install -o root -g root -m 0644 /dev/null {LOCK}"),
        )
        # the lock first, then stopped, socket included, whether it was running or not (no is-active condition)
        stop = INSTALL[pos("hold_core() {") :].split("\n", 1)[0]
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
        # a refused switch (store crossing) is before the hold: it has no lock to give back (the third is uninstall's)
        self.assertEqual(len(re.findall(re.escape(f"rm -f {LOCK}"), INSTALL)), 3)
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


class FreeStandbysAndAPinnedCore(unittest.TestCase):
    """root 12-13 (lab 8): a free standby's supervisor runs in the core's unit, so the hold's stop left it there and the core's
    restart failed ("Job failed"), the core left down. The installer ends free standbys before the hold, and a core unit that
    still holds processes fails the install closed with the cause and the recovery, killing nothing."""

    def stop(
        self, rows: list[dict[str, object]], left: str = ""
    ) -> tuple[int, list[str], str]:
        """run stop_free_standbys with the account's front replaced -> (rc, the front's argv, stderr)"""
        start = pos("FREE_STANDBYS_PY='") + len("FREE_STANDBYS_PY='")
        code = INSTALL[start : INSTALL.index("'\n", start)]
        listing = INSTALL[pos("free_standbys() {") :].split("\n", 1)[0]
        with tempfile.TemporaryDirectory() as d:
            calls, again = Path(d, "calls"), Path(d, "again")
            calls.touch()
            script = (
                'as_user() { shift; while [ "${1#*=}" != "$1" ]; do shift; done; shift 2; echo "$*" >> "$CALLS"\n'
                '  case "$*" in *"device list"*) if [ -e "$AGAIN" ]; then echo "$LEFT"; else touch "$AGAIN"; echo "$ROWS"; fi ;; esac; }\n'
                + listing
                + "\n"
                + shell_function("stop_free_standbys")
                + "stop_free_standbys\n"
            )
            done = subprocess.run(
                ["bash", "-uo", "pipefail", "-c", script],
                env={  # nothing of the caller's (BASH_ENV would source a bashrc into `bash -u`)
                    "PATH": os.environ["PATH"],
                    "FREE_STANDBYS_PY": code,
                    "CALLS": str(calls),
                    "AGAIN": str(again),
                    "ROWS": "noise\n" + json.dumps({"devices": rows}),
                    "LEFT": left,
                    "RUN_ACCOUNT": "me",
                    "RUN_UID": "1000",
                    "WRAP": "/usr/local/bin/frostline",
                },
                capture_output=True,
                text=True,
                timeout=60,
            )
            return done.returncode, calls.read_text().splitlines(), done.stderr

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
                    "device": "a-3",
                    "state": "ready",
                    "internal": False,
                    "session": "s-3",
                },
                {
                    "device": "bgcache",
                    "state": "standby",
                    "internal": True,
                    "session": "s-4",
                },
                {
                    "device": "a-5",
                    "state": "standby",
                    "internal": False,
                    "session": "s 5;x",
                },
                {"device": "a-6", "state": "standby", "internal": False},
            ]
        )
        self.assertEqual(rc, 0, err)
        front = "/usr/local/bin/frostline"
        self.assertEqual(
            calls,
            [
                f"{front} device list",
                f"{front} --device a-2 down --session s-2 --only-unclaimed",
                f"{front} device list",
            ],
        )

    def test_no_core_answering_ends_nothing(self) -> None:
        rc, calls, _ = self.stop([])
        self.assertEqual(rc, 0)
        self.assertEqual([c for c in calls if " down" in c], [])

    def test_a_standby_still_up_fails_while_the_core_answers(self) -> None:
        still = json.dumps(
            {"devices": [{"device": "a-2", "state": "standby", "session": "s-2"}]}
        )
        rc, _, err = self.stop(
            [{"device": "a-2", "state": "standby", "session": "s-2"}], left=still
        )
        self.assertEqual(rc, 1)
        self.assertIn("a-2 s-2", err)
        self.assertIn("frostline --device D down", err)

    def test_the_stop_comes_before_every_stop_of_the_core(self) -> None:
        stop = pos('doit "End the free warm-pool standbys" stop_free_standbys')
        for later in (
            'doit "Hold the Frostline core for the switch"',
            'doit "Stop the running Frostline (once: unversioned kit)"',
            'doit "A fresh device namespace for $ACCOUNT"',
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
                ["bash", "-uo", "pipefail", "-c", script],
                env={"PATH": os.environ["PATH"]},  # nothing of the caller's (BASH_ENV)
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
        self.assertIn("then run this installer again (it resumes)", err)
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
        self.assertLess(
            units.index("core_unit_left || return 1"),
            units.index("rm -f /etc/frostline/core-switch.lock"),
        )
        self.assertIn(
            "user_ctl restart frostline-core.service || { core_unit_left failed; return 1; }",
            units,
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
as_account() { case "$*" in *--release-stable*) echo release-stable >> "$CALLS" ;; *_cache-kick*) echo "kick ${!#}" >> "$CALLS" ;; *PASS*) echo "$APP" ;; esac; }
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
                ["bash", "-c", script],
                env={
                    **os.environ,
                    "STATE": d,
                    "PREFIX": d,
                    "CALLS": str(calls),
                    "PUBLISH_RC": str(publish_rc),
                    "STOP_RC": str(stop_rc),
                    "APP": app,
                },
                capture_output=True,
                text=True,
            )
            want = publish_rc if rc is None else rc
            self.assertEqual(done.returncode, want, done.stderr)
            return calls.read_text().splitlines()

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

            def app() -> str:
                return subprocess.run(
                    [sys.executable, "-I", "-c", code[1], d],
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
                    "_cache-build",
                    "--app",
                    "/app/Argv.app",
                ],
                stdin=subprocess.PIPE,
            )
            try:
                (agent / "bgcache.starting").write_text(str(worker.pid))
                self.assertEqual(app(), "/app/Record.app")
                (agent / "bgcache.starting").unlink()
                (agent / "bgcache.holder").write_text(f'{{"pid": {worker.pid}}}')
                self.assertEqual(app(), "/app/Record.app")
                # a build queued behind an order pass
                (agent / "bgcache.want").write_text('{"app": "/app/Want.app"}')
                self.assertEqual(app(), "/app/Want.app")
                # the update's first stop removed the record and the new kit's pass has not written one
                (agent / "bgcache.want").unlink()
                (agent / "bgcache.json").unlink()
                self.assertEqual(app(), "/app/Argv.app")
            finally:
                worker.communicate(b"\n")
            self.assertEqual(app(), "")


if __name__ == "__main__":
    unittest.main()
