"""An app that crashes at launch over the state it kept starts without it the next time (kept_scene.h)"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HOST = ROOT / "runtime/arm-frontboard-provider/host_scene.m"
KEPT = ROOT / "runtime/arm-display/kept_scene.h"
MAIN = """
#include "kept_scene.h"
int main(int c, char **v) { return forgetKeptScene(c > 1 ? v[1] : NULL, c > 2 ? v[2] : NULL); }
"""


class KeptScene(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = HOST.read_text()
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.program = Path(cls.folder.name) / "forget"
        source = cls.program.with_suffix(".c")
        source.write_text(MAIN)
        subprocess.run(
            ["cc", "-D_GNU_SOURCE", "-Wall", "-Werror", "-I", KEPT.parent, "-o", cls.program, source],
            check=True,
        )

    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.state = self.home / "Library/Saved Application State"

    def forget(self, *args: str) -> int:
        return subprocess.run([self.program, *args]).returncode

    def keep(self, bundle: str) -> list[Path]:
        base = self.state / (bundle + ".savedState")
        files = [
            base / "KnownSceneSessions/data.data",
            base / "org.ios-linux-lab.host.scene/data.data",
        ]
        for f in files:
            f.parent.mkdir(parents=True)
            f.write_bytes(b"kept")
        return files

    def test_only_the_scene_of_this_app_goes(self) -> None:
        kept = self.keep("dev.example.app")
        others = self.keep("dev.example.app.other")
        own = kept[0].parents[1] / "the-apps-own/data.data"
        own.parent.mkdir()
        own.write_bytes(b"kept")
        self.assertEqual(self.forget(str(self.home), "dev.example.app"), 0)
        self.assertEqual([f.exists() for f in kept], [False, False])
        self.assertTrue(all(f.exists() for f in [own, *others]))

    def test_nothing_kept_is_no_error(self) -> None:
        self.assertEqual(self.forget(str(self.home), "dev.example.app"), 0)
        base = self.state / "dev.example.app.savedState"
        base.mkdir(parents=True)
        (base / "KnownSceneSessions").write_bytes(b"a file")
        self.assertEqual(self.forget(str(self.home), "dev.example.app"), 0)

    def test_a_name_that_is_no_folder_of_an_app_is_refused(self) -> None:
        outside = self.home / "x.savedState/KnownSceneSessions/data.data"
        outside.parent.mkdir(parents=True)
        outside.write_bytes(b"kept")
        self.state.mkdir(parents=True)
        for name in ("../../x", "..", ".", "", "/x"):
            self.assertNotEqual(self.forget(str(self.home), name), 0, name)
        self.assertNotEqual(self.forget("home", "dev.example.app"), 0)
        self.assertNotEqual(self.forget(str(self.home)), 0)
        self.assertTrue(outside.exists())

    def test_it_is_asked_when_a_scene_goes_before_its_app_was_active(self) -> None:
        close = self.text[self.text.rindex("- (void)invalidate {") :]
        asked = close.index("if (_createSent && _launchDeactivation && !_launchTold)")
        self.assertLess(asked, close.index("forgetKeptScene("))
        self.assertEqual(self.text.count("forgetKeptScene("), 1)

    def test_a_link_in_the_place_of_the_scenes_folder_is_not_followed(self) -> None:
        _, scene = self.keep("dev.example.app")
        outside = self.home / "outside"
        scene.parent.rename(outside)
        scene.parent.symlink_to(outside)
        self.forget(str(self.home), "dev.example.app")
        self.assertTrue((outside / "data.data").exists())

    def test_a_start_that_gets_nothing_back_is_asked_for_before_it(self) -> None:
        """The runner leaves the word in frames/; the listener takes it away, once, and forgets the scene before the app has its start
        context. The context itself still names the scene: without the name UIKit also strikes the new scene off its list, and the
        start after this one finds nothing."""
        run = (ROOT / "runtime/app-runner/run.py").read_text()
        alone = run[run.index("def app_only_start(") : run.index("def app_only_poll(")]
        word = "guest_write(guest_root(prefix), fr / SCENE_FORGET"
        self.assertLess(alone.index(word), alone.index("relaunch_kill_app("))
        again = run[run.index("guest_write(groot, frames_dir / name, data)") :]
        self.assertLess(
            again.index("guest_write(groot, frames_dir / SCENE_FORGET"),
            again.index("generation += 1"),
        )
        name = re.findall(r"^SCENE_FORGET = '([a-z-]+)'", run, re.M)
        self.assertEqual(len(name), 1)
        listener = (ROOT / "runtime/arm-uis-initialization/listener.m").read_text()
        taken = listener.index(f'!unlink("/frames/{name[0]}")')
        asked = listener.index("forgetKeptScene(", taken)
        self.assertLess(
            asked,
            listener.index("[target configureAcceptedConnection:connection error:&error]", taken),
        )
        context = (ROOT / "runtime/arm-uis-initialization/initialization.m").read_text()
        self.assertNotIn("persistedSceneIdentifiers:[NSSet set]", context)
        self.assertNotIn("setPersistedSceneIdentifiers", context)


if __name__ == "__main__":
    unittest.main()
