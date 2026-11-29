"""REVIEW-1799 B2 and the root ruling on OWNER/NAME: a launch a member's own command makes (`exec --up NAME`, a flow's relaunch) acts for
that member, not for the service user; and a member launches only their own apps and the shared ones."""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
import frostline_exec as X  # noqa: E402
import frostline_human as H  # noqa: E402
import frostline_users as USERS  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402
from test_review1799_service_principal import app  # noqa: E402
from test_review1799_solo import load  # noqa: E402


class ExecUpStartsTheDeviceAsTheCaller(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(owner_store())
        self.core, patches, state = load(["status"], "alice", False)
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)

    def run_up(
        self, device: str | None = None
    ) -> list[tuple[list[str], dict[str, str]]]:
        """device_session of an `exec --up Payroll` on a fake CLI module: the child it runs, and its environment"""
        ran = []
        fl = types.SimpleNamespace(
            DEVICE=device,
            __file__=str(TOOLS / "frostline_core.py"),
            MULTI=False,
            read_session=mock.Mock(
                side_effect=[
                    None,
                    {"state": "ready", "id": "s1"},
                    {"state": "ready", "id": "s1"},
                ]
            ),
            supervisor_alive=lambda s: bool(s),
            set_device=lambda d: None,
            _up_run=self.core._up_run,
        )

        def run(argv: list[str], **kw: object) -> mock.Mock:
            env = kw.get("env")
            assert isinstance(env, dict)
            ran.append((argv, env))
            return mock.Mock(
                returncode=0,
                stdout=json.dumps({"ok": True, "device": "u1002-d1"}) + "\n",
            )

        with (
            mock.patch.object(X.subprocess, "run", run),
            mock.patch.object(X, "tool_device", return_value=None),
            mock.patch.dict(
                os.environ, {USERS.GATE_ENV: "alice", "SUDO_USER": "alice"}
            ),
        ):
            X.device_session(fl, "Payroll")
        return ran

    def test_the_launch_is_a_child_of_this_process_not_a_call_through_the_front(
        self,
    ) -> None:
        ((argv, env),) = self.run_up()
        self.assertNotIn(
            "frostline-linux-arm64",
            " ".join(argv),
            "the installed front would reach the core as the service user",
        )
        self.assertEqual(argv[argv.index("--device") + 1], "auto")
        step = argv.index("_up-step")
        self.assertEqual(argv[step + 1], "run")
        words = json.loads(argv[step + 3])
        self.assertEqual(words, ["Payroll", "--exec-host"])
        # the step parses them as the `up` they stand for (the device proof found `--json` here refused: it is the CLI's own flag,
        # taken away before the parser, and inside --argv nothing takes it away)
        self.assertEqual(
            self.core.parser().parse_args(["up", *words]).target, "Payroll"
        )
        self.assertEqual(
            env.get("SUDO_USER"), "alice", "the caller's account goes with the launch"
        )
        self.assertEqual(
            env.get(USERS.GATE_ENV),
            "alice",
            "the gate variable opens `_up-step run`, as the runtime's own launches",
        )

    def test_on_a_named_device_it_is_that_device(self) -> None:
        ((argv, _),) = self.run_up(device="a")
        self.assertNotIn(
            "--device", argv
        )  # the device is the CLI's own (FROSTLINE_DEVICE): no tool device is started
        self.assertNotIn("--exec-host", json.loads(argv[argv.index("_up-step") + 3]))


class ARelaunchOfAFlowIsInThisProcess(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(owner_store())

    def test_no_process_and_no_front(self) -> None:
        from frostline_commands import lifecycle

        core, patches, state = load(["status"], "alice", False)
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)
        with (
            mock.patch.object(
                lifecycle, "relaunch", return_value={"ok": True, "relaunch_s": 1.5}
            ) as relaunch,
            mock.patch.object(
                core.subprocess,
                "run",
                side_effect=AssertionError(
                    "a relaunch is not a call through the front"
                ),
            ),
        ):
            out = core.cmd_relaunch(
                types.SimpleNamespace(timeout=120, clear_state=True)
            )
        self.assertEqual(out["relaunch_s"], 1.5)
        self.assertTrue(relaunch.call_args.args[0].clear_state)


