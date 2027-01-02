"""runScript and evalScript before a worker starts (flow_script_worker.py has what runs in the real one)"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_flow_script as FS
from test_flow_maestro import F, M

HEAD = "appId: dev.example.app\n---\n"


class Flow(unittest.TestCase):
    """plays a flow without a phone: a step for the phone is kept in `steps`"""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.steps: list[tuple[str, object]] = []

        def step(_session: object, st: dict, _out: object, _state: dict) -> dict:
            self.steps.append((st["cmd"], st["arg"]))
            return {}

        for patch in (
            mock.patch.object(F, "flow_step", step),
            mock.patch.object(F, "read_session", return_value=None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def load(self, text: str) -> list[dict]:
        (self.dir / "main.yaml").write_text(HEAD + text)
        return F.flow_load(self.dir / "main.yaml")[1]

    def play(self, text: str, **cli: str) -> tuple[list[dict], str]:
        """the rows of the flow TEXT and what its failed step says"""
        steps, env = self.load(text), M.Env(cli, process={"HOME": "/srv/service"})
        runner = F._FlowRun(lambda _cmd: self.dir, env)
        error = ""
        try:
            runner.run(steps, env.child({"HEADER": "head"}))
        except F._FlowStop as stop:
            error = stop.row["error"]
        finally:
            if runner.scripts:
                runner.scripts.close()
        return runner.rows, error


class BeforeTheFlow(Flow):
    def test_what_is_wrong_is_said_before_the_first_step(self) -> None:
        for text, words in (
            ("- runScript: gone.js\n", "runScript file gone.js is not there"),
            ("- runScript: {env: {A: 1}}\n", "runScript takes a file beside the flow"),
            ("- evalScript: ${output.x = {\n", "evalScript: unclosed"),
            ("- evalScript: {script: '${1}', colour: red}\n", "colour"),
            (
                "- runScript: {file: gone.js, when: {colour: red}}\n",
                "runScript when takes",
            ),
        ):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(F.FlowSpecError, words),
            ):
                self.load(text)

    def test_a_script_outside_the_flows_folder_is_refused(self) -> None:
        (self.dir / "flow").mkdir()
        (self.dir / "outside.js").write_text("1")
        (self.dir / "flow" / "main.yaml").write_text(
            HEAD + "- runScript: ../outside.js\n"
        )
        with (
            mock.patch.object(F, "FLOW_CORE_TREE", (self.dir / "flow").resolve()),
            self.assertRaisesRegex(F.FlowSpecError, "outside the flow's folder"),
        ):
            F.flow_load(self.dir / "flow" / "main.yaml")

    def test_a_dry_run_reads_the_names_and_no_javascript(self) -> None:
        steps = self.load(
            "- evalScript: ${output.at = new Date()}\n- inputText: ${WHO}\n- assertTrue: ${new Date() - output.at < 9}\n"
        )
        names = M.names_used(
            [s["arg"] for s in steps if s["cmd"] != "evalScript"], lenient=True
        )
        self.assertIn("WHO", names)
        with self.assertRaises(M.ExprError):
            M.names_used("${a => 1;}")

    def test_text_without_a_script_runs_nothing_and_says_so(self) -> None:
        rows, error = self.play("- evalScript: output.x = 1\n")
        self.assertEqual(error, "")
        self.assertIn("nothing ran", rows[0]["detail"]["warning"])

    def test_a_worker_that_is_not_the_kits_does_not_start(self) -> None:
        fake = self.dir / "frostline-goru"
        fake.write_text("#!/bin/sh\ntouch started\n")
        fake.chmod(0o755)
        Path(f"{fake}.sha256").write_text("0" * 64 + "  frostline-goru\n")
        with (
            mock.patch.object(FS, "WORKER", fake),
            mock.patch.object(subprocess, "Popen") as popen,
        ):
            _, error = self.play("- evalScript: ${1}\n")
        self.assertIn("not the one the kit was made with", error)
        popen.assert_not_called()

    def test_an_answer_too_deep_to_read_is_told_in_plain_words(self) -> None:
        scripts = FS.Scripts()
        deep = b'{"args": ' + b"[" * 200_000 + b"]" * 200_000 + b"}"
        frames = [len(deep).to_bytes(4, "big"), deep]
        with (
            mock.patch.object(scripts, "_read", side_effect=frames),
            self.assertRaisesRegex(FS.ScriptFailed, "cannot be read"),
        ):
            scripts._receive(0.0)


if __name__ == "__main__":
    unittest.main()
