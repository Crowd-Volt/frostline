"""d.motion.stop() then d.motion.analyze() in one script and across calls (agent-ax r3 F3: the reader looked for the capture where
the stop had not put it, and a script that passed stop's reply as `capture` was refused).

The guest is node running the real prelude against a real Broker (codemode_bridge.py)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import codemode_bridge as bridge  # noqa: E402
import frostline_client_main as client  # noqa: E402
from test_codemode_failures import Device  # noqa: E402


def motion_device(seen: list[list[str]], *, writes: bool = True) -> Device:
    """`motion stop DIR` writes the export (or not); `motion analyze DIR` answers like the CLI does for a folder without one"""

    def motion(argv: list[str]) -> dict:
        seen.append(argv[3:])
        if argv[4] == "start":
            return {"ok": True, "cmd": "motion", "on": True}
        if argv[4] == "stop":
            if writes:
                Path(argv[5]).mkdir(parents=True, exist_ok=True)
                (Path(argv[5]) / "motion.jsonl").write_text("{}\n")
            return {
                "ok": True,
                "cmd": "motion",
                "frames": 3,
                "bytes": 3,
                "out": argv[5],
            }
        if not (Path(argv[5]) / "motion.jsonl").is_file():
            return {
                "ok": False,
                "cmd": "motion",
                "error": "usage",
                "message": f"no motion export in {argv[5]} (frostline motion start, then stop DIR)",
            }
        return {"ok": True, "cmd": "motion", "moves": [{"element": "EaseInOut"}]}

    return Device(motion=motion)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class MotionHandoff(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-motion-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def run_script(
        self, script: str, *, writes: bool = True
    ) -> tuple[list[list[str]], int, str]:
        seen: list[list[str]] = []
        code, out, _ = bridge.run_guest(script, motion_device(seen, writes=writes))
        return seen, code, out

    def test_analyze_takes_the_capture_stop_returned_as_a_path_or_as_the_reply(
        self,
    ) -> None:
        for capture in ("cap.capture", "cap", ""):
            with self.subTest(capture=capture):
                script = (
                    "d.motion.start();\nconst cap = d.motion.stop({output: 'out/before-motion'});\n"
                    + (
                        f"return d.motion.analyze({{element: 'EaseInOut', capture: {capture}}}).moves.length;"
                        if capture
                        else "return d.motion.analyze({element: 'EaseInOut'}).moves.length;"
                    )
                )
                seen, code, out = self.run_script(script)
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out), 1)
                stop, analyze = (row for row in seen if row[1] in ("stop", "analyze"))
                self.assertEqual(
                    stop[2], analyze[2]
                )  # the reader opens the folder the stop wrote

    def test_the_default_is_the_last_stop_even_in_the_next_call(self) -> None:
        seen: list[list[str]] = []
        device = motion_device(seen)
        code, out, _ = bridge.run_guest(
            "d.motion.start(); d.motion.stop(); return 1", device
        )
        self.assertEqual(code, 0, out)
        code, out, _ = bridge.run_guest(
            "return d.motion.analyze('EaseInOut').moves.length", device
        )
        self.assertEqual((code, json.loads(out)), (0, 1), out)

    def test_a_missing_export_names_the_capture_and_what_the_folder_holds(self) -> None:
        script = (
            "d.motion.start(); const cap = d.motion.stop({output: 'out/before-motion'});\n"
            "try { d.motion.analyze({element: 'X', capture: cap}) } catch (e) { return {code: e.code, text: e.message} }"
        )
        _, code, out = self.run_script(script, writes=False)
        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said["code"], "not-found")
        self.assertIn(
            "no motion export in out/before-motion is missing or empty", said["text"]
        )
        self.assertIn("d.motion.stop()", said["text"])
        self.assertNotIn(os.environ["XDG_STATE_HOME"], said["text"])


class StagedExport(unittest.TestCase):
    def test_an_owner_only_export_is_staged_for_the_reader(self) -> None:
        """`motion stop` writes with the caller's umask; under 077 every file is owner-only, and the generic staging rule left
        all of them out ("no motion export in ...")"""
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="fl-export-")))
        export = root / "before-motion"
        export.mkdir()
        old = os.umask(0o077)
        try:
            (export / "motion.jsonl").write_text("{}\n")
            (export / "tree-start.json").write_text("{}")
            (export / "notes.txt").write_text("private")
        finally:
            os.umask(old)
        stage = root / "stages"
        stage.mkdir()
        with (
            mock.patch.object(client, "team_member", return_value=True),
            mock.patch.object(client, "stage_root", return_value=stage),
            mock.patch.object(client, "share_tree"),
            mock.patch.object(client, "share"),
            mock.patch.object(client, "snapshot_archive"),
        ):
            staged, _ = client.stage_copy(export, motion_export=True)
        self.assertEqual(
            sorted(p.name for p in staged.iterdir()),
            ["motion.jsonl", "tree-start.json"],
        )
        self.assertTrue((staged / "motion.jsonl").stat().st_mode & 0o044)


if __name__ == "__main__":
    unittest.main()
