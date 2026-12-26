"""Slice A: a check file saved where the agent is runs as itself, by its text.

Covers the typed flow header error. The resolver behind `frostline run FILE` (codemode check_file_port_test.go), the broker's
staged flow path (codemode/run misc_staged_flow_linux_test.go), a flow's run envelope (cli/coderun flow_port_test.go) and MCP
execute({file}) in both server modes (canon/go/api/mcp) are the Go front's."""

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
            said = F.ERR.settled(dict(e.exception.extra))
            self.assertIn("signin.yaml", said["hint"])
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


if __name__ == "__main__":
    unittest.main()
