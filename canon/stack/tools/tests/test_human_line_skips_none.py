"""The generic human line of a reply with no renderer of its own names only the values a reply has (dogfood 12-14)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H  # noqa: E402


class GenericLine(unittest.TestCase):
    def test_a_value_the_reply_does_not_have_is_left_out(self) -> None:
        ui = mock.Mock(mark=lambda k: "ok", c=lambda code, t: t)
        reply = {
            "ok": True,
            "file": "/home/u/parity.yaml",
            "name": None,
            "appId": "dev.example.app",
            "app_id_alias": None,
            "steps": [{"step": "1"}],
            "passed": 10,
        }
        line = H.render(ui, "flow", reply)[0]
        self.assertEqual(
            line,
            "ok flow · file /home/u/parity.yaml, appId dev.example.app, passed 10",
        )
        self.assertNotIn("None", line)


if __name__ == "__main__":
    unittest.main()
