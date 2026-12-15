"""`up APP` claims the standby of the session it starts in, the solo session's too. aws-graviton3 (.39, first hour on a fresh
box): `up settings --standby` then `up settings` answered busy 'Preferences is already standby'. The claim ran only on a named
device, so a solo standby could never be taken; the same pair with FROSTLINE_DEVICE=s1 was claimed in 4.4 to 6.2 s.

Run: cd canon/stack/tools/tests && python3 -m unittest test_up_solo_standby_claim"""

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from frostline_commands import lifecycle, up_effects  # noqa: E402

SSF.install()
CLAIMED = {"state": "ready", "warm": {"path": "warm"}}


class SoloStandbyClaim(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = SimpleNamespace(**vars(F.CFG))
        self.cfg.state = Path(tmp.name)
        for patch in (
            mock.patch.object(F, "CFG", self.cfg),
            mock.patch.object(F, "GATED", False),
            mock.patch.object(F, "IN_RUN", True),
            mock.patch.object(F, "host_timezone", return_value=None),
            mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_PROFILE": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def up(
        self, device: str | None, words: list[str]
    ) -> tuple[object, list[str | None]]:
        """what `up WORDS` on DEVICE answers when the session there holds a free standby, and the devices whose standby it
        asked for"""
        asked: list[str | None] = []

        def pool_up(_a: argparse.Namespace) -> dict[str, object]:
            asked.append(F.DEVICE)
            return dict(CLAIMED)

        with (
            mock.patch.object(F, "DEVICE", device),
            mock.patch.object(F, "_pool_up", side_effect=pool_up),
        ):
            host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
            step = argparse.Namespace(argv=json.dumps(words), app_path=None)
            ua = lifecycle._launch_args(host, "up", step)
            try:
                return up_effects.configure_launch(ua, host), asked
            except (
                F.Fail
            ) as plain:  # past the claim: this test box has no Settings to launch plain
                return plain, asked

    def test_a_solo_up_claims_the_solo_standby(self) -> None:
        out, asked = self.up(None, ["--", "Settings"])
        self.assertEqual(asked, [None])
        self.assertEqual(out, CLAIMED)

    def test_a_named_device_still_claims_its_own(self) -> None:
        out, asked = self.up("s1", ["--", "Settings"])
        self.assertEqual(asked, ["s1"])
        self.assertEqual(out, CLAIMED)

    def test_a_standby_up_claims_nothing(self) -> None:
        for device in (None, "s1"):
            with self.subTest(device=device):
                _, asked = self.up(device, ["--standby", "--", "Settings"])
                self.assertEqual(asked, [])

    def test_the_kits_own_chores_claim_nothing(self) -> None:
        for device in (F.BG_DEVICE, F.LS_DEVICE):
            with self.subTest(device=device):
                _, asked = self.up(device, ["--", "Settings"])
                self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
