"""DJ trace audit 2026-11-18, item T7 (sections 6 and 8). The agent learned by trial that the DJ dev client needs
    up {app: DJ, minutes: 60, variant: indiummetal, timezone: America/New_York}
(180 minutes failed, no indiummetal = no Skia, the default zone made the NYC shows read wrong), repeated it on every `up`
and saved it in its own memory. `add` already keeps metro_url beside the app; the launch that worked is kept there too and
the next `up DJ` replays it."""

import argparse
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import session_store_fake as SSF
from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="launch-recipe-"))
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location("fl_djrecipe", HERE / "frostline_core.py")
assert spec and spec.loader
fl = importlib.util.module_from_spec(spec)
with mock.patch.object(sys, "argv", ["frostline"]):
    spec.loader.exec_module(fl)
H = fl.H
SSF.install()  # the registry's records are the core's: a fake of its _session verb answers

WORKED = {"variant": "indiummetal", "minutes": 60, "timezone": "America/New_York"}


def ns(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(
        **dict(dict(variant="", minutes=23, timezone=None, no_recipe=False), **kw)
    )


from frostline_commands import up_effects  # noqa: E402


class Replay(unittest.TestCase):
    def test_a_plain_up_gets_the_options_of_the_launch_that_worked(self) -> None:
        a = ns()
        given, replayed = H.up_recipe(a, dict(WORKED, at=1), [])
        self.assertEqual(
            (a.variant, a.minutes, a.timezone), ("indiummetal", 60, "America/New_York")
        )
        self.assertEqual(replayed, WORKED)
        self.assertEqual(given, {"variant": None, "minutes": None, "timezone": None})

    def test_an_option_the_caller_gives_wins_and_the_rest_is_replayed(self) -> None:
        a = ns(minutes=180, variant="indiummetal+alertallow")
        given, replayed = H.up_recipe(
            a, WORKED, ["--variant=indiummetal+alertallow", "--minutes", "180"]
        )
        self.assertEqual(
            (a.variant, a.minutes, a.timezone),
            ("indiummetal+alertallow", 180, "America/New_York"),
        )
        self.assertEqual(replayed, {"timezone": "America/New_York"})
        self.assertEqual(
            given,
            {"variant": "indiummetal+alertallow", "minutes": 180, "timezone": None},
        )

    def test_no_recipe_no_stored_recipe_and_a_tz_token_in_the_variant(self) -> None:
        a = ns(no_recipe=True)
        self.assertEqual(H.up_recipe(a, WORKED, [])[1], {})
        self.assertEqual((a.variant, a.minutes, a.timezone), ("", 23, None))
        self.assertEqual(H.up_recipe(ns(), None, [])[1], {})
        a = ns(variant="tz.Europe.Paris")
        self.assertNotIn(
            "timezone", H.up_recipe(a, WORKED, ["--variant=tz.Europe.Paris"])[1]
        )

    def test_a_stored_minutes_value_this_kit_refuses_is_not_replayed(self) -> None:
        a = ns()
        self.assertNotIn("minutes", H.up_recipe(a, dict(WORKED, minutes=99999), [])[1])
        self.assertEqual(a.minutes, 23)


class Store(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = argparse.Namespace(state=Path(self.tmp.name))
        self.apps = H.apps_dir(self.cfg)
        (self.apps / "DJ.app").mkdir(parents=True)
        self.app = self.apps / "DJ.app"

    def test_the_recipe_is_kept_beside_the_options_add_stored(self) -> None:
        SSF.put_app(
            "DJ", launch={"metro_url": "127.0.0.1:8081", "metro_bundle_sha256": None}
        )
        r = H.save_recipe(self.cfg, self.app, WORKED, now=100)
        self.assertEqual(r, dict(WORKED, at=100))
        kept = H.launch_settings(self.app, self.cfg)
        self.assertNotIn("metro_url", kept)
        self.assertEqual(kept["recipe"], dict(WORKED, at=100))

    def test_a_plain_launch_does_not_erase_it_and_the_same_recipe_is_not_rewritten(
        self,
    ) -> None:
        H.save_recipe(self.cfg, self.app, WORKED, now=100)
        self.assertEqual(
            H.save_recipe(self.cfg, self.app, {}, now=200), dict(WORKED, at=100)
        )
        self.assertEqual(
            H.save_recipe(self.cfg, self.app, WORKED, now=300), dict(WORKED, at=100)
        )
        self.assertEqual(
            H.save_recipe(self.cfg, self.app, dict(WORKED, minutes=30), now=400),
            dict(WORKED, minutes=30, at=400),
        )

    def test_nothing_is_written_beside_an_app_outside_the_store(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            mine = Path(d) / "Mine.app"
            mine.mkdir()
            self.assertIsNone(H.save_recipe(self.cfg, mine, WORKED))
            self.assertEqual(os.listdir(d), ["Mine.app"])
            self.assertEqual(SSF.STORE.apps, {})

    def test_the_recipe_is_a_record_of_the_store_never_a_file_beside_the_app(
        self,
    ) -> None:
        H.save_recipe(self.cfg, self.app, WORKED, now=100)
        self.assertEqual(sorted(os.listdir(self.apps)), ["DJ.app"])
        self.assertEqual(SSF.STORE.apps["DJ"]["launch"]["recipe"]["minutes"], 60)

    def test_second_member_cannot_select_the_app_nor_read_or_overwrite_its_recipe(
        self,
    ) -> None:
        app = self.apps / "alice" / "DJ.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "example.test"})
        )
        for member, expected in [("alice", WORKED), ("bob", None)]:
            with (
                mock.patch.object(H, "CALLER", member),
                mock.patch.object(H, "RECIPE_GATED", False),
            ):
                saved = H.save_recipe(self.cfg, app, WORKED, now=100)
                self.assertEqual(saved, dict(WORKED, at=100) if expected else None)
                # root ruling 11-29 (REVIEW-1799): another account's private app is not selectable by OWNER/NAME either
                self.assertEqual(
                    H.resolve_registry_app(self.cfg, "alice/DJ"),
                    str(app) if expected else None,
                )
                self.assertEqual(
                    H.list_apps(self.cfg)[0].get("launch", {}).get("recipe"), saved
                )
                if expected:
                    self.assertEqual(self.configured_minutes("alice/DJ"), 60)
        with mock.patch.object(H, "CALLER", "alice"):
            self.assertEqual(
                H.launch_settings(app, self.cfg)["recipe"], dict(WORKED, at=100)
            )

    def test_an_admin_who_selects_another_accounts_app_does_not_get_its_recipe(
        self,
    ) -> None:
        # REVIEW-1799b N3: since the root ruling only an admin is a non-owner who can still select a private app
        app = self.apps / "alice" / "DJ.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "example.test"})
        )
        with (
            mock.patch.object(H, "CALLER", "alice"),
            mock.patch.object(H, "RECIPE_GATED", False),
        ):
            self.assertEqual(
                H.save_recipe(self.cfg, app, WORKED, now=100), dict(WORKED, at=100)
            )
        with (
            mock.patch.object(H, "CALLER", "carol"),
            mock.patch.object(H.USERS, "is_admin", return_value=True),
            mock.patch.object(H, "RECIPE_GATED", False),
        ):
            self.assertEqual(H.resolve_registry_app(self.cfg, "alice/DJ"), str(app))
            self.assertEqual(self.configured_minutes("alice/DJ"), 23)

    def configured_minutes(self, target: str) -> int:
        """the lifetime `up TARGET` (23 minutes unless a recipe says else) is configured with, stopped before it launches"""
        with (
            mock.patch.object(fl, "CFG", self.cfg),
            mock.patch.object(fl, "GATED", False),
            mock.patch.object(fl, "IN_RUN", True),
            mock.patch.object(fl, "CU", mock.Mock()),
            mock.patch.object(
                up_effects.plan,
                "readiness",
                side_effect=RuntimeError("end before launch"),
            ),
        ):
            a = ns(target=target, app=None, timeout=None)
            with self.assertRaisesRegex(RuntimeError, "end before launch"):
                up_effects.configure_launch(a, fl.CommandHost(vars(fl)))
        return a.minutes


class Surface(unittest.TestCase):
    def test_switch_is_in_parser_and_scoped_verb_manifest(self) -> None:
        self.assertTrue(fl.parser().parse_args(["up", "DJ", "--no-recipe"]).no_recipe)
        self.assertIn('"--no-recipe": "F"', (HERE / "verbs.json").read_text())

    def test_minutes_given_is_read_from_the_command_line(self) -> None:
        self.assertTrue(H.explicit_flag(["up", "DJ", "--minutes=60"], "--minutes"))
        self.assertFalse(
            H.explicit_flag(["up", "DJ", "--", "--minutes=60"], "--minutes")
        )
