"""Every launch setting of `up` is the caller's word, else the app's recipe, else the default. On main after #1799 the Go
grammar's own defaults (`--minutes 23`, `--variant ""`) reached the runtime as the caller's, and no plain `up` replayed.

The cases are go/service/verbs/lifecycle/testdata/up_launch_settings.json: the Go test beside it takes each command line to the
words the runtime gets; here the same words go through the runtime's parser, the recipe, the defaults and the variant tokens.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_launch_settings"""

import argparse
import contextlib
import io
import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from frostline_commands import lifecycle, up_effects  # noqa: E402

SSF.install()
CASES = TOOLS.parents[1] / "go/service/verbs/lifecycle/testdata/up_launch_settings.json"


class LaunchSettings(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = SimpleNamespace(**vars(F.CFG))
        self.cfg.state = Path(tmp.name)
        self.app = F.H.apps_dir(self.cfg) / "Demo.app"
        self.app.mkdir(parents=True)
        (self.app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "example.demo"})
        )
        for patch in (
            mock.patch.object(F, "CFG", self.cfg),
            mock.patch.object(F, "GATED", False),
            mock.patch.object(F, "DEVICE", None),
            mock.patch.object(F, "IN_RUN", True),
            mock.patch.object(F, "host_timezone", return_value=None),
            mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_PROFILE": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def launch(
        self, words: list[str], recipe: dict[str, object] | None
    ) -> dict[str, object]:
        """the settings the runtime launches `up` with when it is handed these words and the app keeps this recipe"""
        stored = None if recipe is None else {"recipe": dict(recipe, at=1, _owner=None)}
        SSF.put_app("Demo", launch=stored)
        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        step = argparse.Namespace(argv=json.dumps(words), app_path=None)
        ua = lifecycle._launch_args(host, "up", step)
        intent = up_effects.configure_launch(ua, host)
        assert isinstance(intent, up_effects.LaunchIntent), intent
        assert intent.recipe_app, "an added app's launch reads its recipe"
        time_scale = up_effects.staged_variant(ua, host, [])
        F.H.launch_recipe_result(
            self.cfg, intent.recipe_app, intent.given, intent.replayed
        )
        kept = F.H.launch_settings(self.app, self.cfg).get("recipe")
        return {
            "minutes": ua.minutes,
            "variant": ua.variant,
            "time_scale": time_scale,
            "timezone": ua.timezone,
            "kept": kept and {k: v for k, v in kept.items() if k != "at"},
        }

    def test_caller_beats_recipe_beats_default(self) -> None:
        cases = json.loads(CASES.read_text())
        named = {c["setting"] for c in cases}
        self.assertLessEqual(
            {"minutes", "profile", "scale", "device type", "variant", "appearance"},
            named,
        )
        for case in cases:
            with self.subTest(setting=case["setting"], level=case["level"]):
                got = self.launch(case["words"], case["recipe"])
                self.assertEqual(got, {k: case[k] for k in got})

    def test_a_launch_builds_the_grammar_of_its_own_verb_alone(self) -> None:
        """Every start reads its words here: the grammar of all the other verbs took a quarter of the step's time."""
        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        built: list[str | None] = []
        parser = F.parser

        def noted(*, command: str | None = None) -> argparse.ArgumentParser:
            built.append(command)
            return parser(command=command)

        with mock.patch.object(F, "parser", noted):
            for verb, words in (
                ("up", ["--minutes", "5", "--", "Demo"]),
                ("relaunch", []),
            ):
                step = argparse.Namespace(argv=json.dumps(words), app_path=None)
                lifecycle._launch_args(host, verb, step)
        self.assertEqual(built, ["up", "relaunch"])

    def test_refused_words_are_answered_from_the_whole_grammar(self) -> None:
        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        step = argparse.Namespace(argv=json.dumps(["--minutes", "x"]), app_path=None)
        said = io.StringIO()
        with contextlib.redirect_stdout(said), self.assertRaises(SystemExit):
            lifecycle._launch_args(host, "up", step)
        self.assertIn("usage: frostline up ", json.loads(said.getvalue())["usage"])

    def test_an_ipad_asks_the_build_that_starts_and_not_the_one_with_its_name(
        self,
    ) -> None:
        """A fork or a restart starts its device's own copy, while another app can have the name by now (every Flutter app is a Runner.app)."""
        copy = Path(self.cfg.state) / "copy"
        own = copy / "expanded" / self.app.name
        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        words = json.dumps(["--device-type", "ipad-a16"])

        def made_for(app: Path, *families: int) -> None:
            app.mkdir(parents=True, exist_ok=True)
            of = {"CFBundleIdentifier": app.parent.name, "UIDeviceFamily": [*families]}
            (app / "Info.plist").write_bytes(plistlib.dumps(of))

        def start() -> None:
            step = argparse.Namespace(argv=words, app_path=str(self.app))
            ua = lifecycle._launch_args(host, "up", step)
            self.assertIsInstance(
                up_effects.configure_launch(ua, host), up_effects.LaunchIntent
            )

        with mock.patch.object(F.H, "OWN_COPY", (str(copy), "0" * 64)):
            made_for(self.app, 1)
            start()  # the copy is gone: the launch says so where it takes it
            made_for(own, 1, 2)
            start()
            made_for(self.app, 1, 2)
            made_for(own, 1)
            with self.assertRaisesRegex(F.Fail, "is made for iPhone only"):
                start()

    def test_the_recipes_profile_beats_the_environments(self) -> None:
        with mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_PROFILE": "warm"}):
            got = self.launch(["--", "Demo"], {"variant": "lean"})
        self.assertEqual(got["variant"], "lean")

    def test_a_stored_runtime_token_is_never_replayed(self) -> None:
        # a recipe stored with runtime.<key> (by hand or before the Go refusal) launches the default runtime
        got = self.launch(
            ["--", "Demo"],
            {"minutes": 40, "variant": "lean+runtime.ios-99.0-99Z99-arm64"},
        )
        self.assertEqual(got["variant"], "lean")

    def test_no_launch_option_has_a_grammar_default(self) -> None:
        # a default in the grammar is a word the caller never said, on every route that parses a command line
        ua = F.parser().parse_args(["up", "Demo"])
        for dest, _ in up_effects.plan.UP_DEFAULTS:
            self.assertIsNone(getattr(ua, dest), dest)
        for dest, _ in F.H.OPTION_TOKENS:
            self.assertIn(getattr(ua, dest, None), (None, False), dest)


if __name__ == "__main__":
    unittest.main()
