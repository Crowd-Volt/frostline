"""lab 4 t95: MCP `record` for a member of a shared box. Before (MEASURED, team box 4.37.1, as member amelia through `frostline mcp`):
`record` start with the MCP's own default folder was refused ("a member path must be inside your own stage"), any folder in the
member's home was refused, and the default folder (the member area under the service user's 700 state) was unreadable to the
member. Now the frostline command makes the member's own /var/tmp/frostline-stage-UID/mcp/records and names it to the server
(--member-out); recordings go there (the member's to read, copy, scp), a background recording in the member area is allowed,
and a folder outside the stage is refused with the way that works.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_record_member.py"""
from _scratch import scratch_dir
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-mcprec-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_mcp as M   # noqa: E402
import frostline_users as USERS   # noqa: E402
import frostline_client as C   # noqa: E402

STAGE = '/var/tmp/frostline-stage-1001'
OUT = STAGE + '/mcp'


class RecordDir(unittest.TestCase):
    def setUp(self):
        self.p = [mock.patch.object(M, 'member', lambda: 'amelia'), mock.patch.object(M, 'MEMBER_OUT', OUT),
                  mock.patch.object(USERS, 'stage_open', lambda user, path, flags: os.open('/', os.O_PATH)),
                  mock.patch.object(USERS, 'stage_roots', lambda user: [Path(STAGE), Path('/var/tmp/frostline-exec-1001')])]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_default_goes_to_the_members_own_stage(self):
        d = M.record_dir(None)
        self.assertTrue(d.startswith(OUT + '/records/rec-'), d)

    def test_a_name_goes_under_it(self):
        self.assertEqual(M.record_dir('take1'), OUT + '/records/take1')
        with self.assertRaises(ValueError):
            M.record_dir('../x')

    def test_a_home_path_is_refused_with_the_working_way(self):
        with self.assertRaises(ValueError) as e:
            M.record_dir('/home/amelia/recs/take1')
        self.assertIn(OUT + '/records', str(e.exception))
        self.assertIn('omit dir', str(e.exception))

    def test_a_path_in_the_stage_is_kept(self):
        self.assertEqual(M.record_dir(STAGE + '/mine/take2'), STAGE + '/mine/take2')

    def test_start_and_stop_argv(self):
        start = M.argv_for('record', {'action': 'start', 'dir': 'take3'})
        self.assertEqual(start[:2], ['record', OUT + '/records/take3'])
        self.assertIn('--background', start)
        self.assertEqual(M.argv_for('record', {'action': 'stop', 'dir': 'take3'}), ['record', OUT + '/records/take3', '--stop'])

    def test_a_stage_folder_the_server_cannot_verify_falls_back_to_the_member_area(self):
        with mock.patch.object(USERS, 'stage_open', side_effect=USERS.StageError(13, 'no', OUT)):
            self.assertIn('mcp-records', M.record_dir(None))


class Outputs(unittest.TestCase):
    def test_background_recording_in_the_member_area_is_written_as_is(self):
        with tempfile.TemporaryDirectory() as t:
            agent = Path(t)
            req = str(USERS.member_area(agent.parent if False else Path(os.environ['FROSTLINE_STATE']), 'amelia') / 'mcp-records' / 'rec-1')
            o = USERS.Outputs('amelia', agent / 'outputs', agent)
            with mock.patch.object(USERS, 'in_member_area', lambda root, who, p: True):
                self.assertEqual(o.dir(req, key=True), req)
                self.assertEqual(o.dir(req, key=True, existing=True), req)


class Client(unittest.TestCase):
    def test_mcp_gets_the_members_folder(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(C, 'stage_root', lambda: Path(t)), \
                mock.patch.object(C, 'share', lambda p, w=True: True):
            out = C.mcp_member_out(['--device', 'amelia', 'mcp'])
            self.assertEqual(out, ['--device', 'amelia', 'mcp', '--member-out', str(Path(t) / 'mcp')])
            self.assertTrue((Path(t) / 'mcp' / 'records').is_dir())
            self.assertEqual(oct(os.stat(Path(t) / 'mcp').st_mode & 0o777), '0o700')


if __name__ == '__main__':
    unittest.main()
