"""`_cache-kick --build` is the job `wait --for cache-ready` starts when it finds no cache, no build and no failed one
(ports.JobCacheBuild): the shared-cache build of the runtime's own Settings. aws-graviton3 (.39, first hour on a fresh box): right
after an install whose first launch did not run, the wait answered no-build until the next `up`.

Run: cd canon/stack/tools/tests && python3 -m unittest test_cache_kick_build"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

SETTINGS = Path("/rt/RuntimeRoot/Applications/Preferences.app")


class CacheKickBuild(unittest.TestCase):
    def kick(
        self, *words: str, settings: Path | None = SETTINGS
    ) -> tuple[dict, list[str]]:
        built: list[str] = []
        with (
            mock.patch.object(F, "_runtime_settings_app", return_value=settings),
            mock.patch.object(
                F,
                "_cache_kick_app",
                side_effect=lambda app: built.append(app) or {"ok": True},
            ),
        ):
            return F.cmd_cache_kick(
                F.parser().parse_args(["_cache-kick", *words])
            ), built

    def test_build_starts_the_runtimes_own_settings(self) -> None:
        out, built = self.kick("--build")
        self.assertEqual((out, built), ({"ok": True}, [str(SETTINGS)]))

    def test_build_without_a_derived_runtime_says_what_to_run(self) -> None:
        out, built = self.kick("--build", settings=None)
        self.assertEqual(built, [])
        self.assertFalse(out["ok"])
        self.assertIn("frostline setup", out["message"])

    def test_an_app_is_still_its_own(self) -> None:
        self.assertEqual(self.kick("--app", "/x/Demo.app")[1], ["/x/Demo.app"])

    def test_one_mode_at_a_time(self) -> None:
        for words in (
            (),
            ("--build", "--retention"),
            ("--build", "--app", "/x/Demo.app"),
        ):
            with self.subTest(words=words), self.assertRaises(F.Fail):
                self.kick(*words)


if __name__ == "__main__":
    unittest.main()
