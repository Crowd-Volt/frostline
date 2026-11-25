"""tooling lane, DOGFOOD-1 items 10, 22, 23: a flow file directly in the home folder, ui-tree --text, and a flow failure that
says what was on screen and where a picture the caller can open is.
Run: python3 -m unittest canon/stack/tools/tests/test_dogfood1_tooling.py"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-df1-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_client as FCL  # noqa: E402
import frostline_core as F  # noqa: E402

# the service CLI, faked: records its argv; FAKE_MODE fail = a step failed (exit 11) after writing the failure picture where
# the client asked and, with --output, the report folder
FAKE = r'''
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
Path(os.environ['FAKE_SEEN']).write_text(json.dumps(a))
flow = Path(a[1])
assert flow.read_text().startswith('appId'), flow
if os.environ.get('FAKE_MODE') == 'fail':
    shot = None
    if '--failure-copy' in a:
        (Path(a[a.index('--failure-copy') + 1]) / 'failure.png').write_bytes(b'\x89PNG fake')
        shot = a[a.index('--failure-as') + 1]
    if '--output' in a:
        out = Path(a[a.index('--output') + 1])
        (out / 'failure.png').write_bytes(b'\x89PNG fake')
        (out / 'report.json').write_text('{}')
        shot = str(out / 'failure.png')
    print(json.dumps({'ok': False, 'cmd': 'flow', 'error': 'flow-failed', 'file': str(flow), 'screenshot': shot,
                      'message': 'step 3 failed. Screenshot: %s' % shot}))
    sys.exit(11)
print(json.dumps({'ok': True, 'cmd': 'flow', 'file': str(flow)}))
'''


class Client(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup))
        self.home = self.t / 'home'
        self.home.mkdir()
        self.fake = self.t / 'fake_cli.py'
        self.fake.write_text(FAKE)
        self.seen = self.t / 'seen.json'
        self.stages = self.t / 'stages'
        self.stages.mkdir(mode=0o711)
        self.shot = self.home / 'flow-failure-000000.png'
        os.environ['FAKE_SEEN'] = str(self.seen)
        os.environ.pop('FAKE_MODE', None)
        self.p = [mock.patch.object(FCL, 'dispatch_argv', lambda args, interactive: [sys.executable, '-B', str(self.fake)] + list(args)),
                  mock.patch.object(FCL, 'stage_root', lambda: self.stages),
                  mock.patch.object(FCL, 'must_stage', return_value=True),
                  mock.patch.object(FCL, 'team_member', return_value=False),
                  mock.patch.object(FCL, 'local_png', lambda stem: self.shot),
                  mock.patch.object(FCL.Path, 'home', classmethod(lambda cls: self.home))]
        for x in self.p:
            x.start()
        self.flow = self.home / 'about.yaml'
        self.flow.write_text('appId: example.app\n---\n- assertVisible: About\n')

    def tearDown(self):
        for x in self.p:
            x.stop()
        os.environ.pop('FAKE_MODE', None)

    def run_flow(self, *more):
        raw = ['flow', str(self.flow)] + list(more)
        out, err = io.StringIO(), io.StringIO()
        out.buffer = io.BytesIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = FCL.yaml_flow_as_caller(raw, raw, True, False)
        text = out.buffer.getvalue().decode() + out.getvalue()
        return rc, [json.loads(l) for l in text.splitlines() if l.startswith('{')], err.getvalue()

    def test_a_flow_file_directly_in_the_home_folder_runs(self):   # item 10: it was refused ("will not copy your home")
        (self.home / 'notes.txt').write_text('not part of the flow')
        rc, rows, err = self.run_flow()
        self.assertEqual(rc, 0, err)
        sent = json.loads(self.seen.read_text())
        self.assertEqual(Path(sent[1]).name, 'about.yaml')
        self.assertNotEqual(Path(sent[1]), self.flow)                  # the service read a copy ...
        self.assertTrue(str(sent[1]).startswith(str(self.stages)))
        self.assertEqual(rows[-1]['file'], str(self.flow))             # ... and the result names the caller's file
        self.assertIn('took only about.yaml', err)
        self.assertEqual(list(self.stages.iterdir()), [])              # nothing of the home was left in a stage

    def test_only_the_one_file_is_copied(self):
        (self.home / 'notes.txt').write_text('not part of the flow')
        # the member snapshot beside the copy (about.yaml.fl-input.tar) is the same file, archived for the service
        self.fake.write_text(FAKE + "\nassert sorted(p.name for p in flow.parent.iterdir() if not p.name.endswith('.fl-input.tar')) == ['about.yaml'], list(flow.parent.iterdir())\n")
        self.assertEqual(self.run_flow()[0], 0)

    def test_a_flow_only_its_owner_can_read_says_what_to_run(self):
        self.flow.chmod(0o600)
        rc, rows, err = self.run_flow()
        self.assertNotEqual(rc, 0)
        self.assertEqual(rows[-1]['error'], 'stage')
        self.assertIn('chmod 644 %s' % self.flow, rows[-1]['next'])
        self.assertFalse(self.seen.exists())

    def test_a_flow_in_its_own_folder_is_staged_as_before(self):
        d = self.home / 'flows'
        d.mkdir()
        self.flow = d / 'about.yaml'
        self.flow.write_text('appId: example.app\n---\n- runFlow: sub.yaml\n')
        (d / 'sub.yaml').write_text('appId: example.app\n---\n- launchApp\n')
        self.fake.write_text(FAKE + "\nassert (flow.parent / 'sub.yaml').is_file()\n")
        rc, rows, err = self.run_flow()
        self.assertEqual(rc, 0, err)
        self.assertNotIn('took only', err)

    def test_failure_picture_is_handed_to_the_caller(self):   # item 23, no --output
        os.environ['FAKE_MODE'] = 'fail'
        rc, rows, err = self.run_flow()
        self.assertEqual(rc, 11)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['screenshot'], str(self.shot))
        self.assertEqual(self.shot.read_bytes(), b'\x89PNG fake')
        self.assertEqual(os.stat(self.shot).st_uid, os.getuid())
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_failed_flow_with_output_is_one_error_and_no_stage_left(self):   # it added "service failed; output stage retained"
        os.environ['FAKE_MODE'] = 'fail'
        out = self.t / 'out'
        out.mkdir()
        rc, rows, err = self.run_flow('--output', str(out))
        self.assertEqual(rc, 11)
        self.assertEqual([r['error'] for r in rows], ['flow-failed'])
        self.assertEqual(rows[0]['screenshot'], str(out / 'failure.png'))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['failure.png', 'report.json'])
        self.assertEqual(list(self.stages.iterdir()), [])
        self.assertNotIn('--failure-copy', json.loads(self.seen.read_text()))

    def test_another_failure_still_keeps_the_output_stage(self):   # exit codes other than a failed step: unchanged
        os.environ['FAKE_MODE'] = 'fail'
        self.fake.write_text(FAKE.replace('sys.exit(11)', 'sys.exit(7)'))
        out = self.t / 'out'
        out.mkdir()
        rc, rows, err = self.run_flow('--output', str(out))
        self.assertEqual(rc, 7)
        self.assertEqual(rows[-1]['error'], 'publication')
        self.assertEqual(len(list(self.stages.iterdir())), 1)

    def test_team_member_and_dry_run_ask_for_no_copy(self):
        self.assertEqual(self.run_flow('--dry-run')[0], 0)
        self.assertNotIn('--failure-copy', json.loads(self.seen.read_text()))
        with mock.patch.object(FCL, 'team_member', return_value=True), mock.patch.object(FCL, 'snapshot_archive', lambda p: None):
            self.run_flow()
        self.assertNotIn('--failure-copy', json.loads(self.seen.read_text()))


class Service(unittest.TestCase):
    def test_failure_tail(self):
        rep = {'visible': ['Hello', 'Tapped 1×'], 'screenshot': '/home/u/flow-failure-1.png'}
        self.assertEqual(F.flow_failure_tail(rep), '. On screen: "Hello", "Tapped 1×". Screenshot: /home/u/flow-failure-1.png')
        self.assertEqual(F.flow_failure_tail({'visible': []}), '. On screen: no labelled element')
        self.assertEqual(F.flow_failure_tail({}), '')
        many = {'visible': ['L%d' % i for i in range(40)], 'visible_more': 5}
        self.assertIn('"L11" (+33 more)', F.flow_failure_tail(many))
        # tapOn's own error already lists what is visible: not said twice
        self.assertEqual(F.flow_failure_tail(rep, "no visible element matches {'text': 'x'} within 10 s; visible: ['Hello']"),
                         '. Screenshot: /home/u/flow-failure-1.png')

    def test_flow_and_ui_tree_options(self):
        p = F.parser()
        a = p.parse_args(['flow', 'x.yaml', '--failure-copy', '/s', '--failure-as', '/home/u/f.png'])
        self.assertEqual((a.failure_copy, a.failure_as), ('/s', '/home/u/f.png'))
        self.assertTrue(p.parse_args(['ui-tree', '--text']).text)
        self.assertFalse(p.parse_args(['ui-tree']).text)

    def test_ui_tree_text_rows(self):   # item 22: the rows a terminal gets, for a caller whose stdout is a pipe
        nodes = [{'label': 'Settings', 'c': [201, 425.5], 'vis': True, 'button': True}, {'label': 'hidden', 'c': [1, 1], 'vis': False}]
        buf = io.StringIO()
        with mock.patch.object(F, 'live_session', lambda *a, **k: {'id': 's'}), mock.patch.object(F, 'get_tree', lambda s, al, extra='', **k: {'nodes': nodes}), \
                mock.patch.object(F, 'scene_orientation', lambda s: 1), redirect_stdout(buf), self.assertRaises(SystemExit) as c:
            F.cmd_ui_tree(F.parser().parse_args(['ui-tree', '--text']))
        self.assertEqual(c.exception.code, 0)
        lines = buf.getvalue().splitlines()
        self.assertTrue(lines[0].startswith('1 labelled elements on screen'))
        self.assertIn('Settings', lines[1])
        self.assertIn('button 201,425', lines[1])
        self.assertNotIn('\x1b', buf.getvalue())
        self.assertNotIn('{', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
