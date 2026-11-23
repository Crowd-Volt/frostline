"""Slice A: a check file saved where the agent is runs as itself, by its text.

Covers the resolver contract shared by the box (frostline_mcp.agent_file) and the laptop client (canon/remote/frostline), the MCP
execute({file}) route in both server modes, the client's MCP line filter and `run FILE`, the typed flow header error and the code-mode
redirect for d.verb("flow")."""

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import textwrap
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-agent-checks-"))

import frostline_core as F  # noqa: E402
import frostline_mcp as MCP  # noqa: E402
import frostline_run as RUN  # noqa: E402

CLIENT_SRC = HERE.parents[1] / "remote" / "frostline"
_loader = importlib.machinery.SourceFileLoader(
    "frostline_remote_checks", str(CLIENT_SRC)
)
_spec = importlib.util.spec_from_loader("frostline_remote_checks", _loader)
assert _spec is not None
C = importlib.util.module_from_spec(_spec)
_loader.exec_module(C)

CHECK_TS = 'd.tap({label: "Notes"});\nd.wait({label: "(untitled)", timeout: 10});\n'


def call(
    args: dict, invoke: Callable | None = None, files: str = "local"
) -> tuple[dict, dict]:
    answer = MCP.request(
        {
            "id": 7,
            "method": "tools/call",
            "params": {"name": "execute", "arguments": args},
        },
        invoke,
        None,
        files=files,
    )
    return json.loads(answer["result"]["content"][0]["text"]), answer


def recorder(reply: dict | None = None) -> tuple[Callable, list]:
    seen = []

    def invoke(argv: list, input_data: bytes | None = None) -> SimpleNamespace:
        seen.append((argv, input_data))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                reply or {"ok": True, "cmd": "run", "kind": "script"}
            ).encode(),
        )

    return invoke, seen


def box_record(path: str) -> dict:
    try:
        return MCP.agent_file(path)
    except MCP.AgentFileError as error:
        return error.record


def client_record(path: str) -> dict:
    try:
        return C.agent_file(path)
    except C.Fail as error:
        return error.record()


class Resolver(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))

    def write(self, name: str, data: str | bytes) -> str:
        p = self.d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return str(p)

    def test_kinds_text_and_name(self) -> None:
        self.assertEqual(
            MCP.agent_file(self.write("checks/a.ts", CHECK_TS)),
            {"script": CHECK_TS, "lang": "ts", "source": "a.ts"},
        )
        self.assertEqual(
            MCP.agent_file(self.write("b.yaml", "appId: x\n---\n- back\n"))["lang"],
            "flow",
        )
        self.assertEqual(MCP.agent_file(self.write("c.JS", "d.look();"))["lang"], "js")

    def test_typed_failures_name_the_side_and_the_fix(self) -> None:
        missing = str(self.d / "checks" / "signin.ts")
        rec = box_record(missing)
        self.assertEqual(
            (rec["error"], rec["where"], rec["path"]),
            ("file-not-found", "agent", missing),
        )
        self.assertIn(f"save the check at {missing} first", rec["next"])
        self.assertEqual(
            box_record(self.write("x.py", "print(1)"))["error"], "file-kind"
        )
        self.assertEqual(
            box_record(self.write("big.ts", "x" * (RUN.MAX_SCRIPT_BYTES + 1)))["error"],
            "file-too-large",
        )
        self.assertEqual(
            box_record(self.write("bin.ts", b"\xff\xfe\x00"))["error"], "file-not-text"
        )
        self.assertEqual(
            box_record(self.write("empty.ts", "  \n"))["error"], "file-not-text"
        )
        os.mkdir(self.d / "dir.ts")
        self.assertEqual(box_record(str(self.d / "dir.ts"))["error"], "file-not-text")
        fifo = self.d / "pipe.ts"
        os.mkfifo(fifo)
        self.assertEqual(
            box_record(str(fifo))["error"], "file-not-text"
        )  # never blocks on a fifo

    def test_client_and_box_share_one_contract(self) -> None:
        contract = json.loads((HERE / "verbs.json").read_text())["code_mode"][
            "check_files"
        ]
        self.assertEqual(C.CHECK_KINDS, contract["kinds"])
        self.assertEqual(C.CHECK_MAX_BYTES, contract["max_bytes"])
        self.assertEqual(C.CHECK_MAX_BYTES, RUN.MAX_SCRIPT_BYTES)
        cases = [
            self.write("ok.ts", CHECK_TS),
            self.write("ok.yml", "appId: x\n---\n- back\n"),
            str(self.d / "nope.ts"),
            self.write("k.py", "x"),
            self.write("big.js", "x" * (RUN.MAX_SCRIPT_BYTES + 1)),
            self.write("bad.ts", b"\xff"),
            self.write("blank.yaml", ""),
            "",
            "a\0b.ts",
        ]
        for path in cases:
            box, client = box_record(path), client_record(path)
            self.assertEqual(box, client, path)
            if "error" in box:
                self.assertIn(box["error"], contract["errors"] + ["usage"])


