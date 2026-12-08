"""Under hidepid=invisible a step's own processes are hidden from it when they are not dumpable (every core step and
supervisor is not): /proc/PID does not exist for them. Two same-account checks read /proc and so were always false: a
running shared-cache build was never recognized (the build answered busy), and a launch that was still booting never
kept the background build paused. Both now go by pidfd and recorded values only."""

from __future__ import annotations

import inspect
import os
import time
import unittest
from pathlib import PosixPath
from typing import Any
from unittest import mock

import frostline_sessions as SS  # noqa: E402
from test_wait import F


class HiddenPath(PosixPath):
    """/proc shows none of this account's processes (as hidepid does for a non-dumpable one)"""

    def exists(self, *, follow_symlinks: bool = True) -> bool:
        return not str(self).startswith("/proc/") and super().exists(
            follow_symlinks=follow_symlinks
        )


def own_ino() -> int:
    ino = SS.pidfs_inode(os.getpid())
    assert ino is not None
    return ino


class CacheBuild(unittest.TestCase):
    def session(self, **kw: object) -> dict[str, Any]:
        return dict(
            {
                "id": "bgcache-20261207T110000",
                "state": "ready",
                "app": {"source": "/a/X.app"},
                "variant": "",
                "supervisor_pid": os.getpid(),
                "supervisor_ino": own_ino(),
                "supervisor_cli": "/kit/frostline.py",
            },
            **kw,
        )

    def same(self, session: dict[str, Any], cli: str) -> str | None:
        with mock.patch.object(F, "Path", HiddenPath):
            return F._same_cache_build(session, cli, "/a/X.app", "")

    def test_a_running_build_is_known_by_the_cli_its_supervisor_recorded(
        self,
    ) -> None:
        kit = "/kit/frostline.py"
        self.assertEqual(self.same(self.session(), kit), "bgcache-20261207T110000")
        self.assertIsNone(self.same(self.session(), "/other-kit/frostline.py"))
        self.assertIsNone(self.same(self.session(supervisor_cli=None), kit))
        self.assertIsNone(self.same(self.session(supervisor_ino=1), kit))

    def test_the_supervisor_records_its_cli(self) -> None:
        self.assertIn(
            "supervisor_cli=str(Path(CLI_FILE).resolve())",
            inspect.getsource(F.cmd_supervise),
        )


class BootingLaunch(unittest.TestCase):
    def thawed(self, rec: dict[str, Any]) -> bool:
        thaw = mock.Mock()
        with (
            mock.patch.object(F, "Path", HiddenPath),
            mock.patch.multiple(
                F,
                _bg_frozen_rec=mock.Mock(return_value=rec),
                _bg_generating=mock.Mock(return_value=True),
                _bg_hold_end=mock.Mock(return_value=time.time() + 100),
                _bg_fg_live=mock.Mock(return_value=False),
                _bg_thaw=thaw,
            ),
        ):
            F._bg_release_if_due()
        return thaw.called

    def test_a_launch_still_booting_keeps_the_build_paused(self) -> None:
        rec = {
            "launching": True,
            "t": time.time(),
            "pid": os.getpid(),
            "ino": own_ino(),
        }
        self.assertFalse(self.thawed(rec))
        self.assertTrue(
            self.thawed(dict(rec, ino=own_ino() + 1))
        )  # another process now has the pid
        self.assertTrue(
            self.thawed(dict(rec, ino=None))
        )  # a record from before the inode
        self.assertTrue(self.thawed(dict(rec, t=time.time() - 200)))  # 180 s at most

    def test_the_freeze_records_the_launchers_inode(self) -> None:
        written: list[dict[str, Any]] = []
        with (
            mock.patch.multiple(
                F,
                INSTALLED=True,
                _bg_unit=mock.Mock(return_value="b.service"),
                _bg_frozen_rec=mock.Mock(
                    return_value={"unit": "b.service", "since": 1.0}
                ),
                _bg_frozen_write=written.append,
            ),
            mock.patch.dict(os.environ, {"FROSTLINE_BG_FREEZE": "on"}),
        ):
            self.assertEqual(F._bg_freeze(), "b.service")
        self.assertEqual(
            (written[0]["pid"], written[0]["ino"]), (os.getpid(), own_ino())
        )


if __name__ == "__main__":
    unittest.main()
