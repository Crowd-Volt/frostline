"""A standby claim compares the FROSTLINE_* environment of its `up` with the standby's (_warm_mismatch). The launch default
FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_FRAMESTATS (#1793) was set after that comparison, so a standby always carried the key and a
claim never did: every claim ran as a plain launch, 'the launch environment differs from the standby's' (canary 11-30,
b8-warm-standby-claim)."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_stats as ST  # noqa: E402
from frostline_commands import up_effects  # noqa: E402


class StandbyEnvironment(unittest.TestCase):
    def seen_by_the_claim(self, environ: dict[str, str]) -> str | None:
        seen: list[str | None] = []

        def configure(_args: object, _host: object) -> dict[str, bool]:
            seen.append(os.environ.get(ST.FRAMESTATS_ENV))
            return {
                "reply": True
            }  # a dict ends the launch here, as an answered claim does

        clean = {k: v for k, v in os.environ.items() if k != ST.FRAMESTATS_ENV}
        with (
            mock.patch.dict(os.environ, clean, clear=True),
            mock.patch.dict(os.environ, environ),
            mock.patch.object(up_effects, "configure_launch", side_effect=configure),
        ):
            up_effects.launch(
                cast(Any, SimpleNamespace(label=None)),
                cast(Any, SimpleNamespace(IN_RUN=False)),
            )
        return seen[0]

    def test_the_default_is_in_the_environment_before_the_claim_compares_it(
        self,
    ) -> None:
        self.assertEqual(self.seen_by_the_claim({}), str(ST.FRAMESTATS_WINDOW))

    def test_a_callers_own_value_is_kept(self) -> None:
        self.assertEqual(self.seen_by_the_claim({ST.FRAMESTATS_ENV: "0"}), "0")


if __name__ == "__main__":
    unittest.main()
