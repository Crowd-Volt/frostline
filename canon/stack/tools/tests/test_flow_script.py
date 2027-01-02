"""runScript and evalScript: what a flow's JavaScript may do, in the real contained worker, and what it may not"""

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import frostline_flow_script as FS
from test_flow_maestro import F, M

GIVEN = (
    os.environ.get("FROSTLINE_TEST_GORU") or "/opt/frostline/stack/tools/frostline-goru"
)
HEAD = "appId: dev.example.app\n---\n"


def worker() -> Path | None:
    """a built worker beside its sum: the gate's, else the one of the kit on this machine"""
    there = Path(GIVEN)
    return (
        there
        if os.access(there, os.X_OK) and Path(f"{there}.sha256").is_file()
        else None
    )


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
            mock.patch.object(FS, "WORKER", worker() or FS.WORKER),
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


@unittest.skipUnless(
    worker(), "requires a built frostline-goru worker (FROSTLINE_TEST_GORU)"
)
class InTheWorker(Flow):
    def test_output_lives_as_long_as_the_flow(self) -> None:
        (self.dir / "login.js").write_text(
            'const who = json(\'{"name": "Ada"}\');\n'
            "output.user = {name: who.name, nick: () => who.name.toLowerCase()};\n"
            "console.log('made', output.user, WHO, HEADER);\n"
        )
        (self.dir / "sub.yaml").write_text(
            HEAD + "- inputText: ${output.user.nick()}-${WHO}\n"
        )
        rows, error = self.play(
            "- runScript: {file: login.js, env: {WHO: '${1 + 1}'}}\n"
            "- inputText: ${output.user.name}\n"
            "- evalScript: ${output.n = 0}\n"
            "- repeat:\n    while: {true: '${output.n < 3}'}\n    commands:\n      - evalScript: ${output.n = output.n + 1}\n"
            "- inputText: ${output.n}\n"
            "- runFlow: {file: sub.yaml, env: {WHO: b}}\n"
            "- assertTrue: ${output.missing === undefined && WHO == 'cli'}\n",
            WHO="cli",
        )
        self.assertEqual(error, "")
        self.assertEqual([a for _, a in self.steps], ["Ada", 3, "ada-cli"])
        self.assertEqual(
            rows[0]["detail"],
            {"file": "login.js", "said": ['made {"name":"Ada"} <redacted> head']},
        )

    def test_the_time_goes_on_and_dates_stay_dates(self) -> None:
        start = time.time()
        _, error = self.play(
            "- evalScript: ${maestro.start = new Date()}\n"
            f"- assertTrue: ${{Math.abs(maestro.start.getTime() / 1000 - {start}) < 30}}\n"
            "- evalScript: ${const t = Date.now(); while (Date.now() - t < 50);}\n"
            "- assertTrue: ${new Date() - maestro.start >= 50}\n"
            "- assertTrue: ${new Date(0).toISOString() === '1970-01-01T00:00:00.000Z'}\n"
        )
        self.assertEqual(error, "")

    def test_no_network(self) -> None:
        for script in (
            "http.get('https://example.com')",
            "http.post",
            "http.request('x')",
        ):
            _, error = self.play(f"- evalScript: ${{{script}}}\n")
            self.assertIn("a flow's script has no network here", error)
            self.assertIn("-e NAME=VALUE", error)
        _, error = self.play(
            "- assertTrue: ${1 == 1}\n- evalScript: ${output.a = [typeof fetch, typeof XMLHttpRequest, typeof WebSocket].join()}\n"
            "- assertTrue: ${output.a == 'undefined,undefined,undefined'}\n"
        )
        self.assertEqual(error, "")

    def test_no_files(self) -> None:
        _, error = self.play(
            "- evalScript: ${output.a = [typeof os, typeof require, typeof process, typeof std.open, typeof std.loadFile, typeof eval].join()}\n"
            "- assertTrue: ${output.a == Array(6).fill('undefined').join()}\n"
        )
        self.assertEqual(error, "")
        for script, words in (
            ("import('os')", "import is not available"),
            (
                "new Function('return 1')()",
                "code generation from strings is not available",
            ),
            (
                "(() => {}).constructor('return 1')()",
                "code generation from strings is not available",
            ),
        ):
            with self.subTest(script=script):
                self.assertIn(words, self.play(f"- evalScript: ${{{script}}}\n")[1])

    def test_no_environment_of_the_service(self) -> None:
        scripts = FS.Scripts()
        self.addCleanup(scripts.close)
        with (
            mock.patch.dict(os.environ, {"SERVICE_TOKEN": "s3cret"}),
            mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as popen,
        ):
            self.assertEqual(
                scripts.evaluate(
                    "typeof SERVICE_TOKEN + typeof HOME",
                    M.Env({}, os.environ).visible(),
                )[0],
                "undefinedundefined",
            )
        self.assertEqual(popen.call_args.kwargs["env"], {})
        self.assertEqual(popen.call_args.kwargs["cwd"], "/")
        self.assertIn("-i", popen.call_args.args[0])
        _, error = self.play(
            "- evalScript: ${output.a = typeof HOME + typeof FROSTLINE_FLOW_SETTLE}\n- assertTrue: ${output.a == 'undefinedundefined'}\n",
            FROSTLINE_FLOW_SETTLE="1",
        )
        self.assertEqual(error, "")

    def test_a_script_that_never_ends_is_ended(self) -> None:
        for script in ("for (;;);", "for (;;) Date.now();"):
            with self.subTest(script=script), mock.patch.object(FS, "SCRIPT_S", 1.0):
                start = time.monotonic()
                rows, error = self.play(
                    f"- evalScript: {{script: '${{{script}}}', optional: true}}\n- evalScript: ${{1}}\n"
                )
                self.assertLess(time.monotonic() - start, 15)
                self.assertIn(
                    "took longer than 1 s", rows[0]["detail"]["optional_failed"]
                )
                self.assertIn("the flow's scripts and their output are gone", error)

    def test_memory_has_an_end(self) -> None:
        _, error = self.play(
            "- evalScript: ${let s = 'x'.repeat(1 << 20), a = []; for (;;) a.push(s + a.length)}\n"
        )
        self.assertRegex(error, "out of memory|worker ended|took longer")

    def test_what_a_script_gives_is_a_text_and_nothing_more(self) -> None:
        rows, error = self.play(
            "- evalScript: \"${output.a = {text:'Pay',retryTapIfNoChange:false}; output.b = '$' + '{WHO}'; output.c = ['x', 'y']}\"\n"
            "- tapOn: ${output.a}\n- inputText: ${output.b}\n- inputText: ${output.c}\n"
            "- evalScript: ${console.log('\\u001b[2Jgone\\nnext', WHO)}\n"
            "- inputText: ${'x'.repeat(30000)}\n",
            WHO="hunter2",
        )
        self.assertEqual(
            [a for _, a in self.steps],
            [
                {"text": '{"text":"Pay","retryTapIfNoChange":false}'},
                "${WHO}",
                "x,y",
            ],
        )
        said = rows[4]["detail"]["said"][0]
        self.assertTrue(said.isprintable(), said)
        self.assertNotIn("hunter2", str(rows))
        self.assertIn("at most 20000 characters", error)

    def test_an_error_says_which_file_and_line(self) -> None:
        (self.dir / "bad.js").write_text("output.a = 1;\n\noutput.b.c = 2;\n")
        _, error = self.play("- runScript: bad.js\n")
        self.assertRegex(error, r"^bad\.js: TypeError: .*\(line 3\)$")

    def test_a_script_cannot_reach_into_the_loop(self) -> None:
        _, error = self.play(
            "- evalScript: ${output.a = typeof words + typeof post + typeof run; output = {b:output.a}}\n"
            "- assertTrue: ${output.b === 'undefinedundefinedundefined'}\n"
        )
        self.assertEqual(error, "")
        for script in ("std.err.puts('\\u0000GORU:{}\\u0000')", "JSON.parse = null"):
            with self.subTest(script=script):
                _, error = self.play(
                    f"- evalScript: ${{{script}}}\n- evalScript: ${{1}}\n"
                )
                self.assertIn("the JavaScript worker ended", error)


if __name__ == "__main__":
    unittest.main()
