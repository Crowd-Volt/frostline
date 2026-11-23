"""canon4.26 goal 2: `frostline push-file` (into an app's saved home and the running one) and `up --secrets` (fixture secrets
as launch environment / arguments: a 0600 file, names only in the session, values redacted from the runner's record).
Run: python3 -m unittest canon/stack/tools/tests/test_push_secrets.py"""
import argparse
import importlib.util
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
spec = importlib.util.spec_from_file_location('frostline_cli_push', Path(__file__).resolve().parents[1] / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)


class PushFile(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.app = self.d / 'Demo.app'
        self.app.mkdir()
        import plistlib
        (self.app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'org.example.demo'}))
        self.p = [mock.patch.object(fl, 'APP_DATA', self.d / 'appdata'), mock.patch.object(fl, 'R', self.d),
                  mock.patch.object(fl.H, 'resolve_app', lambda cfg, name: self.app),
                  mock.patch.object(fl, 'read_session', lambda: None)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        import shutil
        shutil.rmtree(self.d)

    def ns(self, **kw):
        base = dict(app='Demo', source=None, dest=None, to='documents')
        base.update(kw)
        return argparse.Namespace(**base)

    def test_documents_default_and_saved_store(self):
        src = self.d / 'vault.kdbx'
        src.write_bytes(b'kdbx')
        out = fl.cmd_push_file(self.ns(source=str(src)))
        self.assertTrue(out['ok'])
        got = self.d / 'appdata/default/org.example.demo/home/Documents/vault.kdbx'
        self.assertEqual(got.read_bytes(), b'kdbx')
        self.assertEqual(out['pushed'][0]['path'], 'Documents/vault.kdbx')
        self.assertFalse(out['running'])

    def test_files_place_and_dest(self):
        src = self.d / 'game.nes'
        src.write_bytes(b'NES')
        out = fl.cmd_push_file(self.ns(source=str(src), dest='roms/', to='files'))
        rel = out['pushed'][0]['path']
        self.assertTrue(rel.endswith('File Provider Storage/roms/game.nes'), rel)
        self.assertTrue((self.d / 'appdata/default/org.example.demo/home' / rel).is_file())

    def test_refuses_escape(self):
        src = self.d / 'x'
        src.write_text('x')
        for bad in ('../x', '/etc/x', 'a/../../x'):
            with self.assertRaises(fl.Fail):
                fl.cmd_push_file(self.ns(source=str(src), dest=bad, to='home'))
        with self.assertRaises(fl.Fail):
            fl.cmd_push_file(self.ns(source=str(src), to='home'))   # home needs DEST

    def test_tar_on_stdin_skips_links(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w') as t:
            data = b'GPX'
            ti = tarfile.TarInfo('walk.gpx')
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
            ln = tarfile.TarInfo('evil')
            ln.type = tarfile.SYMTYPE
            ln.linkname = '/etc/passwd'
            t.addfile(ln)
        buf.seek(0)
        with mock.patch.object(sys, 'stdin', mock.Mock(buffer=buf)):
            out = fl.cmd_push_file(self.ns(source='-'))
        self.assertEqual([r['name'] for r in out['pushed']], ['walk.gpx'])
        home = self.d / 'appdata/default/org.example.demo/home/Documents'
        self.assertEqual(sorted(x.name for x in home.iterdir()), ['walk.gpx'])

    def test_running_app_gets_it_too(self):
        prefix = self.d / 'prefix'
        (prefix / 'Users/runner').mkdir(parents=True)
        store = str(self.d / 'appdata/default/org.example.demo')
        sess = {'state': 'ready', 'app_data': {'store': store}, 'prefix': str(prefix)}
        src = self.d / 'a.txt'
        src.write_text('a')
        with mock.patch.object(fl, 'read_session', lambda: sess), mock.patch.object(fl, 'supervisor_alive', lambda s: True):
            out = fl.cmd_push_file(self.ns(source=str(src)))
        self.assertTrue(out['running'])
        self.assertEqual((prefix / 'Users/runner/Documents/a.txt').read_text(), 'a')


class Secrets(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.p = mock.patch.object(fl, 'SECRETS_DIR', self.d / 'secrets')
        self.p.start()
        self.sec = self.d / 'secrets.json'
        self.sec.write_text(json.dumps({'wordpress': {'app_password': 'hunter2-app-pass'}, 'pin': '424242'}))

    def tearDown(self):
        self.p.stop()
        import shutil
        shutil.rmtree(self.d)

    def parse(self, argv):
        ap = argparse.ArgumentParser()
        ap.add_argument('--app-arg', action=fl._OrderedArg, default=[])
        ap.add_argument('--secret-arg', action=fl._OrderedArg, dest='app_arg')
        ap.add_argument('--secret-env', action='append', default=[])
        ap.add_argument('--secrets')
        return ap.parse_args(argv)

    def test_ordered_args_env_and_file(self):
        a = self.parse(['--secrets', str(self.sec), '--app-arg=-ui-test-site-pass', '--secret-arg', 'wordpress.app_password',
                        '--secret-env', 'LAB_PIN=pin', '--app-arg=-x'])
        path, kept = fl._launch_secrets(a, 'sid1')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        body = json.loads(path.read_text())
        self.assertEqual(body['args'], ['-ui-test-site-pass', 'hunter2-app-pass', '-x'])
        self.assertEqual(body['env'], {'LAB_PIN': '424242'})
        self.assertEqual(sorted(body['redact']), ['pin', 'wordpress.app_password'])
        self.assertNotIn('hunter2', json.dumps(kept))
        self.assertNotIn('424242', json.dumps(kept))
        self.assertEqual(kept['env'], ['LAB_PIN'])

    def test_missing_name_does_not_print_values(self):
        a = self.parse(['--secrets', str(self.sec), '--secret-env', 'X=nope'])
        with self.assertRaises(fl.Fail) as cm:
            fl._launch_secrets(a, 'sid2')
        self.assertNotIn('hunter2', str(cm.exception.__dict__))

    def test_no_secrets_no_file(self):
        self.assertEqual(fl._launch_secrets(self.parse(['--app-arg', 'a']), 'sid3'), (None, None))
        with self.assertRaises(fl.Fail):
            fl._launch_secrets(self.parse(['--secret-arg', 'pin']), 'sid4')   # needs --secrets


if __name__ == '__main__':
    unittest.main()
