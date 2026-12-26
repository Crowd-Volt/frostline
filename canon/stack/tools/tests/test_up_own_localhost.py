"""Whose localhost an app has: `up --own-localhost`, `up --machine-localhost`, the account's file, then the default (frostline_config). `up` writes
the answer as a variant token, launch.py passes it to the tree's launcher, a recipe never replays it, and no warm standby that has another answers.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_own_localhost"""

import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_config as FC  # noqa: E402
import frostline_core as core  # noqa: E402
import frostline_forward as FWD  # noqa: E402
import frostline_forward_lease as FL  # noqa: E402
import frostline_human as H  # noqa: E402
import frostline_warm_pool as WP  # noqa: E402
from frostline_commands import lifecycle, up_effects  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

SPEC = importlib.util.spec_from_file_location(
    "launch_own_localhost_under_test", TOOLS.parent / "runner/launch.py"
)
assert SPEC is not None and SPEC.loader is not None
launch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launch)


class NoStart(Exception):
    pass


class OwnLocalhost(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for patch in (
            mock.patch.dict(os.environ, {"HOME": folder.name}),
            mock.patch.object(FL, "NFT", sys.executable),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self) -> None:
        """what the help tells a person to do for all launches of the account"""
        file = Path(os.path.expanduser(FC.OWN_LOCALHOST_FILE))
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()

    def variant(self, **given: bool) -> str:
        a = argparse.Namespace(variant="lean", **given)
        host = mock.Mock(DEVICE_SETTING_FLAGS=(), Fail=lambda *w, **_: NoStart(*w))
        up_effects.staged_variant(a, host, [])
        return str(a.variant)

    def test_an_app_shares_the_machines_localhost_unless_somebody_asks(self) -> None:
        self.assertFalse(FC.OWN_LOCALHOST, "as in Apple's simulator")
        self.assertEqual(self.variant(), "lean")
        self.assertEqual(self.variant(own_localhost=True), "lean+ownlocalhost")
        self.assertEqual(self.variant(machine_localhost=True), "lean+machinelocalhost")
        self.ask()
        self.assertEqual(self.variant(), "lean+ownlocalhost")
        self.assertEqual(self.variant(own_localhost=True), "lean+ownlocalhost")
        self.assertEqual(self.variant(machine_localhost=True), "lean+machinelocalhost")

    def test_one_line_turns_the_default(self) -> None:
        with mock.patch.object(FC, "OWN_LOCALHOST", True):
            self.assertEqual(self.variant(), "lean+ownlocalhost")
            self.assertEqual(
                self.variant(machine_localhost=True), "lean+machinelocalhost"
            )
            self.assertTrue(FC.own_localhost(()))

    def test_a_file_that_cannot_be_looked_for_counts_as_there(self) -> None:
        self.assertFalse(FC.account_own_localhost())
        (self.home / ".config").write_text("a file where a folder should be")
        self.assertFalse(FC.account_own_localhost())
        with mock.patch.object(os, "lstat", side_effect=PermissionError):
            self.assertTrue(FC.account_own_localhost())

    def test_without_nftables_only_the_one_who_asks_is_refused(self) -> None:
        with mock.patch.object(FL, "NFT", "/nonexistent/nft"):
            self.assertEqual(self.variant(), "lean")
            self.assertEqual(
                self.variant(machine_localhost=True), "lean+machinelocalhost"
            )
            with self.assertRaisesRegex(NoStart, "needs nftables.*was not started"):
                self.variant(own_localhost=True)
            self.ask()
            with self.assertRaisesRegex(NoStart, "needs nftables"):
                self.variant()

    def launch(self, app: str | None = "A", **given: object) -> str:
        """the variant of `up APP`; ours=True: a launch that Frostline makes by itself; script=True: one of a script or an agent;
        copy: that of a build which starts from it; build: what the core filed for this launch"""
        ours, script = given.pop("ours", False), given.pop("script", False)
        copy, build = given.pop("copy", None), given.pop("build", "")
        a = argparse.Namespace(variant=None, app=app, **given)
        host = mock.Mock(DEVICE_SETTING_FLAGS=(), Fail=lambda *w, **_: NoStart(*w))
        host.H.RECIPE_READ_ONLY = script
        host.CFG.protected = self.home / "protected"  # not there on a new machine
        host.readahead_key = lambda app: Path(app).name
        with (
            mock.patch.object(H, "OWN_COPY", copy),
            mock.patch.object(H, "FILED_BUILD", build),
            mock.patch.object(
                up_effects,
                "execute",
                lambda ua, host: up_effects.staged_variant(ua, host, []),
            ),
        ):
            if ours:
                with mock.patch.object(lifecycle, "_launch_args", return_value=a):
                    lifecycle.up_step(argparse.Namespace(phase="run"), host)
            else:
                up_effects.execute(a, host)
        return a.variant or ""

    def test_a_launch_of_our_own_gives_an_app_no_more_than_the_person_did(self) -> None:
        self.assertEqual(self.launch(ours=True), "", "nobody has said anything")
        self.assertEqual(os.listdir(self.home), [])
        self.assertEqual(self.launch(own_localhost=True), "ownlocalhost")
        self.assertEqual(self.launch(ours=True), "ownlocalhost")
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "and the next one")
        self.assertEqual(self.launch("B", ours=True), "", "another app")
        with mock.patch.object(up_effects.os.path, "lexists", return_value=False):
            self.assertEqual(self.launch(ours=True), "", "noted a moment later")
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "and not taken away")
        self.assertEqual(self.launch(), "", "the person's latest word")
        self.assertEqual(self.launch(ours=True), "")
        self.ask()
        self.assertEqual(self.launch(), "ownlocalhost")
        shutil.rmtree(self.home / ".config")  # one account's file, another's pass
        self.assertEqual(self.launch(ours=True), "ownlocalhost")
        self.assertEqual(self.launch(machine_localhost=True), "machinelocalhost")
        self.assertEqual(self.launch(ours=True), "")

    def test_a_device_that_stands_in_for_another_says_nothing_about_the_app(
        self,
    ) -> None:
        """A fork, a restart, Safari in an app's place: the core tells it whose localhost the other one had, and marks it."""
        self.launch(own_localhost=True)
        self.assertEqual(self.launch(_stands_in=True), "", "a fork of an open device")
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "the note stays")
        self.launch()
        self.assertEqual(
            self.launch(_stands_in=True, own_localhost=True), "ownlocalhost"
        )
        self.assertEqual(self.launch(ours=True), "", "and none is made")

    def test_the_start_of_a_build_from_its_copy_says_nothing_about_the_name(
        self,
    ) -> None:
        """An `up --state` starts the run's own build although another app has its name by now: the note is that app's."""
        copy = ("/its/own/copy", "0" * 64)
        self.launch(own_localhost=True)
        self.assertEqual(self.launch(copy=copy), "", "nobody asked for a wall")
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "the note stays")
        self.launch()
        self.assertEqual(self.launch(copy=copy, own_localhost=True), "ownlocalhost")
        self.assertEqual(self.launch(ours=True), "", "and none is made")

    def test_the_start_of_a_build_that_was_moved_aside_says_nothing_about_the_name(
        self,
    ) -> None:
        """Two apps with one folder name: while the `up` of the first waits in line, the second is filed, and the first's folder is moved
        aside (appstore.aside). The note under the name is the second's from then on."""
        name = self.home / "apps" / "Runner.app"

        def filed() -> str:
            name.mkdir(parents=True)
            now = name.stat()
            return f"{now.st_ino:x}-{now.st_ctime_ns:x}"

        first = filed()
        aside = name.parent / f".removed-{first}"
        aside.mkdir()
        name.rename(aside / name.name)
        app, second = str(name), filed()
        self.launch(app, build=second, own_localhost=True)
        self.assertEqual(self.launch(app, build=first), "", "nobody asked for a wall")
        self.assertEqual(self.launch(app, ours=True), "ownlocalhost", "the note stays")
        self.assertEqual(self.launch(app, build=second), "")
        self.launch(app, build=first, own_localhost=True)
        self.assertEqual(self.launch(app, ours=True), "", "and none is made")
        # and when its folder is gone, too: that start is refused only later, by its copy
        self.launch(app, build=second, own_localhost=True)
        shutil.rmtree(aside)
        self.assertEqual(self.launch(app, build=first), "")
        self.assertEqual(self.launch(app, ours=True), "ownlocalhost", "it stays")

    def test_a_launch_of_our_own_is_no_word_about_the_app(self) -> None:
        """With the account's file each launch has a wall, ours too. When the file is gone, the next one of ours is open again."""
        self.ask()
        self.assertEqual(self.launch(ours=True), "ownlocalhost")
        shutil.rmtree(self.home / ".config")
        self.assertEqual(self.launch(ours=True), "")

    def test_a_phone_made_ready_has_what_the_ended_one_had(self) -> None:
        """A `down` leaves one behind that starts at once. No app runs in it before somebody takes it, so it says nothing about the app."""
        for word, want in (
            ("ownlocalhost", "ownlocalhost"),
            ("machinelocalhost", "machinelocalhost"),
            ("device", ""),
        ):
            was: dict[str, object] = {"variant": word, "app": {"source": "A"}}
            for ours in (True, False):
                with self.subTest(word=word, ours=ours):
                    self.launch(own_localhost=True)
                    self.assertEqual(self.ready(was, ours), want)
                    self.assertEqual(self.launch(ours=True), "ownlocalhost", "it stays")
                    self.launch()
                    self.assertEqual(self.ready(was, ours), want)
                    self.assertEqual(self.launch(ours=True), "", "and none is made")
        self.ask()
        self.assertEqual(self.ready({"variant": "device"}, ours=True), "ownlocalhost")

    def ready(self, was: dict[str, object], ours: bool) -> str:
        """the variant of the phone that is made ready after the one with the record WAS"""
        return self.launch(
            "/its/own/copy/of/A.app", ours=ours, standby=True, **{"_was": was}
        )

    def claim(
        self, ready: str, app: str = "A", by_name: bool = False, **given: object
    ) -> tuple[str, bool]:
        """(whose localhost the device has that `up APP` gets where a phone with the variant READY stands, whether it took that one).
        The steps of a claim are test_warm_pool_auto's and test_warm_pool_r2's: here it is only the localhost."""
        ours = given.pop("ours", False)
        a = argparse.Namespace(app=app, variant=None, _by_frostline=ours, **given)
        if by_name:  # a claim comes before the launch looks its app up
            a.app, a.target = None, "the app " + app
        with (
            mock.patch.object(core.CFG, "protected", self.home / "protected"),
            mock.patch.object(core, "readahead_key", lambda app: app),
            mock.patch.object(core, "_resolve_caller_app", lambda _a, name: name[-1]),
        ):
            if core._claim_localhost(a, {"variant": ready}) is None:
                core._claimed_localhost(a, app)
                return ready, True
        return self.launch(app, ours=ours, **given), False

    def test_whoever_takes_a_ready_phone_has_what_a_start_would_give(self) -> None:
        walled, open_ = "standby+ownlocalhost", "standby+device"
        self.assertEqual(self.claim(open_), (open_, True))
        self.assertEqual(self.claim(walled), ("", False), "nobody asked for a wall")
        self.launch(own_localhost=True)  # and then `down`, which makes one ready
        self.assertEqual(
            self.claim(open_, ours=True), ("ownlocalhost", False), "a flow's launchApp"
        )
        self.assertEqual(self.claim(walled, ours=True), (walled, True))
        self.assertEqual(self.claim(open_, "B", ours=True), (open_, True))
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "the note stays")
        self.assertEqual(self.claim(open_), (open_, True), "the person's latest word")
        self.assertEqual(self.launch(ours=True), "")
        self.ask()
        self.assertEqual(self.claim(open_), ("ownlocalhost", False))
        self.launch(machine_localhost=True)
        self.assertEqual(self.claim(walled), (walled, True))
        shutil.rmtree(self.home / ".config")
        self.assertEqual(self.launch(ours=True), "ownlocalhost", "said by the claim")

    def test_a_claim_by_the_apps_name_is_one_of_that_app(self) -> None:
        self.launch(own_localhost=True)
        self.assertEqual(
            self.claim("standby+device", ours=True, by_name=True),
            ("ownlocalhost", False),
        )
        self.assertEqual(
            self.claim("standby+device", by_name=True), ("standby+device", True)
        )
        self.assertEqual(self.launch(ours=True), "", "the person's latest word")

    def test_a_script_takes_no_wall_away_that_a_person_asked_for(self) -> None:
        self.launch(own_localhost=True)
        self.assertEqual(self.launch(script=True), "", "its own device")
        self.assertEqual(self.launch(ours=True), "ownlocalhost")

    def flow(self, record: dict[str, object] | None, app: str) -> str:
        """the variant of the device that a flow's launchApp starts where RECORD is the last session"""
        seen: list[str] = []

        def execute(a: argparse.Namespace, host: Host) -> dict[str, object]:
            a.variant = a.variant or ""
            up_effects.staged_variant(a, host, [])
            seen.append(a.variant)
            return {"ok": False, "error": "caught"}

        with (
            mock.patch.object(core, "read_session", return_value=record),
            mock.patch.object(core.CFG, "protected", self.home / "protected"),
            mock.patch.object(up_effects, "execute", execute),
            self.assertRaisesRegex(core.StepFailed, "caught"),
        ):
            core._flow_step(
                None,
                {"cmd": "launchApp", "arg": {}},
                self.home,
                {"launch_selection": {"app": app, "bundle_id": "x.y"}},
            )
        return seen[0]

    def test_a_flow_starts_an_ended_device_again_with_its_own_localhost(self) -> None:
        """The wall is the device's, not the app's last launch's: two devices with one app."""
        app, other = str(self.home / "A.app"), str(self.home / "B.app")

        def ended(variant: str) -> dict[str, object]:
            return {
                "id": "s1",
                "state": "ended",
                "variant": variant,
                "app": {"source": app},
            }

        for note in (False, True):
            if note:
                key = core.readahead_key(app)
                up_effects.note_own_localhost(
                    self.home / "protected" / "own-localhost" / key
                )
            for variant, want in (
                ("lean+ownlocalhost", "ownlocalhost"),
                ("lean+machinelocalhost", "machinelocalhost"),
                ("lean", ""),
            ):
                with self.subTest(note=note, variant=variant):
                    self.assertEqual(self.flow(ended(variant), app), want)
            with self.subTest("another app, or no device before", note=note):
                self.assertEqual(
                    self.flow(ended("ownlocalhost"), other), "ownlocalhost"
                )
                self.assertEqual(self.flow(None, app), "ownlocalhost" if note else "")
                self.assertEqual(
                    self.flow({**ended("lean"), "app": {"source": other}}, app),
                    "ownlocalhost" if note else "",
                    "an open device of another app does not open this one",
                )

    def test_a_flow_does_not_open_another_app_of_the_same_name(self) -> None:
        """A ran on the device and ended; since then B was filed as Runner.app too. The flow starts B, and the ended device's word was about A."""
        name = self.home / "Runner.app"
        name.mkdir()
        (name / "Info.plist").write_text(
            '<plist version="1.0"><dict><key>CFBundleIdentifier</key>'
            "<string>dev.test.b</string></dict></plist>"
        )
        app = str(name)

        def ended(variant: str, bundle: str) -> dict[str, object]:
            ran = {"source": app, "bundle_id": bundle}
            return {"id": "s1", "state": "ended", "variant": variant, "app": ran}

        notes = self.home / "protected" / "own-localhost"
        up_effects.note_own_localhost(notes / core.readahead_key(app))
        for variant in ("lean", "lean+machinelocalhost"):
            with self.subTest(variant):
                self.assertEqual(
                    self.flow(ended(variant, "dev.test.a"), app), "ownlocalhost"
                )
                self.assertNotIn(
                    "ownlocalhost", self.flow(ended(variant, "dev.test.b"), app)
                )
        shutil.rmtree(notes)
        self.assertEqual(self.flow(ended("lean", "dev.test.a"), app), "")
        self.ask()  # a wall for every launch of the account
        self.assertEqual(
            self.flow(ended("lean+machinelocalhost", "dev.test.a"), app),
            "ownlocalhost",
        )

    # Each place of the Python code that starts a device, as the code itself names them, and what asks there whether the wall of an app that
    # a person walled is still there. The Go code has its own list (canon/go/archtest/device_starts_test.go).
    STARTS = {
        "frostline_commands/lifecycle.py up_step": "core",  # every up that the Go core serves
        "frostline_commands/up.py run": "core",
        "frostline_commands/up_effects.py execute": "core",
        "frostline_core.py _launch_up": "ours",
        "frostline_commands/lifecycle.py _warm_launch": "ours",
        "frostline_core.py cmd_cache_build": "ours",
        "frostline_core.py _ls_prep_once": "ours",
        "frostline_core.py _own_apps_make": "ours",
        "frostline_core.py _prewarm_up": "ours",
        "frostline_core.py once": "ours",
        "frostline_core.py _run_up": "ours",
        "frostline_core.py _bg_keyboard": "ours",
        "frostline_exec.py device_session": "ours",
        "frostline_core.py _flow_step": "flow",
        "frostline_commands/lifecycle.py _cmd_test": "account",
        "frostline_warm_pool.py _pool_refill_once": "no app",
    }

    def starts(self) -> set[str]:
        doors = {"_launch_up", "launch_up", "_up_request", "_run_up"}
        found = set()

        def walk(node: ast.AST, where: str, file: str) -> None:
            for child in ast.iter_child_nodes(node):
                name = child.name if isinstance(child, ast.FunctionDef) else where
                if isinstance(child, ast.Call):
                    called = getattr(child.func, "attr", getattr(child.func, "id", ""))
                    of = getattr(getattr(child.func, "value", None), "id", "")
                    if called in doors or (
                        called in ("execute", "begin")
                        and (of == "up_effects" or file.endswith("up_effects.py"))
                    ):
                        found.add(f"{file} {name}")
                if isinstance(child, ast.Constant) and child.value == "boot.run":
                    found.add(f"{file} {name}")
                walk(child, name, file)

        for path in [*TOOLS.glob("*.py"), *TOOLS.glob("frostline_commands/*.py")]:
            walk(ast.parse(path.read_text()), "", str(path.relative_to(TOOLS)))
        return found

    def test_every_way_a_device_is_started_keeps_the_wall(self) -> None:
        found = self.starts() - {
            "frostline_core.py _up_request",  # the request itself
            "frostline_commands/lifecycle.py ",
            "frostline_commands/lifecycle.py serve",  # up_step's caller
        }
        self.assertEqual(
            found,
            set(self.STARTS),
            "a new way to start a device says here what asks for its wall",
        )
        app = str(self.home / "A.app")
        ended: dict[str, object] = {
            "state": "ended",
            "variant": "ownlocalhost",
            "app": {"source": app},
        }
        asked = {
            "core": lambda: self.launch(_stands_in=True, own_localhost=True),
            "ours": lambda: self.launch(ours=True),
            "flow": lambda: self.flow(ended, app),
            "account": lambda: self.launch(ours=True, app=None),
            # no app runs in it before a launch takes it, and that one asks
            "no app": lambda: self.claim("standby+device", app, ours=True)[0],
        }
        self.launch(own_localhost=True)
        for way in sorted(set(self.STARTS.values())):
            with self.subTest(way):
                if way == "account":  # `frostline test` has no option for it
                    self.ask()
                self.assertEqual(asked[way](), "ownlocalhost")

    def test_a_launch_inside_a_flow_is_one_of_our_own(self) -> None:
        a = argparse.Namespace()
        with mock.patch.object(up_effects, "execute", return_value={"ok": True}) as up:
            core._launch_up(a)
        self.assertIs(up.call_args.args[0], a)
        self.assertTrue(a._by_frostline)

    def test_a_forward_is_at_the_localhost_of_an_app_that_has_its_own(self) -> None:
        """whoever started the forward; an app that shares the box's localhost keeps it, unless the forward says --localhost"""
        for said, asked in (({}, FWD.IF_OWN), ({"localhost": True}, True)):
            with (
                mock.patch.object(FWD, "agent", return_value=0) as agent,
                mock.patch.object(core.os, "_exit"),
            ):
                core.cmd_forward_agent(
                    argparse.Namespace(id="web", port=8081, name=None, **said)
                )
            self.assertEqual(agent.call_args.args[0]["localhost"], asked)
        for word, variant, told in (
            (FWD.IF_OWN, "lean+ownlocalhost", b"mine\n"),
            (FWD.IF_OWN, "lean+machinelocalhost", b""),
            (FWD.IF_OWN, None, b""),
            (True, "lean", b"mine\n"),
        ):
            with self.subTest(word=word, variant=variant):
                ours, service = socket.socketpair()
                self.addCleanup(ours.close)
                self.addCleanup(service.close)
                service.sendall(b"{}\n")
                agent = FWD.Agent(
                    {"id": "rn-8081", "port": 8081, "localhost": word},
                    lambda: None,
                    self.home,
                    self.home,
                    "d1",
                    io.BytesIO(),
                    io.BytesIO(),
                )
                agent.since, agent.local_control = 0, ours
                agent.localhost_tick()
                self.assertIs(agent.local_control, ours, "no device yet")
                agent.session = {"unit": "mine", "cgroup_id": 7, "variant": variant}
                agent.localhost_tick()
                agent.write_state()
                service.setblocking(False)
                with contextlib.suppress(BlockingIOError):
                    self.assertEqual(service.recv(64), told)
                    told = b""
                self.assertEqual(told, b"")
                self.assertIsNone(agent.local_control, "asked once")
                state = json.loads((self.home / "rn-8081.json").read_text())
                mapped = word is True or variant == "lean+ownlocalhost"
                self.assertEqual(state.get("localhost_mapped"), mapped or None)

    def test_a_launch_of_our_own_is_refused_too_when_there_is_no_wall_to_have(
        self,
    ) -> None:
        self.launch(own_localhost=True)
        with mock.patch.object(FL, "NFT", "/nonexistent/nft"):
            with self.assertRaisesRegex(NoStart, "needs nftables"):
                self.launch(ours=True)

    def test_the_runner_takes_the_word_and_asks_the_account_for_a_launch_without(
        self,
    ) -> None:
        """`up` always says it; a test's launch says nothing"""
        for token in ("ownlocalhost", "machinelocalhost"):
            self.assertEqual(launch.check_variant("lean+" + token)["dropped"], [])
        own = launch.FC.own_localhost
        self.assertEqual(
            [
                own(["lean"]),
                own(["ownlocalhost"]),
                own(["machinelocalhost"]),
                own([""]),
            ],
            [False, True, False, False],
        )
        self.ask()
        self.assertEqual(
            [
                own(["lean"]),
                own(["ownlocalhost"]),
                own(["machinelocalhost"]),
                own([""]),
            ],
            [True, True, False, True],
        )

    def test_a_recipe_never_replays_it(self) -> None:
        for token in ("ownlocalhost", "machinelocalhost"):
            self.assertEqual(
                H._recipe_without_diagnostics({"variant": "lean+" + token}),
                {"variant": "lean"},
            )

    def test_no_standby_answers_it(self) -> None:
        for name, flag in (
            ("own_localhost", "--own-localhost"),
            ("machine_localhost", "--machine-localhost"),
        ):
            self.assertIn((name, flag), WP.STANDBY_REFUSED)
            self.assertIn(name, WP.WARM_PLAIN_ONLY)


if __name__ == "__main__":
    unittest.main()
