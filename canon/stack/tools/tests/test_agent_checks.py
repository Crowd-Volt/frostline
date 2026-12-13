"""Slice A: a check file saved where the agent is runs as itself, by its text.

Covers the box's resolver contract (frostline_run.agent_file, behind `frostline run FILE`), the typed flow header error and the
code-mode typed path for staged flows. MCP execute({file}) in both server modes is the Go front's (canon/go/api/mcp)."""

import io
import json
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-agent-checks-"))

import frostline_core as F  # noqa: E402
import frostline_run as RUN  # noqa: E402

CHECK_TS = 'd.tap({label: "Notes"});\nd.wait({label: "(untitled)", timeout: 10});\n'


def box_record(path: str) -> dict:
    try:
        return RUN.agent_file(path)
    except RUN.AgentFileError as error:
        return error.record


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
            RUN.agent_file(self.write("checks/a.ts", CHECK_TS)),
            {"script": CHECK_TS, "lang": "ts", "source": "a.ts"},
        )
        self.assertEqual(
            RUN.agent_file(self.write("b.yaml", "appId: x\n---\n- back\n"))["lang"],
            "flow",
        )
        self.assertEqual(RUN.agent_file(self.write("c.JS", "d.look();"))["lang"], "js")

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

    def test_a_link_is_refused_and_a_regular_file_still_reads(self) -> None:
        real = self.write("real.ts", CHECK_TS)
        link = self.d / "x.ts"
        os.symlink(real, link)
        rec = box_record(str(link))
        self.assertEqual(
            (rec["error"], rec["message"]),
            ("file-not-text", f"{link} is not a regular file"),
        )
        self.assertEqual(RUN.agent_file(real)["script"], CHECK_TS)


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


class StagedFlow(unittest.TestCase):
    def test_machine_paths_are_refused_by_the_broker(self) -> None:
        calls = []
        broker = RUN.Broker(
            lambda argv, run_id, **_: calls.append(argv) or {"ok": True},
            run_id="r-test",
            journal=False,
        )
        reply = broker.handle(
            {
                "op": "device",
                "args": {
                    "path": "test.flow",
                    "options": {"file": "/private/flow.yaml"},
                },
            }
        )
        self.assertEqual(reply["error"], "usage")
        self.assertEqual(reply["accepted"], RUN.call_declaration("test.flow"))
        self.assertEqual(calls, [])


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
            seen["argv"][-6:],
            ["--device", "d2", "test", "flow", seen["argv"][-2], "--json"],
        )
        self.assertEqual(seen["timeout"], 30.0)
        self.assertFalse(
            Path(seen["argv"][-2]).exists()
        )  # the copy is gone after the run


if __name__ == "__main__":
    unittest.main()
