"""lab 5 r9: an unmet expectation's screenshot and tree reach the caller. They are saved in the run directory, which is the
service user's, so on the installed route the failure named two paths its caller could not open, and an agent on MCP got
no picture at all (canon on 4.37.5 r1; DOGFOOD-2 #11)."""
import argparse
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_STATE', _state.name)
spec = importlib.util.spec_from_file_location('fl_evidence', HERE / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
_argv, sys.argv = sys.argv, ['frostline']
spec.loader.exec_module(fl)
sys.argv = _argv
import frostline_client as C  # noqa: E402
import frostline_human as H  # noqa: E402
import frostline_ui as U  # noqa: E402
import frostline_users as USERS  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'x' * 32
TREE = json.dumps([{'label': 'Home'}]).encode()


def run_dir():
    d = Path(scratch_dir(prefix='fl-evid-'))
    (d / 'expect').mkdir()
    (d / 'expect' / '101500-search.png').write_bytes(PNG)
    (d / 'expect' / '101500-search.tree.json').write_bytes(TREE)
    return d


class Service(unittest.TestCase):
    def out(self, name, run):
        buf = io.BytesIO()
        with mock.patch.object(fl, 'live_session', lambda *a, **k: {'run': str(run)}), \
                mock.patch.object(fl.sys, 'stdout', mock.Mock(buffer=buf)):
            fl.cmd_evidence(argparse.Namespace(name=name))
        return buf.getvalue()

    def test_the_two_files_of_the_callers_session_and_nothing_else(self):
        run = run_dir()
        self.assertEqual(self.out('101500-search.png', run), PNG)
        self.assertEqual(self.out('/any/where/101500-search.tree.json', run), TREE)   # only the name counts
        (run / 'session.json').write_text('{}')
        (run / 'expect' / '101501-link.png').symlink_to(run / 'session.json')
        for bad in ('../session.json', 'session.json', '101500-search.txt', '101501-link.png', '101509-none.png'):
            with self.assertRaises(fl.Fail) as e:
                self.out(bad, run)
            self.assertEqual(e.exception.kind, 'not-found', bad)

    def test_a_member_may_ask_for_it_on_their_own_device_only(self):
        self.assertIn('_evidence', USERS.MEMBER_HIDDEN)
        self.assertNotIn('_evidence', USERS.READ_ONLY)   # not another member's device
        self.assertNotIn('_evidence', USERS.NO_DEVICE)

    def test_what_expect_writes_is_what_the_command_serves(self):
        run = scratch_dir(self.addCleanup, prefix='fl-evid-')
        with mock.patch.object(fl, 'frame_bytes', lambda s: b'A'), mock.patch.object(fl, 'png_bytes', lambda b: PNG), \
                mock.patch.object(fl, 'get_tree', lambda s: {'nodes': []}), mock.patch.object(fl, 'session_time_scale', lambda s=None: 1):
            ev = fl.Expect({'run': run}, visible=['x'], step='a step / with: odd chars')._evidence([])
        for key in ('screenshot', 'tree'):
            self.assertTrue(fl.EVIDENCE_NAME.fullmatch(Path(ev[key]).name), ev[key])


class Client(unittest.TestCase):
    FAIL = {'ok': False, 'cmd': 'expect', 'error': 'expectation', 'message': "step 'search': expected visible 'X'",
            'visible': ['Home', 'Search'], 'screenshot': '/var/lib/frostline/runs/r1/expect/101500-search.png',
            'tree': '/var/lib/frostline/runs/r1/expect/101500-search.tree.json'}

    def test_which_commands_are_watched(self):
        self.assertTrue(C.wants_expectation(['expect', '--visible', 'Done']))
        self.assertTrue(C.wants_expectation(['tap-label', 'Search', '--expect-visible', 'Factory Town']))
        self.assertTrue(C.wants_expectation(['tap', '1', '2', '--expect-change']))
        self.assertFalse(C.wants_expectation(['tap', '1', '2']))
        self.assertFalse(C.wants_expectation(['type', '--', '--expect-change']))   # typed text, not an option
        self.assertFalse(C.wants_expectation([]))

    def fake_sudo(self, replies):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            k = argv.index('_evidence') if '_evidence' in argv else None
            if k is None:
                return mock.Mock(returncode=16, stdout=(json.dumps(self.FAIL) + '\n').encode())
            return mock.Mock(returncode=0 if argv[k + 1] in replies else 3, stdout=replies.get(argv[k + 1], b'{"ok":false}'))
        return calls, run

    def test_copies_land_next_to_the_caller_and_the_result_names_them(self):
        d = scratch_dir(self.addCleanup, prefix='fl-evid-cwd-')
        calls, run = self.fake_sudo({'101500-search.png': PNG, '101500-search.tree.json': TREE})
        out = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', run), mock.patch.object(C, 'evidence_dir', lambda: Path(d)), \
                mock.patch.object(sys, 'stdout', out):
            rc = C.expect_as_caller(['expect', '--visible', 'X', '--json'], 'expect', True, False)
        self.assertEqual(rc, 16)
        o = json.loads(out.getvalue())
        self.assertEqual(o['screenshot'], os.path.join(d, 'expect-101500-search.png'))
        self.assertEqual(Path(o['screenshot']).read_bytes(), PNG)
        self.assertEqual(Path(o['tree']).read_bytes(), TREE)
        self.assertEqual(o['visible'], ['Home', 'Search'])
        self.assertEqual([c[c.index('_evidence') + 1] for c in calls if '_evidence' in c],
                         ['101500-search.png', '101500-search.tree.json'])

    def test_a_file_that_cannot_be_copied_leaves_no_unreadable_path(self):
        d = scratch_dir(self.addCleanup, prefix='fl-evid-cwd-')
        calls, run = self.fake_sudo({'101500-search.png': PNG})
        with mock.patch.object(C.subprocess, 'run', run):
            o = C.fetch_evidence(dict(self.FAIL), False, d)
        self.assertTrue(o['screenshot'].startswith(d))
        self.assertNotIn('tree', o)
        self.assertIn('tree not copied', o['evidence_error'])

    def test_plain_output_names_the_screenshot_and_what_is_on_screen(self):
        d = scratch_dir(self.addCleanup, prefix='fl-evid-cwd-')
        calls, run = self.fake_sudo({'101500-search.png': PNG, '101500-search.tree.json': TREE})
        err = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', run), mock.patch.object(C, 'evidence_dir', lambda: Path(d)), \
                mock.patch.object(sys, 'stderr', err):
            rc = C.expect_as_caller(['expect', '--visible', 'X'], 'expect', False, False)
        self.assertEqual(rc, 16)
        text = err.getvalue()
        self.assertIn(os.path.join(d, 'expect-101500-search.png'), text)
        self.assertIn('"Home", "Search"', text)
        self.assertNotIn('/var/lib/frostline', text)

    def test_a_met_expectation_and_other_failures_pass_through(self):
        ok = {'ok': True, 'cmd': 'expect', 'met': ["visible 'X'"], 'step': 's'}
        out = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', lambda argv, **kw: mock.Mock(returncode=0, stdout=(json.dumps(ok) + '\n').encode())), \
                mock.patch.object(sys, 'stdout', out):
            self.assertEqual(C.expect_as_caller(['expect', '--visible', 'X', '--json'], 'expect', True, False), 0)
        self.assertEqual(json.loads(out.getvalue()), ok)
        lines = H.failure(U.UI(json_out=False), 'tap', 'no-session', 'no session', {'screenshot': '/x.png'})
        self.assertFalse(any('/x.png' in x for x in lines))   # the extra lines belong to an expectation only


if __name__ == '__main__':
    unittest.main()
