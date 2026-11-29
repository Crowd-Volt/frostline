import argparse
import base64
import functools
import json
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_project as project
import session_store_fake as SSF  # noqa: E402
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

    def test_web_url_switches_only_the_observed_foreground_session(self) -> None:
        before = dict(self.session, id="settings")
        browser = {
            "id": "browser",
            "app": {"bundle_id": F.H.SAFARI_BUNDLE},
            "variant": "webkit",
        }
        with (
            patch.object(F, "live_session", side_effect=[before, browser]),
            patch.object(F.H, "resolve_registry_app", return_value="/Safari.app"),
            patch.object(F, "_down_own_session", return_value={"ok": True}) as stop,
            patch.object(
                F, "_launch_up", return_value={"ok": True, "session": "browser"}
            ) as launch,
        ):
            self.assertIs(F._open_url_session("https://example.com"), browser)
        stop.assert_called_once_with("settings")
        self.assertEqual(launch.call_args.args[0].target, "safari")
        self.assertEqual(launch.call_args.args[0].variant, "webkit")

    def test_web_url_refuses_a_racing_foreground_switch(self) -> None:
        before = dict(self.session, id="settings")
        with (
            patch.object(F, "live_session", return_value=before),
            patch.object(F.H, "resolve_registry_app", return_value="/Safari.app"),
            patch.object(
                F, "_down_own_session", return_value={"ok": True, "not_current": True}
            ),
            patch.object(F, "_launch_up") as launch,
            self.assertRaises(F.Fail) as error,
        ):
            F._open_url_session("https://example.com")
        self.assertFalse(error.exception.extra["delivered"])
        launch.assert_not_called()

    def test_web_url_keeps_a_webkit_browser_running(self) -> None:
        browser = {
            "id": "browser",
            "app": {"bundle_id": F.H.SAFARI_BUNDLE},
            "variant": "webkit",
        }
        with (
            patch.object(F, "live_session", return_value=browser),
            patch.object(F, "_down_own_session") as stop,
        ):
            self.assertIs(F._open_url_session("http://example.com"), browser)
        stop.assert_not_called()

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

    def test_delivers_without_variant_and_returns_new_frame(self) -> None:
        before = {"source": [1, 2], "count": 4}
        new = dict(before, count=5, present_ns=123)
        with (
            patch.object(F, "read_session", return_value=None),
            patch.object(F, "live_session", return_value=self.session),
            patch.object(
                F, "text_cmd", return_value={"status": "ok", "delivered": True}
            ) as send,
            patch.object(
                F,
                "flow_frame",
                side_effect=[(b"old", before), (b"old", before), (b"new", new)],
            ),
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "interface_frame", return_value=(b"new", 1, 1)),
            patch.object(F, "png_bytes", return_value=b"png"),
        ):
            result = F.open_url(argparse.Namespace(url="Toy://a%20b", inline_png=True))
        send.assert_called_once_with(
            self.session, "open-url", "Toy://a%20b", timeout=12, forget=True
        )
        self.assertTrue(result["delivered"])
        self.assertEqual(result["frame"]["present_count"], 5)
        self.assertEqual(base64.b64decode(result["frame"]["png_b64"]), b"png")

    def test_default_returns_only_frame_metadata_without_writing_png(self) -> None:
        source = [1, 2]
        before = {"source": source}
        new = {"source": source, "count": 1, "present_ns": 123}
        args = F.parser().parse_args(["open-url", "--", "toy://test"])
        with (
            patch.object(F, "read_session", return_value=None),
            patch.object(F, "live_session", return_value=self.session),
            patch.object(F, "deliver_url", return_value="toy"),
            patch.object(
                F,
                "flow_frame",
                side_effect=[(None, before), (b"untracked", before), (b"new", new)],
            ),
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "interface_frame", return_value=(b"new", 1, 1)),
            patch.object(F, "png_bytes", return_value=b"png") as encode,
        ):
            result = F.open_url(args)
        self.assertEqual(
            result["frame"],
            {"present_count": 1, "present_ns": 123, "skipped": 0, "w": 1, "h": 1},
        )
        encode.assert_not_called()
        self.assertFalse((self.root / "shots").exists())

    def test_web_reload_can_keep_the_same_presentation(self) -> None:
        browser = {
            "id": "browser",
            "app": {"bundle_id": F.H.SAFARI_BUNDLE},
            "variant": "webkit",
        }
        frame = {"source": [1, 2], "count": 5, "present_ns": 123}
        with (
            patch.object(F, "live_session", return_value=browser),
            patch.object(F, "deliver_url", return_value="https"),
            patch.object(F, "flow_frame", return_value=(b"same", frame)),
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "interface_frame", return_value=(b"same", 1, 1)),
        ):
            result = F.open_url(
                argparse.Namespace(url="https://example.com", inline_png=False)
            )
        self.assertTrue(result["delivered"])
        self.assertEqual(result["frame"]["present_count"], 5)
        self.assertEqual(result["frame"]["skipped"], 0)

    def test_an_accepted_url_without_a_new_frame_is_a_success(self) -> None:
        """The DJ team, 11-29: a dev client downloaded its bundle before drawing, and openUrl threw `timeout` after 4.3 s
        although the link had opened. Delivery is UIKit's acknowledgement; the frame is evidence when one arrives."""
        still = {"source": [1, 2], "count": 4}
        clock = iter(range(0, 100))
        for name, frames in (
            ("no frame source", [(None, {"source": None})] * 2),
            ("the screen never redrew", [(b"old", still)] * 20),
        ):
            with (
                self.subTest(name),
                patch.object(F, "read_session", return_value=None),
                patch.object(F, "live_session", return_value=self.session),
                patch.object(F, "deliver_url", return_value="toy"),
                patch.object(F, "flow_frame", side_effect=frames),
                patch.object(F, "app_pid", return_value=4242),
                patch.object(F.URL.time, "monotonic", side_effect=lambda: next(clock)),
                patch.object(F.URL.time, "sleep"),
            ):
                result = F.open_url(
                    argparse.Namespace(url="toy://test", inline_png=True)
                )
            self.assertEqual(
                (result["ok"], result["delivered"], result["scheme"], result["frame"]),
                (True, True, "toy", None),
            )
            self.assertIn("expect --visible", result["next"])

    def test_wait_sets_how_long_a_new_frame_is_awaited(self) -> None:
        """REVIEW-1795 N2: openUrl's `wait` was checked and then dropped, so the frame wait stayed at 4 s."""
        still = {"source": [1, 2], "count": 4}
        late = dict(still, count=5, present_ns=123)
        for given, scale, found in ((None, 1, False), ("9", 1, True), (None, 3, True)):
            args = F.parser().parse_args(
                ["open-url", *(["--wait", given] if given else []), "toy://test"]
            )
            session = dict(self.session, time_scale={"n": scale})
            clock = [0.0]
            # the app draws its new screen 6 s after the link
            frame = functools.partial(
                lambda now, _s: (b"new", late) if now[0] >= 6 else (b"old", still),
                clock,
            )
            tick = functools.partial(
                lambda now, _seconds: now.__setitem__(0, now[0] + 0.5), clock
            )

            with (
                self.subTest(wait=given, time_scale=scale),
                patch.object(F, "read_session", return_value=None),
                patch.object(F, "live_session", return_value=session),
                patch.object(F, "deliver_url", return_value="toy"),
                patch.object(F, "flow_frame", side_effect=frame),
                patch.object(F, "app_pid", return_value=4242),
                patch.object(F, "scene_orientation", return_value=1),
                patch.object(F, "interface_frame", return_value=(b"new", 1, 1)),
                patch.object(
                    F.URL.time,
                    "monotonic",
                    side_effect=functools.partial(clock.__getitem__, 0),
                ),
                patch.object(F.URL.time, "sleep", side_effect=tick),
            ):
                self.assertEqual(F.open_url(args)["frame"] is not None, found)

    def test_a_wait_out_of_range_opens_nothing(self) -> None:
        for given in ("0.01", "21", "soon"):
            args = F.parser().parse_args(["open-url", "--wait", given, "toy://test"])
            with (
                self.subTest(given),
                patch.object(F, "read_session", return_value=None),
                patch.object(F, "live_session", return_value=self.session),
                patch.object(F, "deliver_url") as deliver,
                self.assertRaises(F.Fail) as raised,
            ):
                F.open_url(args)
            self.assertEqual(raised.exception.kind, "usage")
            deliver.assert_not_called()

    def test_an_app_that_died_on_the_link_is_not_a_success(self) -> None:
        """REVIEW-1795 B1: UIKit's acknowledgement comes before the app handles the URL; no new frame and no app process
        is the app exiting on the link, not a slow load."""
        clock = iter(range(0, 100))
        with (
            patch.object(F, "read_session", return_value=None),
            patch.object(F, "live_session", return_value=self.session),
            patch.object(F, "deliver_url", return_value="toy"),
            patch.object(F, "flow_frame", side_effect=[(None, {"source": None})] * 2),
            patch.object(F, "app_pid", return_value=None),
            patch.object(F.URL.time, "monotonic", side_effect=lambda: next(clock)),
            patch.object(F.URL.time, "sleep"),
        ):
            with self.assertRaises(F.Fail) as raised:
                F.open_url(argparse.Namespace(url="toy://test", inline_png=False))
        self.assertEqual(raised.exception.kind, "gone")

    def test_explicit_png_skips_oversized_images_and_accepts_bare_separator(
        self,
    ) -> None:
        args = F.parser().parse_args(["open-url", "--inline-png", "--", "toy://test"])
        before = {"source": [1, 2], "count": 4}
        new = dict(before, count=5, present_ns=123)
        with (
            patch.object(F, "read_session", return_value=None),
            patch.object(F, "live_session", return_value=self.session),
            patch.object(F, "deliver_url", return_value="toy"),
            patch.object(F, "flow_frame", side_effect=[(None, before), (b"new", new)]),
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "interface_frame", return_value=(b"new", 1, 1)),
            patch.object(F, "png_bytes", return_value=b"x" * (512 * 1024 + 1)),
        ):
            result = F.open_url(args)
        self.assertEqual(result["frame"]["png_omitted"], "size-limit")
        self.assertNotIn("png_b64", result["frame"])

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

    def test_transcript_keeps_delivery_evidence_without_url_or_png(self) -> None:
        SSF.STORE.put("@solo", self.session)
        result = {
            "cmd": "open-url",
            "delivered": True,
            "frame": {"present_count": 1, "png_b64": "imagepayload"},
        }
        with (
            patch.dict(F.CALL, {"argv": ["open-url", "toy://secret"]}),
        ):
            F.transcript(result)
        row = json.loads((self.root / "agent-calls.jsonl").read_text())
        self.assertEqual(row["argv"], ["open-url"])
        self.assertEqual(row["result"]["frame"], {"present_count": 1})
