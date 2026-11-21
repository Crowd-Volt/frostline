"""lab 4 DOGFOOD-1 #2 (S1): MCP `record` saved where the caller cannot read (an admin on a shared box, or anyone on a box
without the users group: /var/lib/frostline/... is the service user's 700 state). Every caller other than the service user
now records into their own stage folder, and `fetch` returns the strip and a small video in the reply."""
from _scratch import scratch_dir
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-df1rec-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_mcp as M   # noqa: E402
import frostline_users as U   # noqa: E402  (the module frostline_mcp imports inside its functions)


def _read_capped(who, p, limit):
    if os.path.getsize(p) > limit:   # as the real one: StageError (an OSError) when larger than the limit
        raise OSError(27, 'larger than %d bytes' % limit)
    return open(p, 'rb').read()


class RecordFolder(unittest.TestCase):
    def test_admin_and_no_group_callers_get_their_folder(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(M, 'MEMBER_OUT', d), \
                mock.patch.object(U, 'caller', lambda *a: 'amelia'), mock.patch.object(U, 'multi_user', lambda: False), \
                mock.patch.object(U, 'stage_open', lambda who, p, fl: os.open(p, os.O_RDONLY)):
            self.assertIsNone(M.member())          # not a member: an admin / a box without the group
            self.assertEqual(M.member_out(), d)
            self.assertTrue(M.record_dir(None).startswith(os.path.join(d, 'records', 'rec-')))
            self.assertEqual(M.record_dir('take1'), os.path.join(d, 'records', 'take1'))

    def test_service_user_keeps_the_state(self):
        with mock.patch.object(M, 'MEMBER_OUT', '/x'), mock.patch.object(U, 'caller', lambda *a: None):
            self.assertIsNone(M.member_out())

    def test_member_refusal_names_no_shell_command(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(M, 'MEMBER_OUT', d), \
                mock.patch.object(U, 'caller', lambda *a: 'm1'), mock.patch.object(U, 'multi_user', lambda: True), \
                mock.patch.object(U, 'is_admin', lambda u: False), mock.patch.object(U, 'stage_roots', lambda u: [Path(d)]), \
                mock.patch.object(U, 'stage_open', lambda who, p, fl: os.open(p, os.O_RDONLY)):
            with self.assertRaises(ValueError) as e:
                M.record_dir('/home/m1/x')
            self.assertNotIn('From a shell', str(e.exception))
            self.assertIn('fetch=true', str(e.exception))


class Fetch(unittest.TestCase):
    def test_strip_and_video_come_back(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(M, 'MEMBER_OUT', d), \
                mock.patch.object(U, 'caller', lambda *a: 'amelia'), mock.patch.object(U, 'multi_user', lambda: False), \
                mock.patch.object(U, 'stage_open', lambda who, p, fl: os.open(p, os.O_RDONLY)), \
                mock.patch.object(U, 'read_stage_file', _read_capped):
            rec = Path(d) / 'records' / 'r1'; rec.mkdir(parents=True)
            (rec / 'strip.png').write_bytes(b'\x89PNG....'); (rec / 'video.mkv').write_bytes(b'\x1aE\xdf\xa3mkv')
            blocks = M.record_fetch(json.dumps({'ok': True, 'out': str(rec), 'video': str(rec / 'video.mkv')}))
            self.assertEqual([b['type'] for b in blocks], ['image', 'resource', 'text'])   # DOGFOOD-2 #16: + the name to save it as
            self.assertEqual(base64.b64decode(blocks[1]['resource']['blob']), b'\x1aE\xdf\xa3mkv')
            big = M.record_fetch(json.dumps({'ok': True, 'out': str(rec), 'video': str(rec / 'video.mkv')}), cap=3)
            self.assertIn('could not be returned', big[-1]['text'])   # canon4.37.7.2: #846 reworded the line; its test still read the old words

    def test_start_reply_says_how_to_stop_with_the_tool(self):
        out = M.mcp_stop_hint(json.dumps({'ok': True, 'out': '/s/r', 'stop': 'frostline record --stop /s/r'}))
        self.assertEqual(json.loads(out)['stop'], 'record {"action": "stop", "dir": "/s/r"}')

    def test_schema_has_fetch(self):
        rec = [t for t in M.TOOLS if t[0] == 'record'][0]
        self.assertIn('fetch', rec[2]['properties'])


class Client(unittest.TestCase):
    def test_client_names_a_folder_for_any_caller_but_the_service_user(self):
        src = (TOOLS / 'frostline_client_main.py').read_text()
        self.assertIn("'--member-out' not in argv and not_service_user():", src)


if __name__ == '__main__':
    unittest.main()
