"""The up handler a typed d.up call reaches: a running app is matched by bundle identity, and its running variant is kept.

The broker side of the typed d.* calls (catalog routes, scopes, argument checks) is canon/go/codemode/run's
misc_typed_code_mode_linux_test.go."""

import unittest
from unittest import mock

from frostline_commands import up, up_effects
from frostline_commands.host import Host
from test_flow_maestro import F


class RunningUp(unittest.TestCase):
    def test_running_up_uses_bundle_identity_and_keeps_the_running_variant(
        self,
    ) -> None:
        session = {
            "id": "judge-run",
            "state": "ready",
            "app": {"app_name": "Pantry Fixed", "bundle_id": "example.Pantry"},
        }
        start = mock.Mock(return_value={"ok": True, "state": "ready"})
        parser = F.parser()
        host = Host(
            {
                "IN_RUN": True,
                "DEVICE": "d2",
                "read_session": lambda: session,
                "supervisor_alive": lambda _: True,
                "_holder": F._holder,
                "_resolve_caller_app": lambda _, name: name,
                "up_phase_times": dict,
                "Fail": F.Fail,
                "H": mock.Mock(app_info=lambda name: {"bundle_id": f"example.{name}"}),
            },
        )

        def cli(*words: str) -> dict:
            """the words a typed d.up becomes (the broker's --json --device d2 dropped)"""
            try:
                return up.COMMAND.handler(
                    up.COMMAND.bind(parser.parse_args(["up", *words])), host
                )
            except F.Fail as error:
                return {
                    "ok": False,
                    "error": error.kind,
                    "message": error.message,
                    **error.extra,
                }

        with mock.patch.object(up_effects, "configure_launch", start):
            self.assertEqual(
                cli("--minutes", "10", "Pantry"),
                {
                    "ok": True,
                    "state": "ready",
                    "session": "judge-run",
                    "device": "d2",
                    "ready_by": None,
                    "already": True,
                },
            )
            refusal = cli("Another")
            self.assertEqual(refusal["error"], "busy")
            self.assertEqual(refusal["running_app"], "Pantry Fixed")
            self.assertIn("Pantry Fixed", refusal["message"])
            start.assert_not_called()
            session["state"] = "ended"
            self.assertTrue(cli("Pantry")["ok"])
            start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