class ExecuteFile(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.ts = self.d / "check.ts"
        self.ts.write_text(CHECK_TS)

    def test_local_server_reads_the_file_and_runs_its_text(self) -> None:
        invoke, seen = recorder()
        rec, _ = call({"file": str(self.ts)}, invoke)
        self.assertTrue(rec["ok"])
        argv, data = seen[0]
        self.assertEqual(
            argv[-6:], ["run", "-", "--lang", "ts", "--mcp-images", "--source=check.ts"]
        )
        self.assertEqual(data, CHECK_TS.encode())
        self.assertNotIn(
            str(self.d), " ".join(argv)
        )  # the box gets text and a name, never the path

    def test_flow_file_runs_as_flow_kind(self) -> None:
        flow = self.d / "signin.yaml"
        flow.write_text("appId: dev.example.app\n---\n- back\n")
        invoke, seen = recorder()
        call({"file": str(flow)}, invoke)
        self.assertEqual(
            seen[0][0][-6:],
            ["run", "-", "--lang", "flow", "--mcp-images", "--source=signin.yaml"],
        )

    def test_missing_file_is_typed_and_never_unsupported(self) -> None:
        invoke, seen = recorder()
        rec, answer = call({"file": "/work/checks/check.ts"}, invoke)
        self.assertEqual(
            (rec["error"], rec["where"], rec["path"]),
            ("file-not-found", "agent", "/work/checks/check.ts"),
        )
        self.assertTrue(answer["result"]["isError"])
        self.assertEqual(seen, [])

    def test_client_files_server_never_opens_a_path(self) -> None:
        invoke, seen = recorder()
        rec, _ = call({"file": str(self.ts)}, invoke, files="client")
        self.assertEqual(rec["error"], "file-not-resolved")
        self.assertEqual(seen, [])
        rec, _ = call(
            {"script": CHECK_TS, "lang": "ts", "source": "check.ts"},
            invoke,
            files="client",
        )  # what the client sends
        self.assertTrue(rec["ok"])
        self.assertIn("--source=check.ts", seen[0][0])

    def test_argument_rules(self) -> None:
        invoke, seen = recorder()
        self.assertEqual(
            call({"file": str(self.ts), "script": "x"}, invoke)[0]["error"], "usage"
        )
        self.assertEqual(
            call({"file": str(self.ts), "lang": "js"}, invoke)[0]["error"], "usage"
        )
        self.assertEqual(call({}, invoke)[0]["error"], "usage")
        self.assertEqual(
            call({"script": "x", "source": "a.ts"}, invoke)[0]["error"], "usage"
        )  # source comes only from a file
        self.assertEqual(seen, [])
        schema = next(s for n, _, s in MCP.TOOLS if n == "execute")
        self.assertIn("file", schema["properties"])
        self.assertEqual(schema["required"], [])

    def test_cli_and_mcp_send_the_same_run_call(self) -> None:
        """A4: `frostline run FILE` from the laptop and execute({file}) reach the box as the same `run -` call."""
        invoke, seen = recorder()
        call({"file": str(self.ts)}, invoke)
        mcp_argv = [x for x in seen[0][0] if x not in ("--json", "--mcp-images")]
        runs = []
        t = SimpleNamespace(
            run=lambda argv, stdin=None, **_: (
                runs.append((argv, stdin)) or SimpleNamespace(returncode=0)
            )
        )
        self.assertEqual(C.run_remote(t, [], [str(self.ts)]), 0)
        self.assertEqual(runs[0][0], mcp_argv)
        self.assertEqual(runs[0][1], seen[0][1])


class ClientRun(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.runs = []
        self.t = SimpleNamespace(
            run=lambda argv, stdin=None, **_: (
                self.runs.append((argv, stdin)) or SimpleNamespace(returncode=3)
            )
        )

    def test_relative_path_flags_and_device(self) -> None:
        (self.d / "check.ts").write_text(CHECK_TS)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            self.assertEqual(
                C.run_remote(
                    self.t,
                    ["--device", "d2"],
                    ["check.ts", "--timeout", "30", "--json"],
                ),
                3,
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(
            self.runs[0],
            (
                [
                    "--device",
                    "d2",
                    "run",
                    "-",
                    "--lang",
                    "ts",
                    "--source=check.ts",
                    "--timeout",
                    "30",
                    "--json",
                ],
                CHECK_TS.encode(),
            ),
        )

    def test_stdin_passthrough_and_other_forms(self) -> None:
        old = sys.stdin
        sys.stdin = SimpleNamespace(buffer=io.BytesIO(CHECK_TS.encode()))
        try:
            C.run_remote(self.t, [], ["-", "--lang", "ts"])
        finally:
            sys.stdin = old
        self.assertEqual(
            self.runs[0], (["run", "-", "--lang", "ts"], CHECK_TS.encode())
        )
        for rest in (["show"], ["list"], ["-c", "d.look()"], []):
            self.assertIsNone(C.run_remote(self.t, [], rest))

    def test_file_errors_and_lang_conflict(self) -> None:
        with self.assertRaises(C.Fail) as e:
            C.run_remote(self.t, [], [str(self.d / "none.ts")])
        self.assertEqual(e.exception.record()["error"], "file-not-found")
        (self.d / "x.ts").write_text(CHECK_TS)
        with self.assertRaises(C.Fail) as e:
            C.run_remote(self.t, [], [str(self.d / "x.ts"), "--lang", "js"])
        self.assertEqual(e.exception.error, "usage")
        self.assertEqual(self.runs, [])


class ClientMcpFilter(unittest.TestCase):
    BOX = textwrap.dedent("""
        import json, sys
        for line in sys.stdin:
            m = json.loads(line)
            print(json.dumps({"jsonrpc": "2.0", "id": m.get("id"), "result": {"echo": m.get("params")}}), flush=True)
        """)

    def test_file_is_sent_as_text_and_failures_answer_locally(self) -> None:
        d = Path(scratch_dir(self.addCleanup))
        (d / "check.ts").write_text(CHECK_TS)
        box = d / "box.py"
        box.write_text(self.BOX)
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"file": str(d / "check.ts")},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"file": "/work/checks/no.ts"},
                },
            },
        ]
        child = subprocess.Popen(
            [sys.executable, str(box)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        out = io.BytesIO()
        stdin = io.BytesIO(b"".join((json.dumps(m) + "\n").encode() for m in lines))
        self.assertEqual(C.mcp_filter(child, stdin, out), 0)
        answers = {
            m["id"]: m for m in map(json.loads, out.getvalue().decode().splitlines())
        }
        self.assertEqual(answers[1]["result"]["echo"], None)
        self.assertEqual(
            answers[2]["result"]["echo"]["arguments"],
            {"script": CHECK_TS, "lang": "ts", "source": "check.ts"},
        )
        local = json.loads(answers[3]["result"]["content"][0]["text"])
        self.assertEqual((local["error"], local["where"]), ("file-not-found", "agent"))
        self.assertTrue(answers[3]["result"]["isError"])

    def test_mixed_arguments_are_refused_before_the_box(self) -> None:
        item = {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "execute", "arguments": {"file": "x.ts", "script": "y"}},
        }
        forward, answer = C.mcp_execute_file(item)
        self.assertIsNone(forward)
        self.assertEqual(
            json.loads(answer["result"]["content"][0]["text"])["error"], "usage"
        )
        plain = {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "execute", "arguments": {"script": "y"}},
        }
        self.assertEqual(C.mcp_execute_file(plain), (plain, None))


