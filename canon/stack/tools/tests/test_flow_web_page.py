"""A flow of Maestro for a web page is no flow for an app: it is refused by that name, before anything runs."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-flow-web-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402


class WebPage(unittest.TestCase):
    def load(self, text: str) -> dict:
        folder = Path(scratch_dir(prefix="fl-flow-web-flow-"))
        (folder / "main.yaml").write_text(text)
        (folder / "page.yaml").write_text(
            "url: https://example.com\n---\n- launchApp\n"
        )
        with mock.patch.object(F, "read_session", return_value={}):
            return F.flow_load(folder / "main.yaml")[0]

    def test_an_address_is_no_app(self) -> None:
        for head in (
            "url: https://example.com/a",
            "appId: http://127.0.0.1:7357/a.html",
            "appId: HTTPS://example.com",
        ):
            with (
                self.subTest(head=head),
                self.assertRaisesRegex(
                    F.FlowSpecError, "main.yaml tests a web page .*stays with Maestro"
                ),
            ):
                self.load(head + "\n---\n- launchApp\n")

    def test_a_flow_that_runs_one(self) -> None:
        with self.assertRaisesRegex(F.FlowSpecError, "page.yaml tests a web page"):
            self.load("appId: dev.example.app\n---\n- runFlow: page.yaml\n")

    def test_an_app_stays_an_app(self) -> None:
        for name in ("dev.example.app", "http.example.app"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.load(f"appId: {name}\n---\n- launchApp\n")["appId"], name
                )


if __name__ == "__main__":
    unittest.main()
