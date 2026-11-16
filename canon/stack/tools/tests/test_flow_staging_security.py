import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_client_outputs import FCL

class StagingSecurity(unittest.TestCase):
    def test_links_and_partial_cleanup(self):
        for kind in ('file', 'directory', 'dangling', 'internal-private'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as td:
                t = Path(td); src = t / '.maestro'; src.mkdir()
                (src / 'flow.yaml').write_text('---\n- assertTrue: true\n')
                secret = t / 'private'; secret.write_text('SYNTHETIC_CANARY_ONLY'); secret.chmod(0o600)
                target = {'file': secret, 'directory': t, 'dangling': t / 'absent', 'internal-private': src / 'private'}[kind]
                if kind == 'internal-private':
                    target.write_text('SYNTHETIC_CANARY_ONLY'); target.chmod(0o600)
                (src / 'linked').symlink_to(target)
                stage = t / 'stage'; stage.mkdir()
                with patch.object(FCL, 'stage_root', return_value=stage), patch.object(FCL, 'team_member', return_value=True), \
                     patch.object(FCL, 'share'), patch.object(FCL, 'share_tree'):
                    with self.assertRaises(OSError):
                        FCL.stage_copy(src, skip_private=True)
                self.assertEqual(list(stage.iterdir()), [])

    def test_swapped_entry_is_never_followed(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); src = t / '.maestro'; src.mkdir()
            victim = src / 'flow.yaml'; victim.write_text('public')
            secret = t / 'private'; secret.write_text('SYNTHETIC_SWAP_CANARY'); secret.chmod(0o600)
            stage = t / 'stage'; stage.mkdir()
            original = os.open
            def swap(path, flags, *args, **kwargs):
                if path == 'flow.yaml':
                    victim.unlink(); victim.symlink_to(secret)
                return original(path, flags, *args, **kwargs)
            with patch.object(FCL, 'stage_root', return_value=stage), patch.object(FCL.os, 'open', side_effect=swap), \
                 patch.object(FCL, 'share') as share, patch.object(FCL, 'share_tree') as tree:
                with self.assertRaises(OSError): FCL.stage_copy(src, skip_private=True)
                share.assert_not_called(); tree.assert_not_called()
            self.assertEqual(list(stage.iterdir()), [])

    def test_byte_and_entry_limits_remove_partial_stage(self):
        for limit in ('FLOW_STAGE_BYTES', 'FLOW_STAGE_FILES'):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as td:
                t = Path(td); src = t / '.maestro'; src.mkdir()
                (src / 'a.yaml').write_text('public fixture')
                (src / 'b.yaml').write_text('public fixture')
                stage = t / 'stage'; stage.mkdir()
                with patch.object(FCL, 'stage_root', return_value=stage), patch.object(FCL, limit, 1), \
                     patch.object(FCL, 'share') as share, patch.object(FCL, 'share_tree') as tree:
                    with self.assertRaises(OSError): FCL.stage_copy(src, skip_private=True)
                    share.assert_not_called(); tree.assert_not_called()
                self.assertEqual(list(stage.iterdir()), [])

if __name__ == '__main__': unittest.main()
