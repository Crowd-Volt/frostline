"""`up --variant WORD` with a word that this kit's launcher does not take: refused at once, with the word, a near one and the whole
list. It used to start, fail after seconds in the launcher's own assert, and answer "the launcher said: AssertionError"."""

import argparse
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import session_store_fake as SSF
from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="unknown-variant-"))
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location(
    "fl_unknown_variant", TOOLS / "frostline_core.py"
)
assert spec and spec.loader
fl = importlib.util.module_from_spec(spec)
with mock.patch.object(sys, "argv", ["frostline"]):
    spec.loader.exec_module(fl)
SSF.install()  # the registry's records are the core's: a fake of its _session verb answers
from frostline_commands import lifecycle, up_effects  # noqa: E402

vars(fl)["CANON"] = (
    TOOLS.parent
)  # this tree's launcher, whatever home the other tests set
LAUNCH = fl._launch_module()
# one sample of each word that an option writes instead of the person
FORMS = (
    *(
        "uislight",
        "uisdark",
        "sb941",
        "sbtime.10.15",
        "arg.2d61",
        "arg.",
        "posture.open",
    ),
    *("set.reducemotion.on", "logs.lsd", "debuglogs.lsd", "location.37.3_-122.0"),
    *("timescale.2", "screenscale.2", "devicetype.iphone-17", "tz.Europe.Berlin"),
    *("lang.de", "lang.zh-Hant-TW", "locale.de_DE"),
    "runtime.ios-27.2-24B1234-arm64",
)


class Passed(Exception):
    """the start went on behind the check"""


class UnknownVariant(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = argparse.Namespace(state=Path(tmp.name))
        app = fl.H.apps_dir(self.cfg) / "My App.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "example.my"})
        )

    def up(self, **given: object) -> Any:  # noqa: ANN401 - the refusal's class is of a module loaded by path
        """how `up` ends when nothing behind the check may run"""
        words = dict(
            target="My App", app=None, variant=None, minutes=None, timezone=None
        )
        a = argparse.Namespace(**words | dict(no_recipe=False, timeout=None) | given)
        with (
            mock.patch.object(fl, "CFG", self.cfg),
            mock.patch.object(fl, "GATED", False),
            mock.patch.object(fl, "DEVICE", None),
            mock.patch.object(fl, "IN_RUN", True),
            mock.patch.object(up_effects.plan, "apply_defaults", side_effect=Passed),
            self.assertRaises((fl.Fail, Passed)) as ended,
        ):
            up_effects.configure_launch(a, fl.CommandHost(vars(fl)))
        return ended.exception

    def test_an_unknown_word_is_named_with_a_near_one_and_the_list(self) -> None:
        refused = self.up(variant="lean+nol3v52+lang.")
        self.assertIsInstance(refused, fl.Fail)
        self.assertEqual(refused.kind, "usage")
        self.assertEqual(
            refused.message,
            "this kit has no --variant word 'nol3v52', 'lang.' (did you mean nol3v27?)",
        )
        self.assertEqual(refused.extra["unknown"], ["nol3v52", "lang."])
        self.assertEqual(
            set(refused.extra["words"]), LAUNCH.ACCEPTED_TOKENS | LAUNCH.SERVICE_TOKENS
        )
        self.assertIn("indiummetal, ", refused.extra["why"])
        self.assertNotIn("next", refused.extra)  # nothing is saved: words alone
        self.assertIn("without --variant", refused.extra["hint"])

    def test_a_word_from_the_saved_settings_says_so(self) -> None:
        saved = {"recipe": {"variant": "lean+gonebynow", "at": 1, "_owner": None}}
        SSF.put_app("My App", launch=saved)
        self.addCleanup(SSF.put_app, "My App", launch={})
        refused = self.up()
        self.assertIn("'gonebynow'; it comes from the settings saved", refused.message)
        self.assertEqual(
            refused.extra["next"],
            "frostline --device d1 up 'My App' --no-recipe"
            if fl.DEVICE
            else "frostline up 'My App' --no-recipe",
        )
        self.assertIsInstance(self.up(no_recipe=True), Passed)

    def test_every_word_the_launcher_takes_goes_on(self) -> None:
        words = [*LAUNCH.ACCEPTED_TOKENS, *LAUNCH.SERVICE_TOKENS, *FORMS]
        with mock.patch.object(fl, "_launch_module", return_value=LAUNCH):
            for word in words:
                if word != "standby":  # refused before: `up --standby` sets it
                    with self.subTest(word):
                        self.assertIsInstance(self.up(variant=word), Passed)

    def test_a_test_run_is_refused_before_its_products_are_copied(self) -> None:
        a = argparse.Namespace(
            variant="nol3v52", xctestrun="/products/A.xctestrun", target_name=None
        )
        tools = mock.Mock(TestProductError=ValueError)
        with mock.patch.object(fl, "INSTALLED", False):
            with self.assertRaises(fl.Fail) as refused:
                lifecycle._cmd_test(fl.CommandHost(vars(fl)), a, None, tools, None)
        self.assertEqual(refused.exception.extra["unknown"], ["nol3v52"])
        self.assertNotIn("next", refused.exception.extra)  # it was no up
        tools.prepare.assert_not_called()

    def test_a_spare_phones_words_are_our_own(self) -> None:
        with mock.patch.object(fl, "variant_refused", side_effect=AssertionError):
            self.assertIsInstance(self.up(standby=True), Passed)

    def test_a_launcher_that_cannot_be_read_speaks_at_the_start(self) -> None:
        with mock.patch.object(fl, "_launch_module", side_effect=FileNotFoundError):
            self.assertIsInstance(self.up(variant="nol3v52"), Passed)

    def test_a_start_without_a_variant_does_not_load_the_launcher(self) -> None:
        with mock.patch.object(fl, "_launch_module", side_effect=AssertionError):
            self.assertIsInstance(self.up(), Passed)


if __name__ == "__main__":
    unittest.main()