class ExecUpAsAMember(unittest.TestCase):
    """the launch child of alice's `exec --up Payroll`, as the CLI loads it: her account, her apps, her saved data"""

    def setUp(self) -> None:
        self.enterContext(owner_store())

    def child(self) -> ModuleType:
        core, patches, state = load(
            [
                "--device",
                "auto",
                "_up-step",
                "run",
                "--argv",
                '["Payroll","--json","--exec-host"]',
            ],
            "alice",
            False,
            gated=True,
        )
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)
        return core

    def test_her_account_and_her_saved_data(self) -> None:
        core = self.child()
        self.assertEqual(core.CALLER, "alice")
        self.assertTrue(core.MULTI)
        self.assertTrue(core.GATED)
        self.assertEqual(
            core.app_data_device(),
            "@alice",
            "saved data is filed under her key, not the bare device name",
        )
        self.assertEqual(core.app_data_device("a"), "@alice@a")

    def test_a_name_means_her_own_and_the_shared_apps(self) -> None:
        self.child()
        root = Path(tempfile.mkdtemp(prefix="fl-r1799exec-"))
        self.addCleanup(shutil.rmtree, root, True)
        app(root, "bob/Secret", "com.bob.secret", "Payroll")
        app(root, "alice/Mine", "com.alice.mine", "Mine")
        app(root, "Shared", "com.box.shared", "Shared")
        cfg = types.SimpleNamespace(state=root)
        with mock.patch.object(H, "runtime_layer", return_value=None):
            self.assertEqual(H.CALLER, "alice")
            for refused in (
                "Payroll",
                "payroll",
                "com.bob.secret",
                "secret",
                "bob/Secret",
            ):
                self.assertIsNone(H.resolve_registry_app(cfg, refused), refused)
            for kept in (
                "Mine",
                "mine",
                "com.alice.mine",
                "alice/Mine",
                "Shared",
                "shared",
            ):
                self.assertIsNotNone(H.resolve_registry_app(cfg, kept), kept)


class OwnerSlashNameIsAnAdminsWay(unittest.TestCase):
    """root ruling 11-29: another account's private app by OWNER/NAME is refused to a member; an admin keeps it; apps are shared by making
    them shared"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="fl-r1799own-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        app(self.root, "bob/Secret", "com.bob.secret", "Payroll")
        app(self.root, "alice/Mine", "com.alice.mine", "Mine")
        app(self.root, "Shared", "com.box.shared", "Shared")
        self.cfg = types.SimpleNamespace(state=self.root)

    def resolve(self, caller: str | None, name: str, admin: bool = False) -> str | None:
        with (
            mock.patch.object(H, "CALLER", caller),
            mock.patch.object(H, "runtime_layer", return_value=None),
            mock.patch.object(USERS, "is_admin", return_value=admin),
        ):
            return H.resolve_registry_app(self.cfg, name)

    def test_a_member_is_refused_another_accounts_private_app_in_every_spelling(
        self,
    ) -> None:
        for name in ("bob/Secret", "bob/Secret.app", "bob/secret"):
            self.assertIsNone(self.resolve("alice", name), name)

    def test_a_member_keeps_her_own_by_either_spelling_and_the_shared_ones(
        self,
    ) -> None:
        for name in ("Mine", "alice/Mine", "alice/Mine.app", "Shared"):
            self.assertIsNotNone(self.resolve("alice", name), name)

    def test_an_admin_keeps_owner_slash_name_and_nothing_wider(self) -> None:
        self.assertEqual(
            self.resolve("root-ish", "bob/Secret", admin=True),
            str(self.root / "apps/bob/Secret.app"),
        )
        self.assertIsNone(
            self.resolve("root-ish", "Payroll", admin=True)
        )  # not by a name it merely holds

    def test_a_call_with_no_account_keeps_the_exact_name_and_the_shared_apps_only(
        self,
    ) -> None:
        self.assertIsNotNone(self.resolve(None, "bob/Secret"))
        self.assertIsNotNone(self.resolve(None, "Shared"))
        for name in ("Payroll", "secret", "com.bob.secret"):
            self.assertIsNone(self.resolve(None, name), name)


if __name__ == "__main__":
    unittest.main()
