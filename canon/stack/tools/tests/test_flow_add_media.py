"""Maestro's addMedia: files beside the flow that names them, looked up before the flow runs, put on the phone in one call."""

import collections
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-add-media-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402


class AddMedia(unittest.TestCase):
    def setUp(self) -> None:
        self.tree = Path(scratch_dir(prefix="fl-add-media-flow-")).resolve()
        (self.tree / "flows").mkdir()
        (self.tree / "pictures").mkdir()
        (self.tree / "pictures/beach.png").write_bytes(b"png")
        self.flow = self.tree / "flows/main.yaml"

    def parse(self, arg: object) -> dict:
        return F.flow_parse(
            [{"addMedia": arg}],
            self.flow,
            [self.flow],
            {},
            {"commands": collections.Counter()},
            {"appId": "dev.example.app"},
        )[0]

    def run_step(self, step: dict, reply: dict) -> tuple[dict, list[str]]:
        ran: list[str] = []

        def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess:
            ran.extend(argv)
            return subprocess.CompletedProcess(
                argv, 0 if reply["ok"] else 1, json.dumps(reply), ""
            )

        session = {"app": {"bundle_id": "dev.example.app"}}
        with (
            mock.patch.object(F.subprocess, "run", run),
            mock.patch.object(F, "via_front", lambda _me, words: words),
        ):
            said = F._flow_step(session, step, self.tree, {"session": session})
        return said, ran

    def test_both_forms_name_files_beside_the_flow(self) -> None:
        picture = str(self.tree / "pictures/beach.png")
        for arg in (["../pictures/beach.png"], {"files": ["../pictures/beach.png"]}):
            with self.subTest(arg=arg):
                said, ran = self.run_step(self.parse(arg), {"ok": True})
                self.assertEqual(ran, ["device", "media", "add", "--json", picture])
                self.assertEqual(said, {"files": 1})

    def test_a_name_that_is_known_later_is_looked_up_then(self) -> None:
        step = self.parse(["../pictures/${WHICH}.png"])
        step["arg"]["files"] = ["../pictures/beach.png"]
        self.assertEqual(self.run_step(step, {"ok": True})[0], {"files": 1})
        step["arg"]["files"] = ["../pictures/none.png"]
        with self.assertRaisesRegex(F.StepFailed, "none.png is not there"):
            self.run_step(step, {"ok": True})

    def test_the_phones_refusal_is_the_steps(self) -> None:
        step = self.parse(["../pictures/beach.png"])
        with self.assertRaisesRegex(F.StepFailed, "addMedia failed: no picture"):
            self.run_step(step, {"ok": False, "message": "no picture"})

    def test_what_cannot_be_added_is_refused_before_the_flow_runs(self) -> None:
        for arg, why in (
            ([], "a list of 1 to 12"),
            (["x.png"] * 13, "a list of 1 to 12"),
            ("x.png", "a list of 1 to 12"),
            ([None], "a list of 1 to 12"),
            (["gone.png"], "gone.png is not there"),
        ):
            with (
                self.subTest(arg=arg),
                self.assertRaisesRegex(F.FlowSpecError, why),
            ):
                self.parse(arg)

    def test_a_file_outside_the_flows_folder_is_refused(self) -> None:
        (self.tree / "flows/link.png").symlink_to("/etc/hostname")
        with mock.patch.object(F, "FLOW_CORE_TREE", self.tree):
            self.parse(["../pictures/beach.png"])
            for name in ("/etc/hostname", "../../x.png", "link.png"):
                with (
                    self.subTest(name=name),
                    self.assertRaisesRegex(F.FlowSpecError, "outside the flow's"),
                ):
                    self.parse([name])


if __name__ == "__main__":
    unittest.main()
