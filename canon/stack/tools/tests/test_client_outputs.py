"""stage_copy: an input the installed client copies as the caller for the service user (`device trust PATH`).
Run: python3 -m unittest canon/stack/tools/tests/test_client_outputs.py"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('frostline_client_t', HERE / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(FCL)

class ClientOutputs(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup))
        self.stages = self.t / 'stages'
        self.stages.mkdir(mode=0o711)
        self.p = [mock.patch.object(FCL, 'stage_root', lambda: self.stages)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_an_admin_on_a_box_without_the_users_group_stages_a_snapshot(self) -> None:
        root = self.t / 'products'
        root.mkdir()
        (root / 'Tests.xctestrun').write_text('plist')
        with mock.patch.object(FCL, 'team_member', return_value=False), \
                mock.patch.object(FCL, 'not_service_user', return_value=True):
            staged, _ = FCL.stage_copy(root)
        import tarfile
        with tarfile.open(staged.with_name('products.fl-input.tar')) as archive:
            self.assertIn('products/Tests.xctestrun', archive.getnames())

    def test_a_single_owner_input_the_snapshot_refuses_stages_without_one(self) -> None:
        root = self.t / 'products'
        root.mkdir()
        (root / 'Tests.xctestrun').write_text('plist')
        (root / 'id_key').write_text('secret')
        (root / 'id_key').chmod(0o600)
        with mock.patch.object(FCL, 'team_member', return_value=False), \
                mock.patch.object(FCL, 'not_service_user', return_value=True):
            staged, _ = FCL.stage_copy(root)
        self.assertTrue((staged / 'id_key').exists())
        self.assertFalse(staged.with_name('products.fl-input.tar').exists())


if __name__ == '__main__':
    unittest.main()
