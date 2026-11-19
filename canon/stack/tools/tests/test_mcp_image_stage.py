"""L4-0256: image replies use the member's fd-confined stage reader."""
from _scratch import scratch_dir
import sys
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[3]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir())
import frostline_mcp as m
import frostline_users as USERS

class StageImages(unittest.TestCase):
    def test_member_images_use_stage_reader(self):
        for tool, args, out in [('strip', {}, '{"out":"/stage/out.png"}'),
                                 ('motion', {'plot':'/stage/out.png'}, '{}')]:
            with patch.object(m, 'member', return_value='alice'), patch.object(USERS, 'read_stage_file', return_value=b'png') as read:
                self.assertEqual(m.image_path(tool, args, out), b'png')
                read.assert_called_once_with('alice', '/stage/out.png', limit=4<<20)

    def test_symlink_swap_refused_without_service_user_fallback(self):
        with patch.object(m, 'member', return_value='alice'), patch.object(USERS, 'read_stage_file', side_effect=ValueError('symlink')), patch('builtins.open') as opened:
            self.assertIsNone(m.image_path('strip', {}, '{"out":"/stage/out.png"}'))
            opened.assert_not_called()
