"""What a phone has for an app that asks (run.py, launch.py): the bundles iOS's own code opens at a Mac's /System/Library, and a list
of voices that every start fills again. Host-only; run.py and launch.py from source. The same things on a phone: runtime/phone-has."""

import ast
import importlib.util
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_phone_has", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

launch_spec = importlib.util.spec_from_file_location(
    "launch_phone_has", ROOT / "canon/stack/runner/launch.py"
)
assert launch_spec is not None and launch_spec.loader is not None
launch: Any = importlib.util.module_from_spec(launch_spec)
launch_spec.loader.exec_module(launch)

GLYPHS = "CoreServices/CoreGlyphs.bundle"
VOICES = "PrivateFrameworks/TextToSpeechMauiSupport.framework"
SPEECH = "Library/Preferences/com.apple.SpeakSelection.plist"


class MacSideBundles(unittest.TestCase):
    """/System/Library/<name> in the prefix leads to the runtime's own copy, by the host's path"""

    def setUp(self) -> None:
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.top = Path(held.name).resolve()
        self.prefix = self.top / "p"
        self.library = self.prefix / "runtime-resources/System/Library"
        (self.library / VOICES).mkdir(parents=True)

    def test_a_folder_of_the_view_is_linked(self) -> None:
        self.assertEqual(
            runner.link_mac_side_bundles(self.prefix, (VOICES,)), [VOICES]
        )
        self.assertEqual(
            os.readlink(self.prefix / "System/Library" / VOICES),
            f"/Volumes/SystemRoot{self.library / VOICES}",
        )

    def test_a_folder_the_view_itself_links_to_the_host_is_linked(self) -> None:
        layer = self.top / "layer/CoreGlyphs.bundle"
        layer.mkdir(parents=True)
        (self.library / "CoreServices").mkdir()
        (self.library / GLYPHS).symlink_to(f"/Volumes/SystemRoot{layer}")
        self.assertEqual(
            runner.link_mac_side_bundles(self.prefix, (GLYPHS,)), [GLYPHS]
        )

    def test_a_runtime_without_it_gets_no_link(self) -> None:
        self.assertEqual(runner.link_mac_side_bundles(self.prefix, (GLYPHS,)), [])
        self.assertFalse(os.path.lexists(self.prefix / "System/Library" / GLYPHS))

    def test_a_name_already_there_stays(self) -> None:
        mine = self.prefix / "System/Library" / VOICES
        mine.mkdir(parents=True)
        self.assertEqual(runner.link_mac_side_bundles(self.prefix, (VOICES,)), [])
        self.assertFalse(mine.is_symlink())

    def test_the_list_has_the_button_and_the_voices(self) -> None:
        self.assertIn(GLYPHS, runner.MAC_SIDE_BUNDLES)
        self.assertIn(VOICES, runner.MAC_SIDE_BUNDLES)


class MapPictures(unittest.TestCase):
    """MapKit's service draws only with Metal and with a GPU family: launch.py, run.py and spawn_env.h must mean the same job"""

    def test_one_name_in_three_files(self) -> None:
        service = "com.apple.MapKit.SnapshotService"
        tag = runner.framework_service_tag(service)
        self.assertEqual(tag, "com_apple_mapkit_snapshotservice")
        self.assertEqual(launch.METAL_DAEMONS[service], tag)
        env = (ROOT / "runtime/arm-display/spawn_env.h").read_text()
        self.assertIn(f'strcmp(tag, "{tag}")', env)

    def test_it_is_asked_for_with_the_jobs_that_draw(self) -> None:
        source = (ROOT / "canon/stack/runner/launch.py").read_text()
        self.assertIn(
            "drawing = jobs + (['com.apple.MapKit.SnapshotService'] if snapshots else [])",
            source,
        )
        self.assertIn("daemon_metal_jobs(drawing, recipe, tokens)", source)

    def test_a_plain_program_name_stays(self) -> None:
        self.assertEqual(
            runner.framework_service_tag("SecureControlService"), "SecureControlService"
        )


class VoicesAtEveryStart(unittest.TestCase):
    """axassetsd's word that its loaders ran in this boot does not reach the next start of the phone"""

    def setUp(self) -> None:
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.top = Path(held.name).resolve()
        self.prefix = self.top / "p"
        self.home = self.prefix / "Users/runner"
        (self.home / "Library/Preferences").mkdir(parents=True)

    def test_the_word_goes_and_the_choices_stay(self) -> None:
        (self.home / SPEECH).write_bytes(
            plistlib.dumps({"PreferencesLastLoadedOn": {"OnDisk": 1.5}, "Rate": 0.4})
        )
        self.assertTrue(runner.forget_voice_load(self.prefix, self.home))
        self.assertEqual(
            plistlib.loads((self.home / SPEECH).read_bytes()), {"Rate": 0.4}
        )
        self.assertFalse(runner.forget_voice_load(self.prefix, self.home))

    def test_no_file_or_a_broken_one_is_no_failure(self) -> None:
        self.assertFalse(runner.forget_voice_load(self.prefix, self.home))
        for broken in (b"not a plist", plistlib.dumps(["a", "list"])):
            (self.home / SPEECH).write_bytes(broken)
            self.assertFalse(runner.forget_voice_load(self.prefix, self.home))
            self.assertEqual((self.home / SPEECH).read_bytes(), broken)

    def test_a_restored_home_has_forgotten_it(self) -> None:
        store = self.top / "store"
        saved = store / "home" / SPEECH
        saved.parent.mkdir(parents=True)
        saved.write_bytes(
            plistlib.dumps({"PreferencesLastLoadedOn": {"OnDisk": 1.5}, "Rate": 0.4})
        )
        out = runner.app_data_restore(self.home, store, set(), self.prefix)
        self.assertEqual(out["restore"], "restored", out)
        self.assertEqual(
            plistlib.loads((self.home / SPEECH).read_bytes()), {"Rate": 0.4}
        )

    def test_a_relaunch_forgets_it_whatever_it_did_with_the_home(self) -> None:
        """every relaunch, after the home was cleared or set back or kept, and before the app's next start"""
        steps = next(
            [ast.unparse(line) for line in body]
            for node in ast.walk(ast.parse((ROOT / "runtime/app-runner/run.py").read_text()))
            for body in (getattr(node, "body", []), getattr(node, "orelse", []))
            if isinstance(body, list)
            and any(
                ast.unparse(line) == "generation += 1"
                for line in body
                if isinstance(line, ast.AugAssign)
            )
        )
        word = steps.index("forget_voice_load(groot, users)")
        cleared = next(i for i, s in enumerate(steps) if s.startswith("if cleared:"))
        self.assertLess(cleared, word)
        self.assertLess(word, steps.index("generation += 1"))


if __name__ == "__main__":
    unittest.main()
