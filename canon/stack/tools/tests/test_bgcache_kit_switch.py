"""The background cache record is keyed to the running kit, and kit-folder switches wait for the background build.

soak2 on lab 6: a restore renamed the kits folder under a build that had just started; its failed record then showed as
`launching uncached (... No module named 'trust_roots')` on every `up` of the next kit.
"""

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_cache_failure import F as CORE

TOOLS = Path(__file__).resolve().parents[1]
INSTALL = (TOOLS.parent / "kit" / "install.sh").read_text()
UPDATE = (TOOLS / "frostline_update.py").read_text()
# the private tree's lab helper (its own tests are canon/valtools/common/tests/test_with_bgcache_idle.py)
HELPER = TOOLS.parents[1] / "valtools" / "common" / "with_bgcache_idle.sh"

OTHER_KIT = "/opt/frostline-kits/canon-4.37.19-e7bea0641995"
FAILED = {
    "state": "failed",
    "exit_status": 1,
    "why": "setup",
    "app": "/runtime/Preferences.app",
    "result": {
        "up_ok": False,
        "message": "run.sh exited before first UI: ModuleNotFoundError: No module named 'trust_roots'",
    },
}


class RecordIsKeyedToTheKit(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        patches = mock.patch.multiple(
            CORE,
            R=root,
            AGENT_ROOT=root,
            BG_RECORD=root / "bgcache.json",
            BG_WANT=root / "bgcache.want",
            BG_STARTING=root / "bgcache.starting",
            BG_HOLDER=root / "bgcache.holder",
            BG_LOCK=root / "bgcache.lock",
            INSTALLED=True,
            DEVICE=None,
            read_session=lambda: None,
            stored_sessions=lambda *_: {},
        )
        patches.start()
        self.addCleanup(patches.stop)

    def warn(self) -> str | None:
        with mock.patch.object(CORE, "_cache_tools_problem", return_value=None):
            return CORE._cache_launch_warning("")

    def test_another_kits_failed_record_is_not_replayed_as_this_kits_warning(
        self,
    ) -> None:
        CORE._bg_write(dict(FAILED, kit=OTHER_KIT))
        with mock.patch.object(CORE, "_admitted_shared_cache", return_value=None):
            warning = self.warn()
        self.assertIsNotNone(warning)
        self.assertNotIn("trust_roots", warning or "")
        self.assertIn("no completed shared-cache build", warning or "")
        with mock.patch.object(CORE, "_admitted_shared_cache", return_value="a" * 64):
            self.assertIsNone(
                self.warn()
            )  # this kit's cache is admitted: no warning at all

    def test_this_kits_failed_record_is_still_replayed(self) -> None:
        CORE._bg_write(dict(FAILED, kit=str(CORE.CFG.home)))
        with mock.patch.object(CORE, "_admitted_shared_cache", return_value=None):
            self.assertIn("trust_roots", self.warn() or "")
        CORE._bg_write(
            dict(FAILED)
        )  # a record without a kit (very old) counts as current
        with mock.patch.object(CORE, "_admitted_shared_cache", return_value=None):
            self.assertIn("trust_roots", self.warn() or "")

    def test_status_shows_another_kits_job_as_stale_not_as_a_failure(self) -> None:
        CORE._bg_write(dict(FAILED, kit=OTHER_KIT))
        with (
            mock.patch.object(CORE, "_admitted_shared_cache", return_value=None),
            mock.patch.object(CORE, "_cache_tools_problem", return_value=None),
        ):
            state = CORE._shared_cache_state()
        self.assertNotEqual(state.get("background"), "failed")
        self.assertIsNone(state.get("reason"))
        self.assertEqual(
            state["background_other_kit"],
            {"kit": "canon-4.37.19-e7bea0641995", "state": "failed"},
        )
        self.assertTrue(state["uncached"])

    def test_kit_identity_is_the_folder_name_wherever_the_kits_folder_is(self) -> None:
        name = Path(os.path.realpath(str(CORE.CFG.home))).name
        self.assertTrue(CORE._bg_record_is_current({"kit": f"/somewhere/else/{name}"}))
        self.assertFalse(
            CORE._bg_record_is_current({"kit": f"/somewhere/else/{name}-other"})
        )


class SwitchesWaitForTheBuild(unittest.TestCase):
    def test_the_installer_stops_the_background_job_before_it_moves_any_kit(
        self,
    ) -> None:
        stop = INSTALL.index('doit "Reconcile the background shared-cache job"')
        for step in (
            'doit "Old kit to $KITS/$OLD_ID"',
            'doit "Active kit: $PREFIX -> $KITS/$KIT_ID"',
        ):
            self.assertLess(stop, INSTALL.index(step), step)

    def test_nothing_else_in_the_tree_renames_a_kits_folder(self) -> None:
        # A script that does must go through with_bgcache_idle.sh; this lists the ones that exist.
        hits = []
        for root in (TOOLS.parents[1] / "valtools", TOOLS.parents[1] / "ci", TOOLS):
            for path in root.rglob("*"):
                if (
                    path.suffix not in (".sh", ".py")
                    or "tests" in path.parts
                    or path == HELPER
                ):
                    continue
                text = path.read_text(errors="replace")
                if re.search(
                    r"\bmv\b[^\n]*frostline-kits|os\.rename\([^\n]*kits|shutil\.move\([^\n]*kits",
                    text,
                ):
                    hits.append(str(path.relative_to(TOOLS.parents[1])))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
