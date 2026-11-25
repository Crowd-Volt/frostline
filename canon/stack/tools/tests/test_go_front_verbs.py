"""Ruling 34: mcp, session and use run in the Go front (canon/go/cmd/frostline). The Python client and the service
account answer them with where they run; `frostline run FILE` still reads its check file where the caller is.
Run: python3 -m unittest canon/stack/tools/tests/test_go_front_verbs.py"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_client_main as CM  # noqa: E402
import frostline_run as RUN  # noqa: E402

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_HOME", _kit.name)
os.environ.setdefault("FROSTLINE_STATE", _kit.name)
sys.dont_write_bytecode = True
_argv, sys.argv = sys.argv, ["frostline.py"]
_spec = importlib.util.spec_from_file_location(
    "frostline_front_verbs_core", TOOLS / "frostline_core.py"
)
assert _spec is not None and _spec.loader is not None
CORE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CORE)
CORE_EXIT = vars(CORE)["EXIT"]
sys.argv = _argv


def run(main: Callable[[], object], args: list[str]) -> tuple[object, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["frostline"] + args),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            main()
            code = 0
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


class PythonClient(unittest.TestCase):
    def test_go_front_verbs_name_where_they_run(self) -> None:
        for verb in ("mcp", "session", "use"):
            with (
                self.subTest(verb=verb),
                mock.patch("frostline_users.member_process_problem", return_value=None),
            ):
                code, out, _ = run(CM.main, ["--json", verb])
                answer = json.loads(out.strip().splitlines()[-1])
                self.assertEqual(code, 2)
                self.assertEqual(answer["error"], "usage")
                self.assertEqual(
                    answer["message"],
                    f"frostline {verb} runs in the frostline front, not this client",
                )
                self.assertEqual(answer["next"], f"frostline {verb}")


class ServiceAccount(unittest.TestCase):
    def test_mcp_is_refused_for_the_service_account(self) -> None:
        with mock.patch.dict(vars(CORE), {"ARGV": ["mcp"]}):
            code, out, _ = run(vars(CORE)["main"], ["mcp"])
        answer = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(code, CORE_EXIT["usage"])
        self.assertEqual(
            (answer["cmd"], answer["error"], answer["message"]),
            ("mcp", "usage", "run frostline mcp from your own account"),
        )


class RunFile(unittest.TestCase):
    def test_a_check_file_is_read_where_the_caller_is(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            check = Path(folder) / "signin.ts"
            check.write_text("await d.look()\n")
            seen = {}

            def run_script(
                script: str, *_args: object, **kwargs: object
            ) -> dict[str, object]:
                seen.update(script=script, lang=kwargs.get("lang"))
                return {"ok": True, "result": None}

            with (
                mock.patch.object(RUN, "run_script", side_effect=run_script),
                mock.patch("frostline_users.member_process_problem", return_value=None),
                mock.patch("frostline_users.multi_user", return_value=False),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                code = CM.run_as_caller(["run", str(check)], True, False)
        self.assertEqual(code, 0)
        self.assertEqual(seen, {"script": "await d.look()\n", "lang": "ts"})

    def test_a_missing_check_file_is_a_typed_failure(self) -> None:
        out = io.StringIO()
        with (
            mock.patch("frostline_users.member_process_problem", return_value=None),
            contextlib.redirect_stdout(out),
        ):
            code = CM.run_as_caller(
                ["run", "/nonexistent/frostline-check.ts"], True, False
            )
        answer = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertNotEqual(code, 0)
        self.assertEqual(answer["error"], "file-not-found")


if __name__ == "__main__":
    unittest.main()
