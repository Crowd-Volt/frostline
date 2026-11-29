"""REVIEW-1799 probe. Goes in canon/stack/tools/tests/.
Run: cd canon/stack/tools && python3 -m unittest tests.test_review1799_solo -v

The Go `up` hands a device-less call to the step as `--solo _up-step ...` (adapters/legacy stepArgv). On a team box stock's
plain `up` ran on the caller's default device (frostline_core: `_DEV_ARG = USERS.default_device(CALLER)` unless SOLO); with
the core's --solo the step skips that, so a member is refused and an admin starts the whole-box solo session. Fixed: the core names no
solo session to a launch step, and a --solo that reaches one is refused (test_up_steps_core_only)."""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
import frostline_users as USERS  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402


def load(
    argv: list[str], caller: str | None, admin: bool, gated: bool = False
) -> tuple[ModuleType, list[Any], str]:
    state = tempfile.mkdtemp(prefix="fl-r1799-")
    os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
    os.environ["FROSTLINE_STATE"] = state
    spec = importlib.util.spec_from_file_location(
        f"fl_r1799_{caller}_{len(argv)}", TOOLS / "frostline_core.py"
    )
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    old, sys.argv = sys.argv, ["frostline", *argv]
    patches = [
        mock.patch.object(USERS, "caller", return_value=caller),
        mock.patch.object(USERS, "multi_user", return_value=True),
        mock.patch.object(
            USERS,
            "is_admin",
            side_effect=lambda u: u is None or (admin and u == caller),
        ),
        mock.patch.object(
            USERS,
            "user_uid",
            side_effect=lambda u: {"alice": 1002, "root-ish": 1003}.get(u),
        ),
        mock.patch.object(USERS, "default_device", side_effect=lambda u, *a, **k: u),
    ]
    for p in patches:
        p.start()
    held = os.environ.pop(USERS.GATE_ENV, None)
    # a child the CLI runs for a caller (exec --up's launch): the gate variable is in its environment
    if gated and caller:
        os.environ[USERS.GATE_ENV] = caller
    os.environ.pop(
        "FROSTLINE_DEVICE", None
    )  # the core strips it from every step (adapters/legacy stripped)
    try:
        spec.loader.exec_module(core)
    finally:
        sys.argv = old
        os.environ.pop(USERS.GATE_ENV, None)
        os.environ.pop("FROSTLINE_DEVICE", None)
        if held is not None:
            os.environ[USERS.GATE_ENV] = held
    return core, patches, state


class DevicelessUp(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(owner_store())

    def run_gate(self, core: ModuleType) -> tuple[Any, dict[str, Any]]:
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(core, "read_session", return_value=None),
            mock.patch.object(core, "live_sessions", return_value=[]),
            mock.patch.object(core, "_sessions_reserving", return_value=[]),
        ):
            try:
                core._owner_gate("up", False)
            except SystemExit as stop:
                return stop.code, json.loads(out.getvalue().strip().splitlines()[-1])
        return None, {}

    def check(
        self, argv: list[str], caller: str | None, admin: bool, gated: bool = False
    ) -> ModuleType:
        core, patches, state = load(argv, caller, admin, gated)
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)
        return core

    def test_stock_plain_up_is_the_callers_default_device(self) -> None:
        core = self.check(["up", "Demo"], "alice", False)
        self.assertFalse(core.SOLO)
        self.assertTrue(core._DEV_ARG)  # the member's own default device

    # The core's step of a plain `up` (adapters/legacy stepArgv: no device and no --solo for a launch step, REVIEW-1799 B1): the
    # step means the caller's own default device, as stock's plain `up` did. These two were the reviewer's probes of the bug (a member
    # refused, an admin on the whole box) while the adapter turned "no device" into --solo; the argv it sends now is this one.
    def test_the_cores_step_of_a_plain_up_is_a_members_default_device(self) -> None:
        core = self.check(["_up-step", "launch", "--argv", '["Demo"]'], "alice", False)
        self.assertFalse(core.SOLO)
        self.assertTrue(core._DEV_ARG)
        code, reply = self.run_gate(core)
        self.assertIsNone(
            code, "a member's plain `up` is refused: {}".format(reply.get("message"))
        )

    def test_the_cores_step_of_a_plain_up_gives_an_admin_their_own_device_not_the_whole_box(
        self,
    ) -> None:
        core = self.check(
            ["_up-step", "launch", "--argv", '["Demo"]'], "root-ish", True
        )
        self.assertFalse(core.SOLO)
        code, _ = self.run_gate(core)
        self.assertIsNone(code)
        self.assertIsNotNone(
            core.DEVICE,
            f"an admin's plain `up` launches the solo (whole-box) session, STATE={core.STATE}",
        )

    # Root ruling r17e: `sudo -u frostline frostline up`, then `down` the same way, land on one device. The core runs the steps of its
    # own account's call with no SUDO_USER, `up`'s with no device and `down`'s with --solo (cmd/frostline-core
    # TestUpAndDownOfTheServiceAccountLandOnTheSoloSession holds those command lines): both are the solo session
    def test_the_service_accounts_up_and_down_steps_select_the_solo_session(
        self,
    ) -> None:
        self.assertIsNone(USERS.caller({}, euid=os.getuid()))  # no SUDO_USER: no person
        selected = []
        for argv in (
            ["_up-step", "launch", "--argv", '["Demo"]'],
            ["--solo", "_down-step", "begin", "--timeout", "240"],
        ):
            core = self.check(argv, None, False)
            selected.append((core.CALLER, core._DEV_ARG, core.SS.key(core.DEVICE)))
        self.assertEqual(selected, [(None, None, "@solo")] * 2)

    def test_an_explicit_solo_stays_the_whole_box_for_every_other_command(self) -> None:
        core = self.check(["--solo", "up", "Demo"], "root-ish", True)
        self.assertTrue(core.SOLO)


if __name__ == "__main__":
    unittest.main()
