"""lab 4 L4-0189 (dogfood 4.34 #1/#2/#3): `frostline report` and `record` through the installed client write the caller's own
files. The CLI (as the service user) writes into a private stage; the client copies it into the named directory as the caller
and removes the stage. A directory the caller cannot write is refused up front, naming it, with a next step.
The sudo hand-over is replaced by a stand-in CLI (no sudo, no service user); the ownership itself follows from the copy being
made by this process. Run: python3 -m unittest canon/stack/tools/tests/test_client_outputs.py"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('frostline_client_t', HERE / 'frostline_client.py')
FCL = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(FCL)

# a stand-in for `sudo -u frostline frostline ...`: report writes a bundle into --out; record writes frames/ into DIR
FAKE = textwrap.dedent('''
    import json, os, sys, time
    from pathlib import Path
    a = sys.argv[1:]
    seen = Path(os.environ['FAKE_SEEN']); seen.write_text(json.dumps(a))
    os.umask(0)
    if a[0] == 'report':
        out = Path(a[a.index('--out') + 1])
        b = out / 'frostline-report-x.tar.gz'
        b.write_bytes(b'bundle')
        print(json.dumps({'ok': True, 'cmd': 'report', 'path': str(b)}))
    elif a[0] == 'record':
        d = Path([x for x in a[1:] if not x.startswith('-')][0])
        if '--stop' in a:
            (d / 'summary.json').write_text('{}')
            print(json.dumps({'ok': True, 'cmd': 'record', 'out': str(d), 'kept': 3}))
        else:
            (d / 'frames').mkdir(exist_ok=True)
            (d / 'frames' / '000000.png').write_bytes(b'png')
            if '--background' in a:
                print(json.dumps({'ok': True, 'cmd': 'record', 'pid': 1, 'out': str(d), 'stop': 'frostline record --stop %s' % d}))
            else:
                (d / 'summary.json').write_text('{}')
                print(json.dumps({'ok': True, 'cmd': 'record', 'out': str(d), 'kept': 1}))
''')


class ClientOutputs(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.fake = self.t / 'fake_cli.py'
        self.fake.write_text(FAKE)
        self.seen = self.t / 'seen.json'
        self.stages = self.t / 'stages'
        self.stages.mkdir(mode=0o711)
        os.environ['FAKE_SEEN'] = str(self.seen)
        self.p = [mock.patch.object(FCL, 'sudo_argv', lambda args, interactive: [sys.executable, '-B', str(self.fake)] + list(args)),
                  mock.patch.object(FCL, 'stage_root', lambda: self.stages)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def run_client(self, raw, cmd):
        out, err = io.StringIO(), io.StringIO()
        buf = io.BytesIO()
        out.buffer = buf
        with redirect_stdout(out), redirect_stderr(err):
            rc = FCL.outputs_as_caller(raw, cmd, True, False)
        return rc, buf.getvalue().decode() + out.getvalue(), err.getvalue()

    def test_report_into_a_directory_lands_as_the_callers_file(self):
        dest = self.t / 'home'
        dest.mkdir()
        rc, out, _ = self.run_client(['report', '--out', str(dest)], 'report')
        self.assertEqual(rc, 0)
        given = json.loads(self.seen.read_text())
        self.assertTrue(given[given.index('--out') + 1].startswith(str(self.stages)))   # the CLI never wrote DEST itself
        b = dest / 'frostline-report-x.tar.gz'
        self.assertEqual(b.read_bytes(), b'bundle')
        self.assertEqual(os.stat(b).st_uid, os.getuid())
        self.assertEqual(json.loads(out.strip().splitlines()[-1])['path'], str(b))
        self.assertEqual(list(self.stages.iterdir()), [])   # the stage is gone

    def test_report_default_is_the_current_directory(self):
        dest = self.t / 'cwd'
        dest.mkdir()
        old = os.getcwd()
        os.chdir(dest)
        try:
            rc, _, _ = self.run_client(['report'], 'report')
        finally:
            os.chdir(old)
        self.assertEqual(rc, 0)
        self.assertTrue((dest / 'frostline-report-x.tar.gz').is_file())

    @unittest.skipIf(os.geteuid() == 0, 'root can write anywhere')
    def test_unwritable_directory_is_refused_with_the_path(self):
        dest = self.t / 'ro'
        dest.mkdir(mode=0o555)
        rc, out, err = self.run_client(['report', '--out', str(dest)], 'report')
        self.assertEqual(rc, 2)
        o = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(o['error'], 'permission')
        self.assertIn(str(dest), o['message'])
        self.assertEqual(o['next'], 'frostline report --out /tmp')
        self.assertIn('--out /tmp', err)
        self.assertFalse(self.seen.exists())   # never handed over
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_record_foreground(self):
        dest = self.t / 'take1'
        rc, out, _ = self.run_client(['record', str(dest), '--seconds', '1'], 'record')
        self.assertEqual(rc, 0)
        self.assertEqual((dest / 'frames' / '000000.png').read_bytes(), b'png')
        self.assertEqual(os.stat(dest / 'frames').st_uid, os.getuid())
        self.assertEqual(json.loads(out.strip().splitlines()[-1])['out'], str(dest))
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_record_background_then_stop(self):
        dest = self.t / 'take2'
        rc, out, _ = self.run_client(['record', str(dest), '--background'], 'record')
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.strip().splitlines()[-1])['stop'], 'frostline record --stop %s' % dest)
        stage = Path((dest / FCL.STAGE_MARK).read_text().strip())
        self.assertTrue(stage.is_dir())
        rc, out, _ = self.run_client(['record', '--stop', str(dest)], 'record')
        self.assertEqual(rc, 0)
        self.assertTrue((dest / 'summary.json').is_file())
        self.assertTrue((dest / 'frames' / '000000.png').is_file())
        self.assertFalse((dest / FCL.STAGE_MARK).exists())
        self.assertFalse(stage.exists())

    def test_help_is_handed_over(self):
        self.assertIsNone(FCL.outputs_as_caller(['report', '--help'], 'report', True, False))


if __name__ == '__main__':
    unittest.main()
