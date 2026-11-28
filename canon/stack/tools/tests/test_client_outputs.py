"""lab 4 L4-0189 (dogfood 4.34 #1/#2/#3): `frostline report` and `record` through the installed client write the caller's own
files. The CLI (as the service user) writes into a private stage; the client copies it into the named directory as the caller
and removes the stage. A directory the caller cannot write is refused up front, naming it, with a next step.
The sudo hand-over is replaced by a stand-in CLI (no sudo, no service user); the ownership itself follows from the copy being
made by this process. Run: python3 -m unittest canon/stack/tools/tests/test_client_outputs.py"""
from _scratch import scratch_dir
import hashlib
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
spec = importlib.util.spec_from_file_location('frostline_client_t', HERE / 'frostline_client_main.py')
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
    if a[0] == 'flow':
        flow = Path(a[1])
        assert (flow.parent / '../visual/_common/launch.yaml').is_file()
        assert not (flow.parent.parent / 'private.env').exists()
        assert not (flow.parent.parent / 'app-source.ts').exists()
        print(json.dumps({'ok': True}))
    elif a[0] == 'report':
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
        self.t = Path(scratch_dir(self.addCleanup))
        self.fake = self.t / 'fake_cli.py'
        self.fake.write_text(FAKE)
        self.seen = self.t / 'seen.json'
        self.stages = self.t / 'stages'
        self.stages.mkdir(mode=0o711)
        os.environ['FAKE_SEEN'] = str(self.seen)
        self.p = [mock.patch.object(FCL, 'dispatch_argv', lambda args, interactive: [sys.executable, '-B', str(self.fake)] + list(args)),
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

    def test_a_completed_native_failure_publishes_its_summary_and_keeps_its_error(self) -> None:
        target = self.t / 'caller-take'
        target.mkdir()
        stage = self.stages / 'native'
        stage.mkdir()
        (target / FCL.STAGE_MARK).write_text(str(stage))
        failure = {'kind': 'no-first-frame', 'message': 'DisplayHost did not answer the native screenshot',
                   'next': 'frostline status'}
        summary = {'frames': 0, 'kept': 0, 'failure': failure}
        (stage / 'summary.json').write_text(json.dumps(summary))
        (stage / 'recorder-identity.json').write_text('{}')
        complete = {name: hashlib.sha256((stage / name).read_bytes()).hexdigest()
                    for name in ('summary.json', 'recorder-identity.json')}
        receipt = stage / 'recording-complete.json'
        stop = ['record', '--stop', str(target)]

        receipt.write_text(json.dumps({**complete, 'summary.json': 'wrong digest'}))
        result = {'ok': False, 'error': 'no-first-frame', 'message': failure['message']}
        self.fake.write_text(f'print({json.dumps(json.dumps(result))})\nraise SystemExit(12)\n')
        rc, stdout, _ = self.run_client(stop, 'record')
        self.assertEqual((rc, json.loads(stdout.splitlines()[-1])['error']), (12, 'publication'))
        self.assertTrue(stage.exists())

        other = dict(summary, failure=dict(failure, kind='unsupported'))
        (stage / 'summary.json').write_text(json.dumps(other))
        receipt.write_text(json.dumps({**complete, 'summary.json': hashlib.sha256((stage / 'summary.json').read_bytes()).hexdigest()}))
        rc, stdout, _ = self.run_client(stop, 'record')
        self.assertEqual((rc, json.loads(stdout.splitlines()[-1])['error']), (12, 'publication'))
        self.assertTrue(stage.exists())
        (stage / 'summary.json').write_text(json.dumps(summary))

        receipt.write_text(json.dumps(complete))
        self.fake.write_text(f'print({json.dumps(json.dumps(result))})\nraise SystemExit(1)\n')
        rc, stdout, _ = self.run_client(stop, 'record')
        self.assertEqual((rc, json.loads(stdout.splitlines()[-1])['error']), (1, 'publication'))
        self.assertTrue(stage.exists())

        self.fake.write_text(f'print({json.dumps(json.dumps(result))})\nraise SystemExit(12)\n')
        rc, stdout, _ = self.run_client(stop, 'record')
        self.assertEqual((rc, json.loads(stdout.splitlines()[-1])['error']), (12, 'no-first-frame'))
        self.assertEqual(json.loads((target / 'summary.json').read_text()), summary)
        self.assertFalse((target / FCL.STAGE_MARK).exists())
        self.assertFalse(stage.exists())
        rc, stdout, _ = self.run_client(stop, 'record')
        reply = json.loads(stdout.splitlines()[-1])
        self.assertEqual((rc, reply['error'], reply['next']), (12, 'no-first-frame', failure['next']))

    def test_foreground_display_failure_publishes_receipt_and_retains_kind(self) -> None:
        target = self.t / 'take'
        self.fake.write_text(textwrap.dedent("""
            import hashlib, json, sys
            from pathlib import Path
            stage = Path(sys.argv[2])
            failure = {'kind': 'no-first-frame', 'message': 'display.rgba is missing', 'next': 'frostline status'}
            files = {'summary.json': {'frames': 0, 'kept': 0, 'failure': failure}, 'recorder-identity.json': {}}
            for name, value in files.items():
                (stage / name).write_text(json.dumps(value))
            receipt = {name: hashlib.sha256((stage / name).read_bytes()).hexdigest() for name in files}
            (stage / 'recording-complete.json').write_text(json.dumps(receipt))
            print(json.dumps({'ok': False, 'error': failure['kind'], 'next': failure['next']}))
            raise SystemExit(12)
        """))
        rc, stdout, stderr = self.run_client(['record', str(target)], 'record')
        self.assertEqual(rc, 12)
        result, = stdout.splitlines()
        self.assertEqual(json.loads(result)['error'], 'no-first-frame')
        self.assertEqual(stderr, '')
        self.assertEqual(json.loads((target / 'summary.json').read_text())['failure']['kind'], 'no-first-frame')
        self.assertEqual(list(self.stages.iterdir()), [])
        rc, stdout, _ = self.run_client(['record', '--stop', str(target)], 'record')
        self.assertEqual(rc, 12)
        self.assertEqual(json.loads(stdout)['error'], 'no-first-frame')

    def test_maestro_sibling_subflow_is_staged_without_private_files(self):
        root = self.t / 'app' / '.maestro'
        flow = root / 'money' / 'buy.yaml'
        flow.parent.mkdir(parents=True)
        flow.write_text('appId: example.app\n---\n- runFlow: ../visual/_common/launch.yaml\n')
        helper = root / 'visual' / '_common' / 'launch.yaml'
        helper.parent.mkdir(parents=True)
        helper.write_text('appId: example.app\n---\n- launchApp\n')
        secret = root / 'private.env'
        secret.write_text('TOKEN=test-only\n')
        secret.chmod(0o600)
        (root.parent / 'app-source.ts').write_text('private source')
        out = io.StringIO()
        out.buffer = io.BytesIO()
        with mock.patch.object(FCL, 'must_stage', return_value=True), redirect_stdout(out):
            rc = FCL.yaml_flow_as_caller(['flow', str(flow)], ['flow', str(flow)], True, False)
        self.assertEqual(rc, 0)
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_maestro_readable_files_stage_under_restrictive_umask(self):
        root = self.t / 'flows'
        root.mkdir()
        flow = root / 'test.yaml'
        flow.write_text('appId: example.app\n---\n- launchApp\n')
        flow.chmod(0o644)
        private = root / 'private.env'
        private.write_text('fixture')
        private.chmod(0o600)
        old = os.umask(0o077)
        try:
            with mock.patch.object(FCL, 'team_member', return_value=True):
                staged, _ = FCL.stage_copy(root, skip_private=True)
        finally:
            os.umask(old)
        import tarfile
        with tarfile.open(staged.with_name('flows.fl-input.tar')) as archive:
            self.assertIn('flows/test.yaml', archive.getnames())
            self.assertNotIn('flows/private.env', archive.getnames())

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

    def test_a_solo_box_stages_a_snapshot_of_world_readable_test_inputs(self) -> None:
        """No frostline-users group: `test` still carries --evidence-dir, so the service takes only a member snapshot."""
        root = self.t / 'products'
        root.mkdir()
        run_file = root / 'Tests.xctestrun'
        run_file.write_text('plist')
        for raw, staged_input, name in ((['test', str(root)], 1, 'products'),
                                        (['test', '--xctestrun', str(run_file)], 2, 'Tests.xctestrun')):
            with self.subTest(raw=raw[1]), mock.patch.object(FCL, 'team_member', return_value=False), \
                    mock.patch.object(FCL, 'not_service_user', return_value=True), \
                    mock.patch.object(FCL, 'others_can_read_tree', return_value=True), mock.patch('atexit.register'):
                staged = Path(FCL.staged_paths(raw, False, False)[staged_input])
                self.assertEqual(staged.parent.parent, self.stages)
                self.assertTrue(staged.with_name(name + '.fl-input.tar').is_file())
        with mock.patch.object(FCL, 'not_service_user', return_value=True), mock.patch('atexit.register'):
            for raw in (['test', str(root), '--xctestrun', str(run_file)], ['test', f'--xctestrun={run_file}', str(root)]):
                with self.subTest(raw=raw):
                    argv = FCL.staged_paths(raw, False, False)
                    named = Path(argv[argv.index('--xctestrun') + 1])
                    products = Path(argv[argv.index('--path-alias') + 1].split('=', 1)[1])
                    self.assertEqual(named, products / 'Tests.xctestrun')

    def test_a_solo_box_test_input_with_an_owner_only_file_still_gets_a_snapshot(self) -> None:
        """One mode-600 file in the products must not leave `test` without the snapshot the service requires."""
        import tarfile
        root = self.t / 'products'
        root.mkdir()
        (root / 'Tests.xctestrun').write_text('plist')
        (root / 'store.sqlite').write_text('secret')
        (root / 'store.sqlite').chmod(0o600)
        with mock.patch.object(FCL, 'team_member', return_value=False), \
                mock.patch.object(FCL, 'not_service_user', return_value=True), mock.patch.object(FCL, 'SKIPPED', []), \
                mock.patch('atexit.register'), redirect_stderr(io.StringIO()) as err:
            staged = Path(FCL.staged_paths(['test', str(root)], False, False)[1])
        with tarfile.open(staged.with_name('products.fl-input.tar')) as archive:
            self.assertIn('products/Tests.xctestrun', archive.getnames())
            self.assertNotIn('products/store.sqlite', archive.getnames())
        self.assertFalse((staged / 'store.sqlite').exists())
        self.assertIn('store.sqlite', err.getvalue())

    def test_a_bare_app_name_survives_an_unsearchable_cwd(self):
        with mock.patch.object(FCL, 'caller_can_see', side_effect=PermissionError(13, 'cannot search cwd')):
            self.assertFalse(FCL.caller_app_exists('RegisteredHello'))
            with self.assertRaises(PermissionError):
                FCL.caller_app_exists('./Hello.app')

    def test_yaml_app_path_is_staged_as_caller(self):
        app = self.t / 'Example.app'
        app.mkdir()
        (app / 'Info.plist').write_text('synthetic metadata')
        flow = self.t / 'flow.yaml'
        flow.write_text('---\n- launchApp\n')
        self.fake.write_text("import sys,json,os\nfrom pathlib import Path\na=sys.argv[1:]\np=Path(a[a.index('--app')+1])\nassert p.name == 'Example.app'\nassert (p/'Info.plist').read_text() == 'synthetic metadata'\nPath(os.environ['FAKE_SEEN']).write_text(json.dumps(a))\nprint('{}')\n")
        out = io.StringIO()
        out.buffer = io.BytesIO()
        ignored = self.t / 'Unused.app'
        ignored.mkdir()
        raw = ['flow', str(flow), '--app=' + str(ignored), '--app', str(app), '--variant', 'device']
        with mock.patch.object(FCL, 'must_stage', side_effect=lambda p: str(p) == str(app)), redirect_stdout(out):
            self.assertEqual(FCL.yaml_flow_as_caller(raw, raw, True, False), 0)
        sent = json.loads(self.seen.read_text())
        self.assertNotEqual(sent[sent.index('--app') + 1], str(app))
        self.assertNotIn('--app=' + str(ignored), sent)
        self.assertEqual(sent[sent.index('--variant') + 1], 'device')
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_yaml_inputs_removed_when_child_cannot_start(self):
        app = self.t / 'Example.app'
        app.mkdir()
        (app / 'Info.plist').write_text('synthetic metadata')
        flow = self.t / 'flows' / 'flow.yaml'
        flow.parent.mkdir()
        flow.write_text('appId: test.example\n---\n- launchApp\n')
        raw = ['flow', str(flow), '--app', str(app)]
        with mock.patch.object(FCL, 'must_stage', return_value=True), \
             mock.patch.object(FCL.subprocess, 'Popen', side_effect=OSError('synthetic exec refusal')):
            with self.assertRaises(OSError):
                FCL.yaml_flow_as_caller(raw, raw, True, False)
        self.assertEqual(list(self.stages.iterdir()), [])
        self.assertTrue((app / 'Info.plist').exists())
        self.assertTrue(flow.exists())

    def test_yaml_failed_output_retained_while_app_input_is_removed(self):
        app = self.t / 'Example.app'
        app.mkdir()
        (app / 'Info.plist').write_text('synthetic metadata')
        flow = self.t / 'flow.yaml'
        flow.write_text('appId: test.example\n---\n- launchApp\n')
        self.fake.write_text("import sys,json\nfrom pathlib import Path\na=sys.argv[1:]\n"
                             "p=Path(a[a.index('--output')+1])\n(p/'partial.txt').write_text('evidence')\n"
                             "print(json.dumps({'ok':False}))\nsys.exit(1)\n")
        out = io.StringIO()
        out.buffer = io.BytesIO()
        dest = self.t / 'output'
        raw = ['flow', str(flow), '--app', str(app), '--output', str(dest)]
        with mock.patch.object(FCL, 'must_stage', side_effect=lambda p: str(p) == str(app)), redirect_stdout(out):
            self.assertEqual(FCL.yaml_flow_as_caller(raw, raw, True, False), 1)
        retained = list(self.stages.iterdir())
        self.assertEqual(len(retained), 1)
        self.assertEqual((retained[0] / 'partial.txt').read_text(), 'evidence')
        self.assertEqual((dest / 'partial.txt').read_text(), 'evidence')
        self.assertEqual(list(self.stages.glob('*/Example.app')), [])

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

    @unittest.skipIf(os.geteuid() == 0, 'root can write anywhere')
    def test_a_folder_of_the_agents_machine_says_paths_are_on_the_box(self):
        """S1 (eval run 1, t18/t22): /Users/me/take does not exist here and cannot be made; the refusal names the box, not an exception"""
        dest = self.t / 'ro2'
        dest.mkdir(mode=0o555)
        for target in (dest / 'sub' / 'take', Path('/Users/someone/take')):
            rc, out, err = self.run_client(['record', str(target), '--seconds', '1'], 'record')
            self.assertEqual(rc, 2)
            o = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(o['error'], 'permission')
            self.assertIn('on the Frostline machine', o['message'])
            self.assertIn('Paths are on the machine that runs frostline', o['message'])
            self.assertIn('frostline artifacts', o['message'])
            self.assertNotIn('Errno', o['message'])
            self.assertNotIn('Permission denied', o['message'])
            self.assertFalse(self.seen.exists())

    def test_record_foreground(self):
        dest = self.t / 'take1'
        rc, out, _ = self.run_client(['record', str(dest), '--seconds', '1'], 'record')
        self.assertEqual(rc, 0)
        self.assertEqual((dest / 'frames' / '000000.png').read_bytes(), b'png')
        self.assertEqual(os.stat(dest / 'frames').st_uid, os.getuid())
        self.assertEqual(json.loads(out.strip().splitlines()[-1])['out'], str(dest))
        self.assertEqual(list(self.stages.iterdir()), [])

    def test_early_record_refusal_keeps_its_single_result_and_discards_the_empty_stage(self):
        self.fake.write_text("import json, sys\nprint(json.dumps(dict(ok=False, error='usage', fits_seconds=0.1)))\nsys.exit(2)\n")
        dest = self.t / 'refused-record'
        rc, out, _ = self.run_client(['record', str(dest), '--background'], 'record')
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out), {'ok': False, 'error': 'usage', 'fits_seconds': 0.1})
        self.assertEqual(list(self.stages.iterdir()), [])
        self.assertEqual(list(dest.iterdir()), [])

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
