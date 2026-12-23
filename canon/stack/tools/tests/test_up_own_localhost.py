"""Whose localhost an app has: `up --own-localhost`, `up --machine-localhost`, the account's file, then the default (frostline_config). `up` writes
the answer as a variant token, launch.py passes it to the tree's launcher, a recipe never replays it, and no warm standby that has another answers.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_own_localhost"""

import argparse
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

    def launch(self, app: str = "A", **given: bool) -> str:
        """the variant of `up APP`; ours=True: a launch that Frostline makes by itself"""
        ours = given.pop("ours", False)
        a = argparse.Namespace(variant=None, app=app, **given)
        host = mock.Mock(DEVICE_SETTING_FLAGS=(), Fail=lambda *w, **_: NoStart(*w))
        host.CFG.protected = self.home / "protected"  # not there on a new machine
        host.readahead_key = lambda app: app
        with mock.patch.object(
            up_effects,
            "execute",
            lambda ua, host: up_effects.staged_variant(ua, host, []),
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

    def test_a_launch_inside_a_flow_is_one_of_our_own(self) -> None:
        a = argparse.Namespace()
        with mock.patch.object(up_effects, "execute", return_value={"ok": True}) as up:
            core._launch_up(a)
        self.assertIs(up.call_args.args[0], a)
        self.assertTrue(a._by_frostline)

    def test_the_forwards_of_rn_up_ask_for_localhost_only_in_a_walled_app(self) -> None:
        """`rn up` says nothing about localhost, so an older box takes its words too; and an app that shares the box's localhost keeps it"""
        for forward, asked in (("rn-8081", FWD.IF_OWN), ("web", False)):
            with (
                mock.patch.object(FWD, "agent", return_value=0) as agent,
                mock.patch.object(core.os, "_exit"),
            ):
                core.cmd_forward_agent(
                    argparse.Namespace(id=forward, port=8081, name=None)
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
