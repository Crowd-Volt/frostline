import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_project as project
from test_flow_maestro import F


class OpenURL(unittest.TestCase):
    def setUp(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        bundle = self.root / "expanded" / "Toy.app"
        bundle.mkdir(parents=True)
        (bundle / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleURLTypes": [
                        {"CFBundleURLSchemes": ["Toy", "toy", "demo"]},
                        {"CFBundleURLSchemes": "malformed"},
                    ],
                },
                fmt=plistlib.FMT_BINARY,
            )
        )
        self.session = {
            "app": {"dir": tmp, "app_name": "Toy.app"},
            "run": tmp,
            "fixture_routes": ["toy://fixture", "other://fixture"],
        }

    def test_reports_registered_schemes_and_matching_routes(self) -> None:
        self.assertEqual(
            F.url_routes(self.session),
            {
                "url_schemes": ["demo", "toy"],
                "fixture_routes": ["toy://fixture"],
            },
        )

    def test_profile_accepts_repeated_static_fixture_routes(self) -> None:
        folder = self.root / ".frostline"
        folder.mkdir()
        (folder / "project.yaml").write_text(
            "fixture_route: toy://one\nfixture_route: toy://two?scene=b\n"
        )
        settings, problems = project.read_project_file(self.root)
        self.assertEqual(problems, [])
        self.assertEqual(settings["fixture_routes"], ["toy://one", "toy://two?scene=b"])

    def test_rejects_other_schemes_and_literal_whitespace_before_sending(self) -> None:
        with patch.object(F, "text_cmd") as send:
            for url in ("other://test", "toy://with space", "toy://one\nextra"):
                with self.subTest(url=url), self.assertRaises(F.Fail) as err:
                    F.deliver_url(self.session, url)
                self.assertFalse(err.exception.extra["delivered"])
            send.assert_not_called()

    def test_native_refusal_is_not_a_delivery(self) -> None:
        with patch.object(
            F, "text_cmd", return_value={"status": "ok", "delivered": False}
        ):
            with self.assertRaises(F.Fail) as err:
                F.deliver_url(self.session, "toy://test")
        self.assertFalse(err.exception.extra["delivered"])

    def test_oversized_fixture_route_is_not_projected(self) -> None:
        route = "toy://" + "x" * project.FIXTURE_ROUTE_MAX
        routes = self.session["fixture_routes"]
        assert isinstance(routes, list)
        routes.append(route)
        self.assertEqual(
            F.url_routes(self.session)["fixture_routes"], ["toy://fixture"]
        )
        folder = self.root / ".frostline"
        folder.mkdir()
        (folder / "project.yaml").write_text(f"fixture_route: {route}\n")
        settings, problems = project.read_project_file(self.root)
        self.assertEqual(settings["fixture_routes"], [])
        self.assertTrue(problems)


class OpenLinkSettles(unittest.TestCase):
    """ci-proof-01: a flow's openLink through typed delivery settles before the next step, as the system URL path
    does; without it the next tap landed on the screen the link was leaving."""

    def test_typed_delivery_settles_after_delivering(self) -> None:
        calls = []
        session = {"variant": None}
        with (
            patch.object(F, "registered_url_schemes", return_value={"toy"}),
            patch.object(
                F,
                "deliver_url",
                side_effect=lambda s, url: calls.append("deliver") or "toy",
            ),
            patch.object(
                F,
                "flow_settle",
                side_effect=lambda s, *a, **k: calls.append(("settle",) + a),
            ),
        ):
            out = F.flow_open_link(session, {"link": "toy:///lab?state=error"}, {})
        self.assertEqual(out, {"opened": "toy:", "via": "UIKit"})
        self.assertEqual(calls, ["deliver", ("settle", 800, 5.0)])