class FlowHeader(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        orig = (F.read_session, F.fixture)
        self.addCleanup(
            lambda: (
                setattr(F, "read_session", orig[0]),
                setattr(F, "fixture", orig[1]),
            )
        )
        setattr(F, "read_session", lambda: {"app": {"bundle_id": "dev.example.board"}})  # noqa: B010
        setattr(F, "fixture", lambda cur: None)  # noqa: B010

    def test_missing_header_names_the_exact_lines(self) -> None:
        for body in ("- tapOn: Sign in\n", "name: signin\n---\n- tapOn: Sign in\n"):
            p = self.d / "signin.yaml"
            p.write_text(body)
            with self.assertRaises(F.FlowHeaderMissing) as e:
                F.flow_load(p)
            self.assertEqual(e.exception.fix, "appId: dev.example.board\n---\n")
            self.assertIn("signin.yaml", e.exception.extra["next"])
        with self.assertRaises(
            F.FlowHeaderMissing
        ) as e:  # --app names the bundle the header must carry
            F.flow_load(p, selected={"bundle_id": "dev.example.other", "app": "/x.app"})
        self.assertEqual(e.exception.fix, "appId: dev.example.other\n---\n")
        p.write_text("appId: dev.example.board\n---\n- tapOn: Sign in\n")
        self.assertEqual(F.flow_load(p)[0]["appId"], "dev.example.board")

    def test_invalid_yaml_names_the_place(self) -> None:
        p = self.d / "bad.yaml"
        p.write_text("appId: a\n---\n- tapOn: [unclosed\n")
        with self.assertRaisesRegex(
            F.FlowInvalid, r"not valid YAML \(line \d+, column \d+\)"
        ):
            F.flow_load(p)
        self.assertEqual(F.EXIT["flow-invalid"], 2)

    def test_typed_kind_and_exit(self) -> None:
        self.assertEqual(F.EXIT["flow-header-missing"], 2)
        import frostline_errors as ERR

        contract = json.loads((HERE / "verbs.json").read_text())["code_mode"][
            "check_files"
        ]
        self.assertFalse(
            set(contract["errors"] + ["use-execute-file"]) - ERR.ERROR_CLASSES
        )  # never rewritten to internal


class VerbRedirect(unittest.TestCase):
    def test_flow_verb_is_redirected_to_a_file_run(self) -> None:
        calls = []
        broker = RUN.Broker(
            lambda argv, run_id, **_: calls.append(argv) or {"ok": True},
            run_id="r-test",
            journal=False,
        )
        reply = broker.handle(
            {"op": "verb", "args": {"name": "flow", "args": {"pos": ["checks/x.yaml"]}}}
        )
        self.assertEqual(reply["error"], "use-execute-file")
        self.assertIn("execute({file: PATH})", reply["message"])
        self.assertEqual(calls, [])
        self.assertIsNotNone(broker.first_failure)  # a check that used it fails
        self.assertNotIn(
            "flow", json.loads((HERE / "verbs.json").read_text())["code_mode"]["routes"]
        )


class RunFlowKind(unittest.TestCase):
    def test_flow_text_runs_as_one_flow_call_in_the_run_envelope(self) -> None:
        import contextlib
        from unittest import mock

        import frostline_client_main as M

        seen = {}

        def capped(
            argv: list, *, env: dict | None = None, timeout: float, **_: object
        ) -> tuple:
            path = Path(argv[argv.index("flow") + 1])
            seen.update(
                argv=argv,
                text=path.read_text(),
                mode=path.stat().st_mode & 0o777,
                timeout=timeout,
            )
            staged = f"/var/tmp/frostline-stage-1000/xab12/{path.parent.name}/{path.name}"  # the member front's copy
            reply = {
                "ok": False,
                "cmd": "flow",
                "error": "flow-header-missing",
                "file": staged,
                "fix": "appId: a.b\n---\n",
                "message": f"{path.name} has no header",
            }
            return json.dumps(reply).encode() + b"\n", 2, "ok"

        out = io.StringIO()
        with (
            mock.patch.object(RUN, "run_capped", capped),
            contextlib.redirect_stdout(out),
        ):
            rc = M.flow_text_as_caller(
                "- back\n",
                "signin.yaml",
                "d2",
                None,
                30.0,
                RUN.DEFAULT_OUT_TOKENS,
                True,
                lambda *a: self.fail(a),
            )
        rec = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual(rc, 2)
        self.assertEqual(
            (rec["cmd"], rec["kind"], rec["source"], rec["error"], rec["file"]),
            ("run", "flow", "signin.yaml", "flow-header-missing", "signin.yaml"),
        )
        self.assertEqual(rec["fix"], "appId: a.b\n---\n")
        self.assertEqual(seen["text"], "- back\n")
        self.assertEqual(seen["mode"], 0o644)
        self.assertEqual(
            seen["argv"][-5:], ["--device", "d2", "flow", seen["argv"][-2], "--json"]
        )
        self.assertEqual(seen["timeout"], 30.0)
        self.assertFalse(
            Path(seen["argv"][-2]).exists()
        )  # the copy is gone after the run


if __name__ == "__main__":
    unittest.main()
