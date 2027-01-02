"""The names that Maestro gives every flow: its file, its device, its part of a suite; and the MAESTRO_ names of the caller's shell, which the front
sends with the values of -e."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-flow-names-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_maestro as M  # noqa: E402

# canon/go/cli/simctl devices_names_test.go has the same two
UDID = {
    None: "6B9DB43D-675B-59EE-BD12-90CE7E4C571B",
    "suite-2": "A373CCAE-2D72-5D03-AF75-A37BF535CBDD",
}


class Names(unittest.TestCase):
    def test_the_identifier_is_the_one_that_simctl_prints(self) -> None:
        for device, udid in UDID.items():
            with self.subTest(device=device):
                names = M.run_names(Path("x.yaml"), device, {})
                self.assertEqual(names["MAESTRO_DEVICE_UDID"], udid)

    def test_what_sets_maestro_up_is_no_secret_and_what_a_flow_reads_is(self) -> None:
        env = M.Env(
            {
                "MAESTRO_CLI_NO_ANALYTICS": "1",
                "MAESTRO_DRIVER_STARTUP_TIMEOUT": "60000",
                "MAESTRO_PASSWORD": "s3cret",
                "MAESTRO_CLOUD_API_KEY": "k3y",
                **M.run_names(Path("x.yaml"), None, {}),
            }
        )
        self.assertEqual(sorted(env.secret_values()), ["k3y", "s3cret"])

    def test_a_name_that_says_secret_is_one_whatever_else_it_says(self) -> None:
        names = [
            "MAESTRO_CLI_AI_KEY",
            "MAESTRO_CLI_TOKEN",
            "MAESTRO_DRIVER_SECRET",
            "MAESTRO_DEVICE_PASSWORD",
        ]
        env = M.Env({name: f"value of {name}" for name in names})
        self.assertEqual(env.secret_values(), [f"value of {name}" for name in names])

    def test_a_flow_reads_them(self) -> None:
        folder = Path(scratch_dir(prefix="fl-flow-names-flow-")).resolve()
        flow = folder / "pay by card.yaml"
        flow.write_text(
            "appId: dev.example.app\n---\n"
            "- inputText: ${MAESTRO_FILENAME} ${MAESTRO_SHARD_ID} ${MAESTRO_SHARD_INDEX} ${MAESTRO_DEVICE_UDID}\n"
            "- assertTrue: ${MAESTRO_EXAMPLE == 'test-value'}\n"
        )
        typed: list[str] = []

        def step(_s: object, st: dict, *_a: object) -> dict:
            typed.append(st["arg"])
            return {}

        session = {"id": "s", "state": "ready", "run": str(folder)}
        session["app"] = {"bundle_id": "dev.example.app"}
        shared = ["-e", "MAESTRO_EXAMPLE=test-value", "-e", "MAESTRO_FILENAME=other"]
        for more, shard in (
            ([], "1 0"),
            (["-e", "MAESTRO_SHARD_ID=3", "-e", "MAESTRO_SHARD_INDEX=2"], "3 2"),
        ):
            typed.clear()
            with (
                self.subTest(shard=shard),
                mock.patch.object(F, "flow_step", step),
                mock.patch.object(F, "read_session", return_value=session),
                mock.patch.object(F, "live_session", return_value=session),
            ):
                args = F.parser().parse_args(
                    ["test", "flow", str(flow), *shared, *more]
                )
                self.assertTrue(F.cmd_flow(args)["ok"])
                self.assertEqual(typed, [f"pay by card {shard} {UDID[None]}"])


if __name__ == "__main__":
    unittest.main()
