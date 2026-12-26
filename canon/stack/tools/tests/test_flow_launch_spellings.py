"""What the flow engine does with a `launchApp`, however it is written: whether it starts the running app anew. The core's plan of a flow
(canon/go/domain/flowplan) reads the same rows, and `up --state` gives a device another build only where the engine starts the app anyway."""

import json
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir
from test_flow_maestro import F

ROWS = Path(__file__).resolve().parents[3] / "go/domain/flowplan/testdata/launch.json"
APP = "dev.test.mine"


class LaunchSpellings(unittest.TestCase):
    def test_the_engine_starts_the_app_anew_as_the_rows_say(self) -> None:
        flow = Path(scratch_dir(self.addCleanup)) / "flow.yaml"
        session = {"id": "s1", "state": "ready", "app": {"bundle_id": APP}}
        rows = json.loads(ROWS.read_text())
        self.assertGreaterEqual(len(rows), 30)
        for row in rows:
            flow.write_text(f"appId: {APP}\n---\n{row['step']}\n- tapOn: A\n")
            relaunch = mock.Mock(return_value={"ok": True})
            with (
                self.subTest(step=row["step"]),
                mock.patch.multiple(
                    F,
                    read_session=lambda: session,
                    live_session=lambda: session,
                    supervisor_alive=lambda _: True,
                    flow_launch_options=mock.Mock(),
                    _prepared=lambda *_: {},
                    app_pid=lambda _: 1,
                    cmd_relaunch=relaunch,
                ),
            ):
                step = F.flow_load(flow)[1][0]
                if step["cmd"] == "launchApp":
                    F.flow_step(session, step, flow.parent, {})
                self.assertEqual(relaunch.called, row["engine"])


if __name__ == "__main__":
    unittest.main()
