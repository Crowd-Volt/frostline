"""`frostline --device NAME forward address` answers for NAME, like `forward agent` on the same command line.

B10 (canon 4.37.18): `frostline rn up --device NAME` from a laptop compares the address `forward address` gives with the
`forward agent` hello and stopped with "the device forward address changed during prewarm" on every launch: the leading
--device reached the agent but `forward address` asked for the caller's default device (MEASURED: device null,
127.175.166.79, against the agent's device b10rn, 127.159.78.217).
"""

import importlib.machinery
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "frostline"
loader = importlib.machinery.SourceFileLoader("frostline_remote_fwd_addr", str(SRC))
spec = importlib.util.spec_from_loader("frostline_remote_fwd_addr", loader)
assert spec is not None
R = importlib.util.module_from_spec(spec)
loader.exec_module(R)


class ForwardAddressDevice(unittest.TestCase):
    def ask(self, argv: list[str]) -> object:
        seen = []

        def forward_cmd(
            t: object, ctx: object, rest: list[str], device: object
        ) -> dict:
            seen.append(device)
            return {"ok": True}

        env = {k: v for k, v in os.environ.items() if k != "FROSTLINE_DEVICE"}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(R, "forward_cmd", forward_cmd),
            mock.patch.object(R, "local_extension", lambda *a: None),
            mock.patch("builtins.print"),
        ):
            R.verb(object(), {}, argv)
        return seen[0]

    def test_a_leading_device_names_the_device(self) -> None:
        self.assertEqual(self.ask(["--device", "b10rn", "forward", "address"]), "b10rn")
        self.assertEqual(self.ask(["--device=b10rn", "forward", "address"]), "b10rn")

    def test_the_verb_level_device_still_wins_and_none_stays_none(self) -> None:
        self.assertEqual(self.ask(["forward", "address", "--device", "other"]), "other")
        self.assertIsNone(self.ask(["forward", "address"]))


if __name__ == "__main__":
    unittest.main()
