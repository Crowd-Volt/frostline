"""Every inner call of an MCP session's execute carries the session and the MCP marker to the front, whatever origin marker the
MCP server's environment also had (REVIEW-2006 G1, G2): the front then marks it run_owner_only with the session, which the core's
custody check keys on (cmd/frostline TestWireSession, cmd/frostline-core TestCodeModeCustodyEveryVerb)."""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_client_main as client  # noqa: E402
import frostline_run as RUN  # noqa: E402

MARKED = {"FROSTLINE_MCP_CHILD": "1", "FROSTLINE_SESSION": "sessa"}


class InnerCallsCarryTheSession(unittest.TestCase):
    def test_a_flow_s_call_carries_them_under_every_marker(self) -> None:
        for extra in (
            {},
            {"SSH_ORIGINAL_COMMAND": "frostline mcp"},
            {"FROSTLINE_SERVE_CHILD": "1"},
        ):
            seen: dict[str, Any] = {}

            def capped(
                argv: list[str],
                env: dict[str, str] | None = None,
                timeout: float | None = None,
                seen: dict[str, Any] = seen,
                **_: object,
            ) -> tuple[bytes, int, str]:
                seen.update(argv=argv, env=env)
                return b'{"ok": true, "cmd": "test flow"}', 0, "ok"

            with (
                mock.patch.dict(os.environ, {**MARKED, **extra}),
                mock.patch.object(RUN, "run_capped", side_effect=capped),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                client.flow_text_as_caller(
                    "appId: x\n---\n- stopApp\n",
                    "check.yaml",
                    "a-sessb",
                    None,
                    30.0,
                    None,
                    True,
                    lambda *a, **k: 1,
                )
            with self.subTest(extra=extra):
                self.assertEqual(
                    seen["argv"][seen["argv"].index("--device") + 1], "a-sessb"
                )
                for key, value in {**MARKED, **extra}.items():
                    self.assertEqual(seen["env"].get(key), value)

    def test_a_code_mode_call_s_env_keeps_them(self) -> None:
        with mock.patch.dict(
            os.environ, {**MARKED, "SSH_ORIGINAL_COMMAND": "frostline mcp"}
        ):
            env = dict(
                client.env_for(True), FROSTLINE_RUN_ID="r-1"
            )  # _exec_cli's environment
        for key, value in MARKED.items():
            self.assertEqual(env[key], value)
        self.assertEqual(env["FROSTLINE_RUN_ID"], "r-1")


if __name__ == "__main__":
    unittest.main()
