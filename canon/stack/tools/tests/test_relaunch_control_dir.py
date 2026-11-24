"""lab 3 v163: the CLI writes relaunch requests only into the run's host-owned control folder R/control/<run name>/, and
refuses a folder that is a link, not private, or missing."""

import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ctl-'))
import frostline_core as F  # noqa: E402

NAME = '20261120T150000Z-abcd'


class RelaunchControlDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.app_run = self.r / 'demoapp-launch/r' / NAME
        self.app_run.mkdir(parents=True)
        patch = mock.patch.object(F, 'R', self.r)
        patch.start()
        self.addCleanup(patch.stop)

    def test_write_goes_to_the_private_folder(self):
        (self.r / 'control' / NAME).mkdir(parents=True, mode=0o700)
        fd, ctl = F.control_dir(self.app_run)
        try:
            F.control_write(fd, 'frostline-relaunch-2.req', {'generation': 2})
        finally:
            os.close(fd)
        self.assertEqual(json.loads((ctl / 'frostline-relaunch-2.req').read_text()), {'generation': 2})
        self.assertEqual(list(self.app_run.iterdir()), [])
        self.assertEqual(sorted(p.name for p in ctl.iterdir()), ['frostline-relaunch-2.req'])

    def test_app_only_relaunch_accepts_registered_alias(self) -> None:
        info = plistlib.dumps({"CFBundleIdentifier": "example.app", "CFBundleExecutable": "Demo"})
        (self.r / "app-only.ready").write_text("{}")
        old = self.r / "expanded/Demo.app"
        new = self.r / "Registry.app"
        for folder in (old, new):
            folder.mkdir(parents=True)
            (folder / "Info.plist").write_bytes(info)
        session = {"app": {"dir": str(self.r), "app_name": old.name}}
        with mock.patch.object(F, "_device_host", return_value=True), mock.patch.object(
            F, "_resolve_caller_app", return_value=str(new)
        ), mock.patch.object(F, "entitlements_digest", return_value="same"):
            self.assertIsNone(F._app_only_refusal(session, SimpleNamespace(app="alias"), self.r))

    def test_relaunch_stages_a_registered_app_with_frozen_args(self) -> None:
        from frostline_commands.specs import RelaunchArgs

        app = self.r / "Demo.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "example.app"})
        )
        args = RelaunchArgs(app="registered-demo")
        slot = self.r / "slot"
        receipt = {"app_name": app.name}
        with (
            mock.patch.object(F.H, "app_install_lock") as lock,
            mock.patch.object(F, "_device_host", return_value=True),
            mock.patch.object(F, "_resolve_caller_app") as resolve,
            mock.patch.object(
                F, "_launch_module", side_effect=OSError("no launch receipt")
            ),
            mock.patch.object(
                F, "_stage_live", return_value=(slot, "digest", receipt, {})
            ) as stage,
        ):
            def find_app(_args: RelaunchArgs, _name: str) -> str:
                lock.return_value.__enter__.assert_called_once()
                lock.return_value.__exit__.assert_not_called()
                return str(app)

            resolve.side_effect = find_app
            result = F._relaunch_stage({}, args)
        lock.assert_called_once_with(F.CFG, shared=True)
        stage.assert_called_once_with(str(app))
        assert result is not None
        self.assertEqual(result["app"], str(slot / "expanded" / app.name))
        self.assertEqual(args.app, "registered-demo")

    def test_refusals(self):
        with self.assertRaises(F.Fail):   # missing (a runner from before this change)
            F.control_dir(self.app_run)
        (self.r / 'control').mkdir(mode=0o700)
        (self.r / 'control' / NAME).symlink_to(self.app_run)
        with self.assertRaises(F.Fail):   # a link into the device-writable run folder
            F.control_dir(self.app_run)
        (self.r / 'control' / NAME).unlink()
        (self.r / 'control' / NAME).mkdir(mode=0o755)
        os.chmod(self.r / 'control' / NAME, 0o755)
        with self.assertRaises(F.Fail):   # not private
            F.control_dir(self.app_run)
        with self.assertRaises(F.Fail):   # not a run name
            F.control_dir(self.r / 'demoapp-launch/r/../../control')

    def test_a_link_at_the_request_name_is_replaced_not_followed(self):
        ctl = self.r / 'control' / NAME
        ctl.mkdir(parents=True, mode=0o700)
        target = self.app_run / 'precious'
        target.write_text('keep')
        (ctl / '.frostline-relaunch-2.req.tmp').symlink_to(target)
        fd, _ = F.control_dir(self.app_run)
        try:
            F.control_write(fd, 'frostline-relaunch-2.req', {'generation': 2})
        finally:
            os.close(fd)
        self.assertEqual(target.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
