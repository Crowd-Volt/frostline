"""DJ trace audit 2026-11-18, item T7 (sections 6 and 8). The agent learned by trial that the DJ dev client needs
    up {app: DJ, minutes: 60, variant: indiummetal, timezone: America/New_York}
(180 minutes failed, no indiummetal = no Skia, the default zone made the NYC shows read wrong), repeated it on every `up`
and saved it in its own memory. `add` already keeps metro_url beside the app; the launch that worked is kept there too and
the next `up DJ` replays it."""

import argparse
import ast
import importlib.util
import io
import json
import os
import re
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
        **dict(dict(variant=None, minutes=None, timezone=None, no_recipe=False), **kw)
    )


def runner_tokens(name: str) -> frozenset:
    """launch.py's NAME = frozenset({...}) as it stands in the tree"""
    return next(
        ast.literal_eval(n.value.args[0])
        for n in ast.parse((HERE.parent / "runner/launch.py").read_text()).body
        if isinstance(n, ast.Assign)
        and isinstance(n.value, ast.Call)
        and getattr(n.targets[0], "id", "") == name
    )


from frostline_commands import up_effects  # noqa: E402


class Replay(unittest.TestCase):
    def test_a_plain_up_gets_the_options_of_the_launch_that_worked(self) -> None:
        a = ns()
        given, replayed = H.up_recipe(a, dict(WORKED, at=1))
        self.assertEqual(
            (a.variant, a.minutes, a.timezone), ("indiummetal", 60, "America/New_York")
        )
        self.assertEqual(replayed, WORKED)
        self.assertEqual(given, {"variant": None, "minutes": None, "timezone": None})

    def test_an_option_the_caller_gives_wins_and_the_rest_is_replayed(self) -> None:
        a = ns(minutes=180, variant="indiummetal+alertallow")
        given, replayed = H.up_recipe(a, WORKED)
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
        self.assertEqual(H.up_recipe(a, WORKED)[1], {})
        self.assertEqual((a.variant, a.minutes, a.timezone), (None, None, None))
        self.assertEqual(H.up_recipe(ns(), None)[1], {})
        a = ns(variant="tz.Europe.Paris")
        self.assertNotIn("timezone", H.up_recipe(a, WORKED)[1])

    def test_a_stored_minutes_value_this_kit_refuses_is_not_replayed(self) -> None:
        a = ns()
        self.assertNotIn("minutes", H.up_recipe(a, dict(WORKED, minutes=99999))[1])
        self.assertIsNone(a.minutes)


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

    def test_a_scripts_up_never_replaces_the_persons_recipe(self) -> None:
        """SEC-2758 O4, through the launch request the core sends: a script's or an agent's up (a run-owner-only call, a
        delegated token's among them; the core marks it recipe_read_only) replays the person's recipe and leaves it as it
        was; the person's own up, which carries no mark, keeps saving"""
        from frostline_commands import lifecycle

        H.save_recipe(self.cfg, self.app, WORKED, now=100)
        self.addCleanup(setattr, H, "RECIPE_READ_ONLY", H.RECIPE_READ_ONLY)
        kept = []

        def finish(
            a: argparse.Namespace, host: object
        ) -> dict:  # what finish_launch does with the launch's options
            kept.append(
                H.launch_recipe_result(
                    self.cfg,
                    self.app,
                    dict(WORKED, minutes=5, timezone="Asia/Kathmandu"),
                    {},
                )
            )
            return {"ok": True}

        def launch(spec: dict) -> None:
            host = mock.MagicMock(Fail=fl.Fail, CORE_STEP=True, GATED=False, H=H)
            request = {
                "v": 1,
                "method": "boot.settle",
                "spec": {"spec": spec, "token": {}, "running": True},
            }
            with mock.patch.object(lifecycle, "up_step", side_effect=finish):
                lifecycle.serve(
                    argparse.Namespace(serves="up"),
                    host,
                    io.StringIO(json.dumps(request)),
                )

        launch({"words": ["--", "DJ"], "recipe_read_only": True})
        self.assertEqual(kept.pop(), {})
        self.assertEqual(
            H.launch_settings(self.app, self.cfg)["recipe"], dict(WORKED, at=100)
        )
        H.RECIPE_READ_ONLY = False  # each step is its own process: the person's next up starts without the mark
        launch({"words": ["--", "DJ"]})
        self.assertEqual(
            H.launch_settings(self.app, self.cfg)["recipe"]["timezone"],
            "Asia/Kathmandu",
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


class Diagnostics(unittest.TestCase):
    """A diagnostic token is the launch's own, never the recipe's: an old record that kept one heals (12-07, commitprobe)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = argparse.Namespace(state=Path(self.tmp.name))
        (H.apps_dir(self.cfg) / "DJ.app").mkdir(parents=True)
        self.app = H.apps_dir(self.cfg) / "DJ.app"

    def stored(self) -> dict:
        return (SSF.STORE.apps["DJ"]["launch"] or {}).get("recipe") or {}

    def up(self, **kw: object) -> argparse.Namespace:
        """one `up DJ`: replay the stored recipe, then keep what this launch used"""
        a = ns(**kw)
        given, replayed = H.up_recipe(
            a, H.launch_settings(self.app, self.cfg).get("recipe")
        )
        H.launch_recipe_result(self.cfg, self.app, given, replayed)
        return a

    def test_a_launch_with_a_probe_keeps_only_its_settings(self) -> None:
        self.up(variant="lean+frameprobe+uisdark", minutes=60)
        self.assertEqual(self.stored()["variant"], "lean+uisdark")
        self.assertEqual(self.up().variant, "lean+uisdark")
        SSF.put_app("DJ", launch={})
        self.up(variant="frameprobe+pbrec", minutes=60)
        self.assertNotIn("variant", self.stored())
        self.assertIsNone(self.up().variant)

    def test_an_old_record_is_read_without_its_probe_and_written_back_without_it(
        self,
    ) -> None:
        SSF.put_app(
            "DJ",
            launch={"recipe": {"variant": "lean+frameprobe", "minutes": 60, "at": 1}},
        )
        self.assertEqual(
            H.launch_settings(self.app, self.cfg)["recipe"],
            {"variant": "lean", "minutes": 60, "at": 1},
        )
        self.assertEqual(self.up().variant, "lean")
        self.assertEqual(self.stored(), {"variant": "lean", "minutes": 60, "at": 1})
        SSF.put_app(
            "DJ",
            launch={"metro_url": "x", "recipe": {"variant": "frameprobe", "at": 1}},
        )
        self.assertIsNone(self.up().variant)
        self.assertEqual(SSF.STORE.apps["DJ"]["launch"], {"metro_url": "x"})

    def test_an_explicit_probe_still_runs_for_that_launch(self) -> None:
        SSF.put_app("DJ", launch={"recipe": {"variant": "lean", "at": 1}})
        self.assertEqual(self.up(variant="lean+frameprobe").variant, "lean+frameprobe")
        self.assertEqual(self.stored()["variant"], "lean")

    def test_park_off_runs_beside_the_recipe_and_is_never_kept(self) -> None:
        SSF.put_app("DJ", launch={"recipe": {"variant": "lean+device", "at": 1}})
        self.assertEqual(self.up(variant="nopark").variant, "lean+device+nopark")
        self.assertEqual(self.stored()["variant"], "lean+device")
        self.assertEqual(self.up().variant, "lean+device")
        self.assertEqual(self.up(variant="lean+nopark").variant, "lean+nopark")
        self.assertEqual(self.stored()["variant"], "lean")
        SSF.put_app("DJ", launch={})
        self.assertEqual(self.up(variant="nopark").variant, "nopark")
        self.assertNotIn("variant", self.stored())

    def test_a_launch_that_asks_only_for_diagnostics_keeps_the_stored_variant(
        self,
    ) -> None:
        SSF.put_app(
            "DJ", launch={"recipe": {"variant": "lean", "minutes": 60, "at": 1}}
        )
        self.up(variant="frameprobe+logs.lsd", minutes=30)
        self.assertEqual(self.stored()["variant"], "lean")
        self.assertEqual(self.stored()["minutes"], 30)
        self.up(variant="lean+debuglogs.tccd+pacediag")
        self.assertEqual(self.stored()["variant"], "lean")
        self.up(variant="core-d56+lean")
        self.assertEqual(self.stored()["variant"], "lean")

    def test_an_old_record_with_a_retired_token_is_cleaned_not_refused(self) -> None:
        """#2352 took 44 tokens out of the runner (diagnostics, settings and service switches), which refuses them now. A
        recipe stored before that (lab 10's kept commitprobe, a lab's noviewsvc) is read and replayed without them, so the
        next `up` never sends the runner a token it refuses."""
        accepted = runner_tokens("ACCEPTED_TOKENS") | runner_tokens("SERVICE_TOKENS")
        removed = next(
            ast.literal_eval(n.value)
            for n in ast.parse(
                (
                    HERE.parent / "runner/tests/test_removed_variant_tokens.py"
                ).read_text()
            ).body
            if isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", "") == "REMOVED"
        )
        self.assertEqual(H.RETIRED_TOKENS, set(removed))
        for token in sorted(H.RETIRED_TOKENS) + [
            "scr62"
        ]:  # and the retired scr<NN> form
            with self.subTest(token=token):
                self.assertNotIn(token, accepted)
                SSF.put_app(
                    "DJ",
                    launch={
                        "recipe": {
                            "variant": f"lean+{token}+uisdark",
                            "minutes": 60,
                            "at": 1,
                        }
                    },
                )
                self.assertEqual(
                    H.launch_settings(self.app, self.cfg)["recipe"],
                    {"variant": "lean+uisdark", "minutes": 60, "at": 1},
                )
                replayed = self.up().variant
                self.assertEqual(replayed, "lean+uisdark")
                self.assertLessEqual(set(replayed.split("+")) - {"uisdark"}, accepted)
                self.assertEqual(
                    self.stored(), {"variant": "lean+uisdark", "minutes": 60, "at": 1}
                )
                SSF.put_app(
                    "DJ",
                    launch={"metro_url": "x", "recipe": {"variant": token, "at": 1}},
                )
                self.assertIsNone(self.up().variant)
                self.assertEqual(SSF.STORE.apps["DJ"]["launch"], {"metro_url": "x"})

    def test_every_runner_token_is_a_diagnostic_or_a_setting_and_go_agrees(
        self,
    ) -> None:
        """A new runner token fails here until it is classified: a setting a recipe may replay, or a diagnostic it never keeps."""
        launch = (HERE.parent / "runner/launch.py").read_text()
        accepted = runner_tokens("ACCEPTED_TOKENS")
        self.assertLessEqual(H.DIAGNOSTIC_TOKENS, accepted)
        self.assertFalse(
            H.RETIRED_TOKENS & (accepted | runner_tokens("SERVICE_TOKENS")),
            "a retired token is back in the runner: classify it again",
        )
        self.assertFalse(H.RETIRED_TOKENS & H.DIAGNOSTIC_TOKENS)
        services = runner_tokens("SERVICE_TOKENS")
        self.assertEqual(
            services,
            SERVICE_SETTINGS,
            "classify the new service token (a removed one joins H.RETIRED_TOKENS)",
        )
        self.assertEqual(
            accepted - H.DIAGNOSTIC_TOKENS,
            RECIPE_SETTINGS,
            "classify the new token in one of the two sets (a removed one joins H.RETIRED_TOKENS)",
        )
        prefixes = set(re.findall(r"startswith\('([a-z]+\.)'\)", launch))
        self.assertEqual(prefixes - set(H.DIAGNOSTIC_PREFIXES), SETTING_PREFIXES)
        go = (HERE.parent.parent / "go/domain/lifecycle/recipe.go").read_text()
        for name, want in (
            ("DiagnosticWords", H.DIAGNOSTIC_TOKENS),
            ("DiagnosticPrefixes", set(H.DIAGNOSTIC_PREFIXES)),
            ("RetiredWords", H.RETIRED_TOKENS),
        ):
            words = re.search(name + r" += \[\]string\{([^}]*)\}", go)
            assert words, name
            self.assertEqual(
                set(re.findall(r'"([a-z0-9.-]+)"', words.group(1))), want, name
            )
        pattern = re.search(r"RetiredPattern += regexp\.MustCompile\(`([^`]*)`\)", go)
        assert pattern, "RetiredPattern"
        self.assertEqual(pattern.group(1), "^" + H.RETIRED_PATTERN.pattern + "$")


# Runner tokens a recipe keeps: real settings and feature switches (reviewed 12-07, #2265). Not diagnostics.
RECIPE_SETTINGS = frozenset(
    """alertallow appgroup assistant axlazy axrt demand device dhcache dszc extkit framestep guestroot hostedtree indiummetal
    keepserver ksm lean location lsd noappgroup noaxlazy noaxserver nodevice nodhcache nodyldcache noframestep
    nohostedtree noindiummetal nokbhost noksm nol3v25 nol3v27 nolc noliveact nonetstate nopace noprewarmui nopwkbd
    nopwloc nopwnet norbstub norelaunch nortbase nosecd noshadercache nosysd notccd notccprompt notestmanagerd
    notestparity notifyd nouisysd nowebgl nowebkit pace120 pace30 pace60 pasted pwkbd pwloc pwpicker pwsharingd rtbase
    sbdemo sdfmemo sharesheet sharingd speechxpc standby swkbd swpool tccdjob testparity timescalelive viewsvc webgl
    webkit""".split()
)
# launch.py SERVICE_TOKENS: hosted service on/off choices, all settings (reviewed 12-07, #2265)
SERVICE_SETTINGS = frozenset(
    """services noservices noautoservices nolsd nopaste noshare nokbd""".split()
)
SETTING_PREFIXES = {
    "arg.",
    "devicetype.",
    "lang.",
    "locale.",
    "location.",
    "posture.",
    "sbtime.",
    "screenscale.",
    "timescale.",
    "tz.",
}


class Surface(unittest.TestCase):
    def test_switch_is_in_parser_and_scoped_verb_manifest(self) -> None:
        self.assertTrue(fl.parser().parse_args(["up", "DJ", "--no-recipe"]).no_recipe)
        self.assertIn('"--no-recipe": "F"', (HERE / "verbs.json").read_text())
