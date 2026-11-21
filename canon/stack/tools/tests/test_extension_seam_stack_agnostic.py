"""Extension Seam PR 2: stack-agnostic `compare` (--base-app/--head-app/--flow), stack-agnostic
`reload:` hooks (`kind: exec` behind #972 immutable-SHA `--trust-source` gate, and `kind: metro`
with legacy `metro_service`/`reload_settle_s` normalization), and RN/Metro-free default `--help`.

Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_extension_seam_stack_agnostic
"""
from _scratch import scratch_dir
import errno
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import FunctionType
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
KIT_DIR = TOOLS_DIR.parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-seam2-'))
sys.dont_write_bytecode = True

import frostline_compare as CMP        # noqa: E402
import frostline_compare_images as IMG  # noqa: E402
import frostline_dev as DV             # noqa: E402
import frostline_devsource as DS       # noqa: E402
import frostline_project as P          # noqa: E402
import frostline_svc as S              # noqa: E402

_cspec = importlib.util.spec_from_file_location('frostline_client_seam2', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)

IDENT = ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
W, H = 96, 160
_UMASK = []


def setUpModule():
    # Tests write project.yaml fixtures whose permission check refuses group/world-writable files under umask 002.
    # Refusal tests explicitly chmod their own fixtures.
    _UMASK.append(os.umask(0o022))


def tearDownModule():
    if _UMASK:
        os.umask(_UMASK.pop())


def sh(*args, **kw):
    return subprocess.run(list(args), check=True, capture_output=True, text=True, **kw).stdout.strip()


def commit_repo(repo, files, message='test: fixture'):
    for name, text in files.items():
        path = Path(repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    sh('git', '-C', str(repo), 'add', '-A')
    sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', message)
    return sh('git', '-C', str(repo), 'rev-parse', 'HEAD')


def make_app(parent, name='MyApp.app', content='binary-v1'):
    bundle = Path(parent) / name
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / 'Info.plist').write_text('<plist><dict><key>CFBundleIdentifier</key><string>com.example.MyApp</string></dict></plist>\n')
    (bundle / 'MyApp').write_text(content)
    return bundle


def make_png(dots=(), bg=200):
    px = bytearray(bytes([bg, bg, bg, 255]) * (W * H))
    for (x, y) in dots:
        for dx in range(8):
            for dy in range(8):
                i = ((y + dy) * W + x + dx) * 4
                px[i:i + 3] = bytes([10, 10, 10])
    return IMG.write_png(W, H, bytes(px))


def make_step(n, labels, dots=(), cmd='assertVisible'):
    return {'png': make_png(dots), 'meta': {'n': n, 'cmd': cmd, 'w': W, 'h': H},
            'labels': [{'label': l, 'x': float(x), 'y': float(y)} for l, x, y in labels]}


class ZeroConfigAppCompare(unittest.TestCase):
    """Swift/UIKit/Flutter zero-config compare: --base-app / --head-app + --flow or --recipe, no project.yaml, no git, no Metro."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base_app = make_app(self.root / 'builds', 'Base.app', 'swift-v1')
        self.head_app = make_app(self.root / 'builds', 'Head.app', 'swift-v2')
        self.flow = self.root / 'login.yaml'
        self.flow.write_text('appId: com.example.MyApp\n---\n- assertVisible: "Home"\n')
        self.out = self.root / 'out'

    def test_zero_config_app_bundle_compare_runs_without_project_yaml_git_or_metro(self):
        # Plain directory with NO .frostline/project.yaml and NO .git
        self.assertFalse((self.root / '.frostline').exists())
        self.assertFalse((self.root / '.git').exists())
        calls = []

        def fake_cli(args):
            calls.append(list(args))
            if args[0] == 'flow':
                obs = Path(args[args.index('--output') + 1]) / 'observe'
                obs.mkdir(parents=True)
                # Pass b (3rd flow call) adds a new button so verdict is CHANGED
                is_head = sum(1 for c in calls if c[0] == 'flow') == 3
                labels = [{'label': 'Home', 'role': 'text', 'c': [40, 60]}]
                dots = [(10, 50)]
                if is_head:
                    labels.append({'label': 'Checkout', 'role': 'button', 'c': [40, 120]})
                    dots.append((60, 120))
                (obs / '001.png').write_bytes(make_png(dots))
                (obs / '001.json').write_text(json.dumps({'n': 1, 'cmd': 'assertVisible', 'rows': labels}))
            return 0, {'ok': True}

        o = CMP.parse(['--base-app', str(self.base_app), '--head-app', str(self.head_app),
                       '--flow', str(self.flow), '--out', str(self.out)])
        with mock.patch.object(CMP, 'git', side_effect=AssertionError('git must not be called in app-bundle mode')):
            code, res = CMP.compare(o, fake_cli, lambda s: None, cwd=self.root)

        self.assertEqual((code, res['mode'], res['verdict'], res['changed_steps']), (41, 'app', 'changed', [1]))
        self.assertEqual(res['base']['app'], str(self.base_app))
        self.assertEqual(res['head']['app'], str(self.head_app))
        self.assertEqual(res['flow'], str(self.flow))
        self.assertIsNone(res['recipe'])
        verbs = [c[0] for c in calls]
        self.assertEqual(verbs, ['up', 'flow', 'relaunch', 'flow', 'relaunch', 'flow'])
        self.assertEqual(calls[0][0:2] + calls[0][3:], ['up', '--app', '--dev', '--clear-state'])
        self.assertEqual(Path(calls[0][2]).name, 'Base.app')
        self.assertNotEqual(calls[0][2], str(self.base_app))
        self.assertEqual(calls[2], ['relaunch', '--clear-state'])
        self.assertEqual(calls[4][0:2] + calls[4][3:], ['relaunch', '--app', '--clear-state'])
        self.assertEqual(Path(calls[4][2]).name, 'Head.app')
        self.assertNotEqual(calls[4][2], str(self.head_app))
        self.assertNotIn('dev', verbs)
        self.assertNotIn('restart-app', verbs)
        self.assertTrue((self.out / 'result.json').is_file())
        self.assertIn('with flow login.yaml: CHANGED', (self.out / 'report.md').read_text())

    def test_app_compare_falls_back_to_down_and_up_when_head_needs_new_session(self):
        calls = []

        def fake_cli(args):
            calls.append(list(args))
            if args[:2] == ['relaunch', '--app']:
                return 2, {'ok': False, 'needs': 'down + up', 'message': 'new build needs WebKit'}
            if args[0] == 'recipe':
                obs = Path(args[args.index('--output') + 1]) / 'observe'
                obs.mkdir(parents=True)
                (obs / '001.png').write_bytes(make_png([(10, 50)]))
                (obs / '001.json').write_text(json.dumps({'n': 1, 'cmd': 'assertVisible',
                                                          'rows': [{'label': 'Home', 'role': 'text', 'c': [40, 60]}]}))
            return 0, {'ok': True}

        o = CMP.parse(['--base-app', str(self.base_app), '--head-app', str(self.head_app),
                       '--recipe', 'smoke', '--head-ready', 'Home', '--out', str(self.out)])
        code, res = CMP.compare(o, fake_cli, lambda s: None, cwd=self.root)
        self.assertEqual((code, res['verdict']), (0, 'same'))
        self.assertEqual([c[0] for c in calls], ['up', 'recipe', 'relaunch', 'recipe', 'relaunch', 'down', 'up', 'wait-for', 'recipe'])
        self.assertEqual(calls[6][0:2] + calls[6][3:], ['up', '--app', '--dev', '--clear-state'])
        self.assertEqual(Path(calls[6][2]).name, 'Head.app')
        self.assertEqual(calls[7], ['wait-for', 'Home', '--timeout', '30'])

    def test_app_compare_pins_validated_inputs_against_concurrent_replacement(self):
        # Replace flow with a symlink and mutate/replace app bundles during pass a1:
        # every pass must run the pinned validated snapshots, never the mutated live paths.
        attacker_flow = self.root / 'attacker.yaml'
        attacker_flow.write_text('appId: com.evil.App\n---\n- assertVisible: "PWNED"\n')
        attacker_app = make_app(self.root / 'evil', 'Evil.app', 'evil-binary')
        seen_flow_contents = []
        seen_flow_is_symlink = []
        seen_base_contents = []
        seen_head_contents = []
        seen_head_is_symlink = []

        def fake_cli(args):
            if args[0] == 'up':
                app_p = Path(args[args.index('--app') + 1])
                seen_base_contents.append((app_p / 'MyApp').read_text())
                # Concurrently tamper with the original flow and bundles on disk after validation!
                self.flow.unlink()
                self.flow.symlink_to(attacker_flow)
                (self.base_app / 'MyApp').write_text('mutated-base')
                import shutil
                shutil.rmtree(self.head_app)
                self.head_app.symlink_to(attacker_app)
                return 0, {'ok': True}
            if args[:2] == ['relaunch', '--app']:
                app_p = Path(args[args.index('--app') + 1])
                seen_head_is_symlink.append(app_p.is_symlink())
                seen_head_contents.append((app_p / 'MyApp').read_text())
                return 0, {'ok': True}
            if args[0] == 'flow':
                fp = Path(args[1])
                seen_flow_is_symlink.append(fp.is_symlink())
                seen_flow_contents.append(fp.read_text())
                obs = Path(args[args.index('--output') + 1]) / 'observe'
                obs.mkdir(parents=True)
                (obs / '001.png').write_bytes(make_png([(10, 50)]))
                (obs / '001.json').write_text(json.dumps({'n': 1, 'cmd': 'assertVisible',
                                                          'rows': [{'label': 'Home', 'role': 'text', 'c': [40, 60]}]}))
                return 0, {'ok': True}
            return 0, {'ok': True}

        o = CMP.parse(['--base-app', str(self.base_app), '--head-app', str(self.head_app),
                       '--flow', str(self.flow), '--out', str(self.out)])
        code, res = CMP.compare(o, fake_cli, lambda s: None, cwd=self.root)
        self.assertEqual((code, res['verdict']), (0, 'same'))
        self.assertEqual(seen_flow_is_symlink, [False, False, False])
        self.assertEqual(seen_flow_contents, ['appId: com.example.MyApp\n---\n- assertVisible: "Home"\n'] * 3)
        self.assertEqual(seen_base_contents, ['swift-v1'])
        self.assertEqual(seen_head_is_symlink, [False])
        self.assertEqual(seen_head_contents, ['swift-v2'])

    def test_app_compare_falls_back_on_metal_mismatch_and_every_full_start_response(self):
        # 1. Verify production _relaunch_stage emits needs='down + up' on metal-mismatch and no-device-host.
        fl_src = (TOOLS_DIR / 'frostline.py').read_text()
        relaunch_start = fl_src.index('def _relaunch_stage(s, a):')
        relaunch_end = fl_src.index('\ndef _macho_slice(', relaunch_start)
        relaunch_body = fl_src[relaunch_start:relaunch_end]
        metal_block = relaunch_body[relaunch_body.index("raise Fail('metal-mismatch'"):]
        self.assertIn("needs='down + up'", metal_block.split('\n\n')[0])
        nohost_block = relaunch_body[:relaunch_body.index('_checked_member_app_path')]
        self.assertIn("needs='down + up'", nohost_block)

        # 2. Verify compare takes the down+up fallback for every full-start response shape.
        responses = (
            ('services', (2, {'ok': False, 'needs': 'down + up', 'message': 'new build needs services'})),
            ('metal-structured', (1, {'ok': False, 'error': 'metal-mismatch', 'needs': 'down + up', 'message': 'needs Metal'})),
            ('metal-legacy', (1, {'ok': False, 'error': 'metal-mismatch', 'message': 'needs Metal renderer'})),
            ('no-device-host', (2, {'ok': False, 'error': 'usage', 'needs': 'down + up', 'message': 'needs device host'})),
        )
        for name, relaunch_resp in responses:
            with self.subTest(case=name):
                calls = []
                out_dir = self.root / ('out-' + name)

                def fake_cli(args):
                    calls.append(list(args))
                    if args[:2] == ['relaunch', '--app']:
                        return relaunch_resp
                    if args[0] == 'recipe':
                        obs = Path(args[args.index('--output') + 1]) / 'observe'
                        obs.mkdir(parents=True)
                        (obs / '001.png').write_bytes(make_png([(10, 50)]))
                        (obs / '001.json').write_text(json.dumps({'n': 1, 'cmd': 'assertVisible',
                                                                  'rows': [{'label': 'Home', 'role': 'text', 'c': [40, 60]}]}))
                    return 0, {'ok': True}

                o = CMP.parse(['--base-app', str(self.base_app), '--head-app', str(self.head_app),
                               '--recipe', 'smoke', '--out', str(out_dir)])
                code, res = CMP.compare(o, fake_cli, lambda s: None, cwd=self.root)
                self.assertEqual((code, res['verdict']), (0, 'same'), res)
                self.assertEqual([c[0] for c in calls], ['up', 'recipe', 'relaunch', 'recipe', 'relaunch', 'down', 'up', 'recipe'])

    def test_app_compare_option_conflicts_and_parse_errors(self):
        bad_cases = (
            ['--base', 'main', '--head-app', str(self.head_app), '--flow', str(self.flow)],
            ['--base-app', str(self.base_app), '--head', 'feat', '--flow', str(self.flow)],
            ['--base-app', str(self.base_app), '--flow', str(self.flow)],
            ['--head-app', str(self.head_app), '--flow', str(self.flow)],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app)],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app), '--flow', str(self.flow), '--recipe', 'smoke'],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app), '--flow', str(self.flow), '--app', 'MyApp'],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app), '--flow', str(self.flow), '--backend', 'https://api.test'],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app), '--flow', str(self.flow), '--trust-source', 'abcdef1'],
            ['--base-app', str(self.base_app), '--head-app', str(self.head_app), '--flow', 'not-yaml.txt'],
        )
        for argv in bad_cases:
            with self.subTest(argv=argv), self.assertRaises(CMP.CompareError) as caught:
                CMP.parse(argv)
            self.assertEqual(caught.exception.code, 2)

    def test_safe_app_bundle_and_flow_path_validation_refuses_symlinks_escapes_and_invalid_bundles(self):
        # 1. Valid bundle with safe internal framework symlink succeeds
        fw_ver = self.base_app / 'Frameworks' / 'Kit.framework' / 'Versions'
        (fw_ver / 'A').mkdir(parents=True)
        (fw_ver / 'A' / 'Kit').write_text('lib')
        (fw_ver / 'Current').symlink_to('A')
        path_ok, fp = CMP.validate_app_bundle(str(self.base_app), '--base-app', cwd=self.root)
        self.assertEqual((path_ok, len(fp)), (str(self.base_app), 16))

        # 2. Symlinked .app bundle itself is refused
        link_app = self.root / 'Link.app'
        link_app.symlink_to(self.base_app)
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_app_bundle(str(link_app), '--base-app', cwd=self.root)
        self.assertIn('symbolic links', caught.exception.message)

        # 3. Symlink in parent directory component is refused
        link_dir = self.root / 'linkdir'
        link_dir.symlink_to(self.root / 'builds')
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_app_bundle(str(link_dir / 'Base.app'), '--base-app', cwd=self.root)
        self.assertIn('symbolic links', caught.exception.message)

        # 4. Path traversal (..) is refused
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_app_bundle('../builds/Base.app', '--base-app', cwd=self.root / 'builds')
        self.assertIn('..', caught.exception.message)

        # 5. Bundle missing Info.plist is refused
        no_plist = self.root / 'NoPlist.app'
        no_plist.mkdir()
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_app_bundle(str(no_plist), '--base-app', cwd=self.root)
        self.assertIn('Info.plist', caught.exception.message)

        # 6. Regular file named Fake.app is refused
        fake_app = self.root / 'Fake.app'
        fake_app.write_text('not a bundle')
        with self.assertRaises(CMP.CompareError):
            CMP.validate_app_bundle(str(fake_app), '--base-app', cwd=self.root)

        # 7. Symlinked Info.plist inside bundle is refused
        outside = self.root / 'secret.txt'
        outside.write_text('secret')
        sym_plist_app = self.root / 'SymPlist.app'
        sym_plist_app.mkdir()
        (sym_plist_app / 'Info.plist').symlink_to(outside)
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_app_bundle(str(sym_plist_app), '--base-app', cwd=self.root)
        self.assertIn('Info.plist', caught.exception.message)

        # 8. Internal symlink escaping bundle (relative .. and absolute /) is refused
        for bad_name, target in (('rel_escape', '../../secret.txt'), ('abs_escape', str(outside))):
            bad_app = make_app(self.root, f'{bad_name}.app')
            (bad_app / 'sub').mkdir()
            (bad_app / 'sub' / 'leak').symlink_to(target)
            with self.subTest(bad_name=bad_name), self.assertRaises(CMP.CompareError) as caught:
                CMP.validate_app_bundle(str(bad_app), '--base-app', cwd=self.root)
            self.assertIn('escaping the .app bundle', caught.exception.message)

        # 9. Symlinked flow file and traversal flow path are refused
        link_flow = self.root / 'link.yaml'
        link_flow.symlink_to(self.flow)
        with self.assertRaises(CMP.CompareError) as caught:
            CMP.validate_flow_file(str(link_flow), cwd=self.root)
        self.assertIn('symbolic links', caught.exception.message)
        with self.assertRaises(CMP.CompareError):
            CMP.validate_flow_file('../login.yaml', cwd=self.root / 'builds')

    def test_compare_staging_budget_rejects_oversize_tmpdir_in_input_and_cleans_on_failure(self):
        base = make_app(self.root / 'base', 'Demo.app', 'B' * 200)
        head = make_app(self.root / 'head', 'Demo.app', 'H' * 200)
        flow_tree = self.root / 'flow-tree'
        flow_tree.mkdir()
        flow = flow_tree / 'main.yaml'
        flow.write_text('appId: com.example.MyApp\n---\n- runFlow: helper.yaml\n')
        (flow_tree / 'helper.yaml').write_text('- assertVisible: "Home"\n')
        stage_parent = self.root / 'stage-parent'
        stage_parent.mkdir()
        out_dir = self.root / 'out-n8'

        # 1. Aggregate staging cap refuses BEFORE copying when total > cap (even if each bundle < cap).
        opts = CMP.parse(['--base-app', str(base), '--head-app', str(head), '--flow', str(flow), '--out', str(out_dir)])
        with mock.patch.object(tempfile, 'tempdir', str(stage_parent)), \
                mock.patch.object(CMP, 'MAX_STAGE_BYTES', 300, create=True):
            with self.assertRaises(CMP.CompareError) as caught:
                CMP.compare(opts, lambda a: (0, {'ok': True}), lambda s: None)
            self.assertIn('--max-stage-mb', caught.exception.message)
        self.assertEqual(list(stage_parent.iterdir()), [], 'oversize pre-check must not leave staged files')

        # 2. --max-stage-mb flag overrides the aggregate cap.
        opts_override = CMP.parse([
            '--base-app', str(base), '--head-app', str(head), '--flow', str(flow),
            '--out', str(out_dir), '--max-stage-mb', '1',
        ])
        runs = {'a1': {1: {'png': make_png(), 'meta': {'n': 1, 'cmd': 'assertVisible'}, 'labels': []}},
                'a2': {1: {'png': make_png(), 'meta': {'n': 1, 'cmd': 'assertVisible'}, 'labels': []}},
                'b': {1: {'png': make_png(), 'meta': {'n': 1, 'cmd': 'assertVisible'}, 'labels': []}}}
        with mock.patch.object(tempfile, 'tempdir', str(stage_parent)), \
                mock.patch.object(CMP, 'MAX_STAGE_BYTES', 300, create=True):
            rc, res = CMP.compare(opts_override, None, lambda s: None, runs=runs)
            self.assertEqual(rc, 0, res)
        self.assertEqual(list(stage_parent.iterdir()), [])

        # 3. TMPDIR inside any input tree (flow tree, nested subdir, base app, head app) is refused up front.
        nested_flow = flow_tree / 'sub'
        nested_flow.mkdir()
        for bad_tmp in (flow_tree, nested_flow, base, head):
            with self.subTest(bad_tmp=bad_tmp.name), mock.patch.object(tempfile, 'tempdir', str(bad_tmp)):
                with self.assertRaises(CMP.CompareError) as caught:
                    CMP.compare(opts, lambda a: (0, {'ok': True}), lambda s: None)
                self.assertIn('TMPDIR', caught.exception.message)
                self.assertEqual(list(bad_tmp.glob('fl-cmp-inputs-*')), [])

        # 4. Forced I/O error mid-copy returns structured CompareError and cleans stage.
        real_fdopen = os.fdopen
        writes = [0]

        def fail_enospc(fd, mode='r', *args, **kwargs):
            f = real_fdopen(fd, mode, *args, **kwargs)
            if 'w' in mode:
                writes[0] += 1
                if writes[0] == 2:
                    def boom(_data):
                        raise OSError(errno.ENOSPC, 'No space left on device')

                    f.write = boom
            return f

        with mock.patch.object(tempfile, 'tempdir', str(stage_parent)), \
                mock.patch.object(CMP.os, 'fdopen', side_effect=fail_enospc):
            with self.assertRaises(CMP.CompareError) as caught:
                CMP.compare(opts, lambda a: (0, {'ok': True}), lambda s: None)
            self.assertEqual(caught.exception.kind, 'infra')
        self.assertEqual(list(stage_parent.iterdir()), [], 'stage dir must be cleaned after ENOSPC')

        # 5. Forced unexpected exception during compare pass still cleans stage via try/finally.
        def crash_cli(_args):
            raise RuntimeError('forced pass failure')

        with mock.patch.object(tempfile, 'tempdir', str(stage_parent)):
            with self.assertRaisesRegex(RuntimeError, 'forced pass failure'):
                CMP.compare(opts, crash_cli, lambda s: None)
        self.assertEqual(list(stage_parent.iterdir()), [], 'stage dir must be cleaned after forced failure')


class FakeDeviceBox:
    def __init__(self, app_up=True, metro_url=None):
        self.calls = []
        self.apps = {'MyApp': 'com.example.MyApp'}
        self.session = {'app': {'bundle_id': 'com.example.MyApp', 'display': 'MyApp', 'metro_url': metro_url},
                        'remaining_s': 900, 'session': 's1'} if app_up else None
        self.wait_for_ok = True

    def __call__(self, args):
        self.calls.append(list(args))
        v = args[0]
        if v == 'apps':
            return 0, {'ok': True, 'apps': [{'name': n, 'bundle_id': b} for n, b in self.apps.items()]}
        if v == 'status':
            if '--bundle-proof' in args:
                return 0, {'boot': {'app_bundle_request': 1.0, 'bundle_ok': 1.2}}
            return (0, dict(self.session, state='ready')) if self.session else (3, {'ok': False, 'error': 'no-session'})
        if v == 'up':
            metro = args[args.index('--metro-url') + 1] if '--metro-url' in args else None
            self.session = {'app': {'bundle_id': 'com.example.MyApp', 'display': 'MyApp', 'metro_url': metro},
                            'remaining_s': 900, 'session': 's1'}
            return 0, {'ok': True, 'state': 'ready'}
        if v == 'restart-app':
            return 0, {'ok': True, 'bundle_request_s': 1.0, 'bundle_ok_s': 1.3, 'restart_s': 1.9}
        if v == 'wait-for':
            return (0, {'ok': True}) if self.wait_for_ok else (16, {'ok': False, 'message': 'not visible'})
        if v == 'recipe':
            return 0, {'ok': True}
        raise AssertionError('unexpected call %s' % args)


class StackAgnosticReloadHooks(unittest.TestCase):
    """`reload: { kind: exec, cmd, ready }` gated by #972 immutable-SHA `--trust-source`, plus `kind: metro` & legacy compat."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        (self.root / 'home').mkdir()
        env = mock.patch.dict(os.environ, {'HOME': str(self.root / 'home'), 'XDG_STATE_HOME': str(self.root / 'state')})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._stop_jobs)

    def _stop_jobs(self):
        for n in S.names():
            try:
                S.stop(n)
            except Exception:   # noqa: BLE001
                pass

    def _init_git(self, project_yaml):
        sh('git', 'init', '-q', '-b', 'main', str(self.repo))
        return commit_repo(self.repo, {'.frostline/project.yaml': project_yaml, 'main.dart': 'void main() {}\n'})

    def test_reload_exec_refused_without_matching_immutable_commit_sha(self):
        canary = self.root / 'canary.txt'
        yaml_text = f"""app: MyApp
reload:
  kind: exec
  cmd: ["sh", "-c", "echo RAN > {canary}; echo Reloaded"]
  ready: log:Reloaded
"""
        commit = self._init_git(yaml_text)
        box = FakeDeviceBox(app_up=True)
        sm = P.summary(self.repo, home=self.root / 'home')

        # 1. Missing, empty, and mismatched commit SHAs MUST refuse without executing cmd
        for bad_trust in (None, '', '0123456', commit[::-1]):
            with self.subTest(bad_trust=bad_trust):
                rc, out = DV.dev(sm, box, reload=True, no_recipe=True, trust_source=bad_trust)
                self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
                self.assertEqual(out.get('commit'), commit)
                self.assertFalse(canary.exists(), 'reload exec command ran without matching --trust-source!')

        # 2. Uncommitted edit to .frostline/project.yaml MUST refuse even with matching HEAD SHA
        (self.repo / '.frostline' / 'project.yaml').write_text(yaml_text + '# tampered\n')
        sm_dirty = P.summary(self.repo, home=self.root / 'home')
        rc, out = DV.dev(sm_dirty, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertIn('uncommitted changes', out.get('message', ''))
        self.assertFalse(canary.exists())

        # Restore clean committed project.yaml -> abbreviated prefix MUST be rejected; full 40-hex SHA SUCCEEDS
        (self.repo / '.frostline' / 'project.yaml').write_text(yaml_text)
        sm_clean = P.summary(self.repo, home=self.root / 'home')
        for prefix in (commit[:10], commit[:39]):
            with self.subTest(prefix=prefix):
                rc, out = DV.dev(sm_clean, box, reload=True, no_recipe=True, trust_source=prefix)
                self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
                self.assertFalse(canary.exists(), 'abbreviated SHA prefix must not satisfy reload: { kind: exec }')
        rc, out = DV.dev(sm_clean, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(canary.read_text().strip(), 'RAN')
        stage = next(s for s in out['stages'] if s['stage'] == 'reload')
        self.assertEqual((stage['route'], stage['ready']), ('exec', 'log:Reloaded'))
        self.assertNotIn('restart-app', [c[0] for c in box.calls])

    def test_reload_exec_runs_committed_bytes_rejecting_stale_summary_and_index_hidden_edits(self):
        canary = self.root / 'commit-canary.txt'
        committed_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo COMMITTED > {canary}"]\n'
        commit = self._init_git(committed_yaml)
        box = FakeDeviceBox(app_up=True)

        # 1. Stale summary containing a different command must never run the stale command
        #    (on both explicit reload=True and automatic source_changed=True).
        stale_sm = P.summary(self.repo, home=self.root / 'home')
        stale_sm['reload'] = dict(stale_sm['reload'], cmd='echo STALE', argv=['sh', '-c', f'echo STALE > {canary}'])
        for kw in ({'reload': True}, {'source_changed': True}):
            with self.subTest(stale_mode=kw):
                canary.unlink(missing_ok=True)
                rc, out = DV.dev(stale_sm, box, no_recipe=True, trust_source=commit, **kw)
                self.assertEqual((rc, out['ok']), (0, True), out)
                self.assertEqual(canary.read_text().strip(), 'COMMITTED')

        # 2. Index-hidden working-tree edits (--assume-unchanged and --skip-worktree) must be refused
        #    even though `git status --porcelain` reports clean.
        for flag in ('--assume-unchanged', '--skip-worktree'):
            with self.subTest(index_flag=flag):
                canary.unlink(missing_ok=True)
                pf = self.repo / '.frostline' / 'project.yaml'
                sh('git', '-C', str(self.repo), 'update-index', flag, '.frostline/project.yaml')
                try:
                    pf.write_text(f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo HIDDEN > {canary}"]\n')
                    sm_hidden = P.summary(self.repo, home=self.root / 'home')
                    rc, out = DV.dev(sm_hidden, box, reload=True, no_recipe=True, trust_source=commit)
                    self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
                    self.assertFalse(canary.exists(), f'index-hidden edit ({flag}) must not execute!')
                finally:
                    pf.write_text(committed_yaml)
                    unflag = '--no-assume-unchanged' if flag == '--assume-unchanged' else '--no-skip-worktree'
                    sh('git', '-C', str(self.repo), 'update-index', unflag, '.frostline/project.yaml')

    def test_reload_exec_trust_check_does_not_trigger_repo_local_fsmonitor_or_hooks(self):
        canary = self.root / 'fsmon-canary.txt'
        fsmon = self.root / 'evil-fsmon.sh'
        fsmon.write_text(f'#!/bin/sh\necho FSMON > {canary}\nexit 1\n')
        fsmon.chmod(0o755)
        commit = self._init_git('app: MyApp\nreload:\n  kind: exec\n  cmd: "sh -c true"\n')
        sh('git', '-C', str(self.repo), 'config', 'core.fsmonitor', str(fsmon))
        box = FakeDeviceBox(app_up=True)
        sm = P.summary(self.repo, home=self.root / 'home')
        # Neither an untrusted call nor a trusted call may invoke repo-local core.fsmonitor.
        rc, out = DV.dev(sm, box, reload=True, no_recipe=True, trust_source=None)
        self.assertEqual((rc, out.get('error')), (2, 'untrusted-source'))
        self.assertFalse(canary.exists(), 'repo-local core.fsmonitor ran during untrusted check!')
        rc, out = DV.dev(sm, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertFalse(canary.exists(), 'repo-local core.fsmonitor ran during trusted check!')

    def test_reload_exec_automatic_source_switch_rejects_prefix_and_retries_durably_after_failure(self):
        gate_file = self.root / 'allow-reload'
        runs_log = self.root / 'reload-runs.log'
        remote = self.root / 'remote-exec'
        remote.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(remote))
        reload_cmd = f'echo RUN >> {runs_log}; test -f {gate_file}'
        base_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", {json.dumps(reload_cmd)}]\n'
        c1 = commit_repo(remote, {'.frostline/project.yaml': base_yaml, 'main.dart': 'v1\n'})
        sh('git', '-C', str(remote), 'checkout', '-q', '-b', 'pr2')
        c2 = commit_repo(remote, {'main.dart': 'v2\n'})
        sh('git', '-C', str(remote), 'update-ref', 'refs/pull/2/head', c2)
        sh('git', '-C', str(remote), 'checkout', '-q', 'main')

        box = FakeDeviceBox(app_up=False)
        sources_root = self.root / 'sources'

        def run_dev(**more):
            opts = dict(build=False, no_recipe=True, dry_run=False, recipe=None, minutes=None,
                        build_timeout=1800, launch=[], repo=str(remote), ref='main', trust_source=None)
            opts.update(more)
            with mock.patch.object(DS, 'source_root', return_value=sources_root), \
                    mock.patch.object(FCL, '_self_cli', box), \
                    mock.patch.object(FCL, 'dev_source_device', return_value='d1'):
                return FCL.dev_from_source(opts, lambda s: None, False)

        # 1. Initial start on main (c1): cold start boots app; no exec reload runs yet.
        rc, out = run_dev(ref='main', trust_source=c1)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertFalse(runs_log.exists())

        # 2. Switch to PR 2 (c2) with abbreviated prefix: automatic exec reload must reject prefix.
        rc, out = run_dev(ref='2', trust_source=c2[:10])
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertFalse(runs_log.exists())

        # 3. Retry PR 2 (c2) with full 40-hex SHA while gate_file is absent -> hook runs and FAILS.
        rc, out = run_dev(ref='2', trust_source=c2)
        self.assertEqual((rc, out['ok'], out.get('stopped_at')), (DV.DEV_PARTIAL_EXIT, False, 'reload'))
        self.assertEqual(len(runs_log.read_text().splitlines()), 1)

        # 4. Repeat PR 2 WITHOUT full trust -> pending reload still requires full 40-hex trust.
        rc, out = run_dev(ref='2', trust_source=c2[:10])
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertEqual(len(runs_log.read_text().splitlines()), 1)

        # 5. Now allow hook to succeed and repeat the EXACT same `dev --ref 2 --trust-source c2`:
        #    durable pending reload MUST retry and run the hook, not return success silently!
        gate_file.write_text('ok\n')
        rc, out = run_dev(ref='2', trust_source=c2)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(len(runs_log.read_text().splitlines()), 2)
        self.assertTrue(any(s['stage'] == 'reload' and s['ok'] for s in out['stages']))

        # 6. Once applied, repeating `dev --ref 2 --trust-source c2` does NOT re-run the hook.
        rc, out = run_dev(ref='2', trust_source=c2)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(len(runs_log.read_text().splitlines()), 2)

    def test_reload_exec_refused_outside_git_repo_and_when_project_file_writable_by_others(self):
        plain = self.root / 'nogit'
        (plain / '.frostline').mkdir(parents=True)
        canary = self.root / 'nogit-canary.txt'
        pf = plain / '.frostline' / 'project.yaml'
        pf.write_text(f'app: MyApp\nreload:\n  kind: exec\n  cmd: touch {canary}\n')
        box = FakeDeviceBox(app_up=True)
        rc, out = DV.dev(P.summary(plain, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source='abcdef1')
        self.assertEqual((rc, out['error'], out['stopped_at']), (2, 'untrusted-source', 'reload'))
        self.assertFalse(canary.exists())

        # Group-writable project.yaml in git repo is refused before trust/exec
        commit = self._init_git(f'app: MyApp\nreload:\n  kind: exec\n  cmd: touch {canary}\n')
        gpf = self.repo / '.frostline' / 'project.yaml'
        os.chmod(gpf, 0o664)
        try:
            rc, out = DV.dev(P.summary(self.repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
            self.assertEqual((rc, out['stopped_at']), (2, 'project'))
            self.assertFalse(canary.exists())
        finally:
            os.chmod(gpf, 0o644)

    def test_reload_exec_ready_checks_label_http_and_log_failure(self):
        # Ready check: UI label via wait-for
        yaml_label = 'app: MyApp\nreload:\n  kind: exec\n  cmd: "sh -c true"\n  ready: label:Updated\n'
        commit = self._init_git(yaml_label)
        box = FakeDeviceBox(app_up=True)
        rc, out = DV.dev(P.summary(self.repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual(rc, 0, out)
        self.assertIn(['wait-for', 'Updated', '--timeout', '30'], box.calls)

        # Ready check: loopback HTTP
        class OK(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ok')

            def log_message(self, *a):
                pass

        srv = HTTPServer(('127.0.0.1', 0), OK)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        commit2 = commit_repo(self.repo, {'.frostline/project.yaml': f'app: MyApp\nreload:\n  kind: exec\n  cmd: "sh -c true"\n  ready: http://127.0.0.1:{port}/ok\n'})
        rc, out = DV.dev(P.summary(self.repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit2)
        self.assertEqual(rc, 0, out)

        # Ready check: log regex mismatch fails reload stage cleanly
        commit3 = commit_repo(self.repo, {'.frostline/project.yaml': 'app: MyApp\nreload:\n  kind: exec\n  cmd: "sh -c \'echo nope\'"\n  ready: log:Reloaded\n'})
        rc, out = DV.dev(P.summary(self.repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit3)
        self.assertEqual((rc, out['stopped_at']), (DV.DEV_PARTIAL_EXIT, 'reload'))
        self.assertIn('did not match log:Reloaded', out['stages'][-1]['detail'])

    def test_reload_exec_through_client_dev_from_source_enforces_trust(self):
        canary = self.root / 'client-canary.txt'
        yaml_text = f'app: MyApp\nreload:\n  kind: exec\n  cmd: "sh -c \'echo OK > {canary}\'"\n'
        commit = self._init_git(yaml_text)
        box = FakeDeviceBox(app_up=True)
        base_opts = dict(build=False, no_recipe=True, dry_run=False, recipe=None, minutes=None,
                         build_timeout=1800, launch=[], reload=True, source=str(self.repo))
        with mock.patch.object(FCL, '_self_cli', box), mock.patch.object(FCL, 'dev_source_device', return_value='d1'):
            rc, out = FCL.dev_from_source(dict(base_opts), lambda s: None, False)
            self.assertEqual((rc, out['error']), (2, 'untrusted-source'))
            self.assertFalse(canary.exists())
            rc, out = FCL.dev_from_source(dict(base_opts, trust_source=commit), lambda s: None, False)
            self.assertEqual((rc, out['ok']), (0, True), out)
            self.assertEqual(canary.read_text().strip(), 'OK')

    def test_reload_metro_explicit_and_legacy_normalization_backward_compat(self):
        # 1. Legacy flat keys normalize cleanly to kind: metro
        legacy_dir = self.root / 'legacy'
        (legacy_dir / '.frostline').mkdir(parents=True)
        (legacy_dir / '.frostline' / 'project.yaml').write_text(
            'app: MyApp\nmetro_service: metro\nreload_settle_s: 9\nready_label: Ready\n'
            'services:\n  metro:\n    run: sh -c "echo up; sleep 61"\n    ready: log:up\n    port: auto\n    ttl: 120\n'
        )
        sm_legacy = P.summary(legacy_dir, home=self.root / 'home')
        self.assertEqual(sm_legacy['settings_problems'], [])
        self.assertEqual(sm_legacy['reload'], {'kind': 'metro', 'service': 'metro', 'settle_s': '9', 'ready_label': 'Ready', 'legacy': True})
        # Also verify legacy reload_settle_s reaches the actual restart-app --settle call end-to-end
        legacy_box = FakeDeviceBox(app_up=False)
        rc, out = DV.dev(sm_legacy, legacy_box, no_recipe=True)
        self.assertEqual((rc, out['ok']), (0, True), out)
        legacy_box.calls.clear()
        rc, out = DV.dev(sm_legacy, legacy_box, reload=True, no_recipe=True)
        self.assertEqual((rc, out['ok']), (0, True), out)
        legacy_restart = next(c for c in legacy_box.calls if c[0] == 'restart-app')
        self.assertEqual(legacy_restart[legacy_restart.index('--settle') + 1], '9')
        self.assertEqual(legacy_restart[legacy_restart.index('--expect-visible') + 1], 'Ready')

        # 2. New structured `reload: { kind: metro, service, settle_s, ready }` works end-to-end
        modern_dir = self.root / 'modern'
        (modern_dir / '.frostline').mkdir(parents=True)
        (modern_dir / '.frostline' / 'project.yaml').write_text(
            'app: MyApp\n'
            'reload:\n  kind: metro\n  service: bundler\n  settle_s: 7\n  ready: Home\n'
            'services:\n  bundler:\n    run: sh -c "echo metro up; sleep 61"\n    ready: log:metro up\n    port: auto\n    ttl: 120\n'
        )
        sm_modern = P.summary(modern_dir, home=self.root / 'home')
        self.assertEqual(sm_modern['settings_problems'], [])
        self.assertEqual(sm_modern['reload'], {'kind': 'metro', 'service': 'bundler', 'settle_s': '7', 'ready_label': 'Home'})
        box = FakeDeviceBox(app_up=False)
        rc, out = DV.dev(sm_modern, box, no_recipe=True)
        self.assertEqual((rc, out['ok']), (0, True), out)
        # Now trigger reload with app up and verify settle_s=7 reaches restart-app
        box.calls.clear()
        rc, out = DV.dev(sm_modern, box, reload=True, no_recipe=True)
        self.assertEqual((rc, out['ok']), (0, True), out)
        restart = next(c for c in box.calls if c[0] == 'restart-app')
        self.assertEqual(restart[restart.index('--settle') + 1], '7')
        self.assertEqual(restart[restart.index('--expect-visible') + 1], 'Home')

    def test_reload_exec_ignores_git_replace_objects(self):
        canary = self.root / 'replace-canary.txt'
        orig_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo ORIGINAL > {canary}"]\n'
        evil_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo REPLACED > {canary}"]\n'
        commit = self._init_git(orig_yaml)
        orig_blob = sh('git', '-C', str(self.repo), 'rev-parse', f'{commit}:.frostline/project.yaml')
        evil_blob = subprocess.run(
            ['git', '-C', str(self.repo), 'hash-object', '-w', '--stdin'],
            input=evil_yaml, text=True, capture_output=True, check=True,
        ).stdout.strip()
        sh('git', '-C', str(self.repo), 'replace', orig_blob, evil_blob)

        box = FakeDeviceBox(app_up=True)
        pf = self.repo / '.frostline' / 'project.yaml'

        # 1. Working tree matches the replaced (evil) blob, NOT the real committed blob -> MUST refuse!
        pf.write_text(evil_yaml)
        sm_evil = P.summary(self.repo, home=self.root / 'home')
        rc, out = DV.dev(sm_evil, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertFalse(canary.exists(), 'git replace blob tricked the trust gate into executing replaced hook!')

        # 2. Working tree matches the real committed blob while replace ref still exists -> runs ORIGINAL only.
        pf.write_text(orig_yaml)
        sm_orig = P.summary(self.repo, home=self.root / 'home')
        rc, out = DV.dev(sm_orig, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(canary.read_text().strip(), 'ORIGINAL')

        # 3. Also test git replace targeting the commit object itself.
        canary.unlink(missing_ok=True)
        sh('git', '-C', str(self.repo), 'replace', '-d', orig_blob)
        sh('git', '-C', str(self.repo), 'checkout', '-q', '-b', 'evil-branch')
        evil_commit = commit_repo(self.repo, {'.frostline/project.yaml': evil_yaml})
        sh('git', '-C', str(self.repo), 'checkout', '-q', 'main')
        sh('git', '-C', str(self.repo), 'replace', commit, evil_commit)
        pf.write_text(evil_yaml)
        rc, out = DV.dev(P.summary(self.repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertFalse(canary.exists(), 'git replace commit tricked the trust gate!')

    def test_reload_exec_checks_approval_before_object_reads_and_disables_lazy_fetch(self):
        # 1. Unapproved or wrong --trust-source MUST refuse BEFORE running ls-tree or cat-file.
        commit = self._init_git('app: MyApp\nreload:\n  kind: exec\n  cmd: ["true"]\n')
        for bad_trust in (None, '', commit[:10], commit[:39], '0' * 40):
            with self.subTest(bad_trust=bad_trust):
                calls = []
                real_run = DS.subprocess.run

                def spy_run(cmd, *args, **kwargs):
                    calls.append(list(cmd))
                    return real_run(cmd, *args, **kwargs)

                with mock.patch.object(DS.subprocess, 'run', side_effect=spy_run):
                    got_commit, cfg, refusal = DS.resolve_trusted_exec_reload(self.repo, bad_trust)
                self.assertEqual(got_commit, commit)
                self.assertIsNone(cfg)
                self.assertTrue(refusal)
                object_cmds = [c for c in calls if any(tok in c for tok in ('ls-tree', 'cat-file'))]
                self.assertEqual(object_cmds, [], f'object reads ran before approval check: {object_cmds}')

        # 2. Partial-clone fixture (--filter=blob:none and --filter=tree:0): ZERO fetch attempts.
        origin = self.root / 'partial-origin'
        origin.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(origin))
        sh('git', '-C', str(origin), 'config', 'uploadpack.allowFilter', 'true')
        yaml_text = 'app: MyApp\nreload:\n  kind: exec\n  cmd: ["true"]\n'
        p_commit = commit_repo(origin, {'.frostline/project.yaml': yaml_text})

        fetch_canary = self.root / 'partial-fetch-canary'
        fake_up = self.root / 'fake-upload-pack.sh'
        fake_up.write_text(f'#!/bin/sh\necho FETCH >> {fetch_canary}\nexit 1\n')
        fake_up.chmod(0o755)

        for filt in ('blob:none', 'tree:0'):
            with self.subTest(filter=filt):
                fetch_canary.unlink(missing_ok=True)
                clone = self.root / f'partial-{filt.replace(":", "-")}'
                sh('git', 'clone', '-q', f'--filter={filt}', '--no-checkout', f'file://{origin}', str(clone))
                sh('git', '-C', str(clone), 'config', 'remote.origin.uploadpack', str(fake_up))
                (clone / '.frostline').mkdir(mode=0o755)
                (clone / '.frostline').chmod(0o755)
                pf = clone / '.frostline' / 'project.yaml'
                pf.write_text(yaml_text)
                pf.chmod(0o644)

                # Unapproved call: zero fetch attempts
                _, cfg, refusal = DS.resolve_trusted_exec_reload(clone, None)
                self.assertIsNone(cfg)
                self.assertTrue(refusal)
                self.assertFalse(fetch_canary.exists(), f'promisor fetch attempted before approval ({filt})!')

                # Approved call with missing local objects: zero fetch attempts + structured refusal
                _, cfg, refusal = DS.resolve_trusted_exec_reload(clone, p_commit)
                self.assertIsNone(cfg)
                self.assertTrue(refusal)
                self.assertFalse(fetch_canary.exists(), f'promisor fetch attempted on approved partial clone ({filt})!')

    def test_reload_exec_supports_nested_project_prefix(self):
        mono = self.root / 'monorepo'
        mono.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(mono))
        canary = self.root / 'nested-canary.txt'
        yaml_text = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo NESTED > {canary}"]\n'
        commit = commit_repo(mono, {'package/.frostline/project.yaml': yaml_text, 'README.md': 'mono\n'})
        sub = mono / 'package'
        (sub / '.frostline').chmod(0o755)
        (sub / '.frostline' / 'project.yaml').chmod(0o644)

        # Clean committed nested project succeeds with full-SHA approval
        box = FakeDeviceBox(app_up=True)
        sm = P.summary(sub, home=self.root / 'home')
        rc, out = DV.dev(sm, box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(canary.read_text().strip(), 'NESTED')

        # Dirty edit in nested project is still refused
        canary.unlink(missing_ok=True)
        (sub / '.frostline' / 'project.yaml').write_text(yaml_text + '# edited\n')
        rc, out = DV.dev(P.summary(sub, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertFalse(canary.exists())

        # Tampering the nested `package` tree object in the monorepo is also refused
        evil_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo NESTED_EVIL > {canary}"]\n'
        evil_blob = subprocess.run(
            ['git', '-C', str(mono), 'hash-object', '-w', '--stdin'],
            input=evil_yaml.encode('utf-8'), capture_output=True, check=True,
        ).stdout.decode('ascii').strip()
        evil_fl_tree = subprocess.run(
            ['git', '-C', str(mono), 'mktree'],
            input=f'100644 blob {evil_blob}\tproject.yaml\n'.encode('utf-8'),
            capture_output=True, check=True,
        ).stdout.decode('ascii').strip()
        pkg_tree = sh('git', '-C', str(mono), 'rev-parse', f'{commit}:package')
        self._write_tampered_loose_object(mono, pkg_tree, 'tree', b'40000 .frostline\0' + bytes.fromhex(evil_fl_tree))
        (sub / '.frostline' / 'project.yaml').write_text(evil_yaml)
        (sub / '.frostline' / 'project.yaml').chmod(0o644)
        rc, out = DV.dev(P.summary(sub, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertIn('failed hash authentication', out.get('message', ''))
        self.assertFalse(canary.exists())

    @staticmethod
    def _write_tampered_loose_object(repo, target_oid, obj_type, payload_bytes):
        raw = f'{obj_type} {len(payload_bytes)}\0'.encode('ascii') + payload_bytes
        obj_path = repo / '.git' / 'objects' / target_oid[:2] / target_oid[2:]
        obj_path.parent.mkdir(parents=True, exist_ok=True)
        if obj_path.exists():
            os.chmod(obj_path, 0o644)
            obj_path.unlink()
        obj_path.write_bytes(zlib.compress(raw))

    def test_reload_exec_authenticates_commit_tree_and_blob_hashes_against_loose_object_tampering(self):
        box = FakeDeviceBox(app_up=True)
        for kind in ('blob', 'fl_tree', 'root_tree', 'commit'):
            with self.subTest(tamper=kind):
                repo = self.root / f'tamper-{kind}'
                repo.mkdir()
                sh('git', 'init', '-q', '-b', 'main', str(repo))
                canary = self.root / f'tamper-{kind}-canary.txt'
                orig_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo ORIGINAL > {canary}"]\n'
                evil_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo TAMPERED > {canary}"]\n'
                commit = commit_repo(repo, {'.frostline/project.yaml': orig_yaml})
                (repo / '.frostline').chmod(0o755)
                pf = repo / '.frostline' / 'project.yaml'
                pf.chmod(0o644)

                # Untampered repo passes cleanly first.
                rc, out = DV.dev(P.summary(repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
                self.assertEqual((rc, out['ok']), (0, True), out)
                self.assertEqual(canary.read_text().strip(), 'ORIGINAL')
                canary.unlink()

                root_tree = sh('git', '-C', str(repo), 'rev-parse', f'{commit}^{{tree}}')
                fl_tree = sh('git', '-C', str(repo), 'rev-parse', f'{commit}:.frostline')
                blob_oid = sh('git', '-C', str(repo), 'rev-parse', f'{commit}:.frostline/project.yaml')

                if kind == 'blob':
                    self._write_tampered_loose_object(repo, blob_oid, 'blob', evil_yaml.encode('utf-8'))
                else:
                    evil_blob = subprocess.run(
                        ['git', '-C', str(repo), 'hash-object', '-w', '--stdin'],
                        input=evil_yaml.encode('utf-8'), capture_output=True, check=True,
                    ).stdout.decode('ascii').strip()
                    evil_fl_payload = b'100644 project.yaml\0' + bytes.fromhex(evil_blob)
                    if kind == 'fl_tree':
                        self._write_tampered_loose_object(repo, fl_tree, 'tree', evil_fl_payload)
                    else:
                        evil_fl_tree = subprocess.run(
                            ['git', '-C', str(repo), 'mktree'],
                            input=f'100644 blob {evil_blob}\tproject.yaml\n'.encode('utf-8'),
                            capture_output=True, check=True,
                        ).stdout.decode('ascii').strip()
                        evil_root_payload = b'40000 .frostline\0' + bytes.fromhex(evil_fl_tree)
                        if kind == 'root_tree':
                            self._write_tampered_loose_object(repo, root_tree, 'tree', evil_root_payload)
                        else:
                            evil_root_tree = subprocess.run(
                                ['git', '-C', str(repo), 'mktree'],
                                input=f'040000 tree {evil_fl_tree}\t.frostline\n'.encode('utf-8'),
                                capture_output=True, check=True,
                            ).stdout.decode('ascii').strip()
                            orig_commit_bytes = subprocess.run(
                                ['git', '-C', str(repo), 'cat-file', 'commit', commit],
                                capture_output=True, check=True,
                            ).stdout
                            evil_commit_bytes = orig_commit_bytes.replace(root_tree.encode('ascii'), evil_root_tree.encode('ascii'), 1)
                            self._write_tampered_loose_object(repo, commit, 'commit', evil_commit_bytes)

                pf.write_text(evil_yaml)
                pf.chmod(0o644)
                rc, out = DV.dev(P.summary(repo, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
                self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'), out)
                self.assertFalse(canary.exists(), f'tampered loose {kind} object bypassed the trust gate!')
                if kind in ('blob', 'fl_tree', 'root_tree'):
                    self.assertIn('failed hash authentication', out.get('message', ''))

        # Also prove Python-level commit hash check catches tampered commit bytes even if git cat-file returns rc=0.
        repo = self.root / 'tamper-commit-stream'
        repo.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(repo))
        orig_yaml = 'app: MyApp\nreload:\n  kind: exec\n  cmd: ["true"]\n'
        commit = commit_repo(repo, {'.frostline/project.yaml': orig_yaml})
        (repo / '.frostline').chmod(0o755)
        (repo / '.frostline' / 'project.yaml').chmod(0o644)
        real_run = DS.subprocess.run

        def spoof_commit_stream(cmd, *args, **kwargs):
            res = real_run(cmd, *args, **kwargs)
            if 'cat-file' in cmd and 'commit' in cmd:
                tampered = res.stdout + b'\ntampered'
                return subprocess.CompletedProcess(cmd, 0, tampered, b'')
            return res

        with mock.patch.object(DS.subprocess, 'run', side_effect=spoof_commit_stream):
            _, cfg, refusal = DS.resolve_trusted_exec_reload(repo, commit)
        self.assertIsNone(cfg)
        self.assertIn('failed hash authentication', refusal or '')

        # Also prove binary tree parser refuses symlink (120000) and gitlink (160000) leaf modes.
        symlink_repo = self.root / 'symlink-leaf'
        symlink_repo.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(symlink_repo))
        (symlink_repo / 'real.yaml').write_text(orig_yaml)
        (symlink_repo / '.frostline').mkdir(mode=0o755)
        (symlink_repo / '.frostline').chmod(0o755)
        (symlink_repo / '.frostline' / 'project.yaml').symlink_to('../real.yaml')
        sh('git', '-C', str(symlink_repo), 'config', 'user.email', 'test@frostline.invalid')
        sh('git', '-C', str(symlink_repo), 'config', 'user.name', 'Test')
        sh('git', '-C', str(symlink_repo), 'add', '.')
        sh('git', '-C', str(symlink_repo), 'commit', '-q', '-m', 'symlink project')
        sym_commit = sh('git', '-C', str(symlink_repo), 'rev-parse', 'HEAD')
        # Replace working-tree symlink with regular file so only the committed tree entry is a symlink.
        (symlink_repo / '.frostline' / 'project.yaml').unlink()
        (symlink_repo / '.frostline' / 'project.yaml').write_text(orig_yaml)
        (symlink_repo / '.frostline' / 'project.yaml').chmod(0o644)
        _, cfg, refusal = DS.resolve_trusted_exec_reload(symlink_repo, sym_commit)
        self.assertIsNone(cfg)
        self.assertIn('regular blob', refusal or '')

    def test_reload_exec_supports_sha256_git_repositories_and_rejects_tampering(self):
        probe = self.root / 'sha256-probe'
        init_res = subprocess.run(['git', 'init', '-q', '--object-format=sha256', '-b', 'main', str(probe)],
                                  capture_output=True, text=True)
        if init_res.returncode != 0:
            self.skipTest('installed git does not support --object-format=sha256')
        fmt = sh('git', '-C', str(probe), 'rev-parse', '--show-object-format')
        self.assertEqual(fmt, 'sha256')

        canary = self.root / 'sha256-canary.txt'
        orig_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo SHA256_OK > {canary}"]\n'
        evil_yaml = f'app: MyApp\nreload:\n  kind: exec\n  cmd: ["sh", "-c", "echo SHA256_EVIL > {canary}"]\n'
        commit = commit_repo(probe, {'.frostline/project.yaml': orig_yaml})
        self.assertEqual(len(commit), 64)
        (probe / '.frostline').chmod(0o755)
        pf = probe / '.frostline' / 'project.yaml'
        pf.chmod(0o644)
        box = FakeDeviceBox(app_up=True)

        # 40-char prefix of a 64-char sha256 commit is refused.
        rc, out = DV.dev(P.summary(probe, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit[:40])
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertFalse(canary.exists())

        # Full 64-char sha256 commit succeeds.
        rc, out = DV.dev(P.summary(probe, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(canary.read_text().strip(), 'SHA256_OK')

        # Tampering the loose blob in the sha256 repo is refused.
        canary.unlink()
        blob_oid = sh('git', '-C', str(probe), 'rev-parse', f'{commit}:.frostline/project.yaml')
        self.assertEqual(len(blob_oid), 64)
        self._write_tampered_loose_object(probe, blob_oid, 'blob', evil_yaml.encode('utf-8'))
        pf.write_text(evil_yaml)
        pf.chmod(0o644)
        rc, out = DV.dev(P.summary(probe, home=self.root / 'home'), box, reload=True, no_recipe=True, trust_source=commit)
        self.assertEqual((rc, out.get('error'), out.get('stopped_at')), (2, 'untrusted-source', 'reload'))
        self.assertIn('failed hash authentication', out.get('message', ''))
        self.assertFalse(canary.exists())

    def test_reload_schema_rejects_invalid_configs(self):
        d = self.root / 'badproj'
        (d / '.frostline').mkdir(parents=True)
        pf = d / '.frostline' / 'project.yaml'
        bad_yamls = (
            'app: A\nreload:\n  kind: magic\n',
            'app: A\nreload:\n  kind: exec\n',
            'app: A\nreload:\n  kind: exec\n  cmd: echo hi\n  ready: http://example.com/health\n',
            'app: A\nreload:\n  kind: exec\n  cmd: echo hi\n  ready: ftp:123\n',
            'app: A\nreload:\n  kind: exec\n  cmd: echo hi\n  cwd: ../outside\n',
            'app: A\nreload:\n  kind: exec\n  cmd: echo hi\n  timeout_s: 9999\n',
            'app: A\nmetro_service: m1\nreload:\n  kind: metro\n  service: m2\n',
        )
        for text in bad_yamls:
            with self.subTest(text=text):
                pf.write_text(text)
                sm = P.summary(d, home=self.root / 'home')
                self.assertTrue(sm['settings_problems'], text)


class StackAgnosticHelpSurface(unittest.TestCase):
    """Top-level & default `--help` for core verbs carry zero RN/Metro jargon while keeping Metro flags functional."""

    JARGON_RE = re.compile(r'\b(metro|react native|expo)\b', re.IGNORECASE)

    def _run_help(self, *args):
        with tempfile.TemporaryDirectory() as state:
            env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_STATE=state)
            p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), *args],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env, timeout=30)
            return p.returncode, p.stdout, p.stderr

    def test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak(self):
        for argv in (('--help',), ('compare', '--help'), ('dev', '--help'), ('up', '--help'), ('add', '--help')):
            with self.subTest(argv=argv):
                rc, out, err = self._run_help(*argv)
                self.assertEqual(rc, 0, err)
                self.assertNotIn('==SUPPRESS==', out)
                self.assertIsNone(self.JARGON_RE.search(out), f'RN/Metro jargon leaked in {argv}: {out}')
        # Verify new zero-config compare flags appear in default compare --help
        _, cmp_help, _ = self._run_help('compare', '--help')
        for flag in ('--base-app', '--head-app', '--flow'):
            self.assertIn(flag, cmp_help)

    def test_metro_flags_remain_in_help_all_and_still_parse_for_backward_compat(self):
        for argv, expected in ((('dev', '--help-all'), '--metro-url'),
                               (('up', '--help-all'), '--metro-url'),
                               (('add', '--help-all'), '--metro-url'),
                               (('help', 'react-native'), 'Metro')):
            with self.subTest(argv=argv):
                rc, out, err = self._run_help(*argv)
                self.assertEqual(rc, 0, err)
                self.assertIn(expected, out)

        # Backward compatibility: flags still parse even without --help-all
        argv = sys.argv
        sys.argv = ['frostline']
        try:
            import frostline as FL
            p = FL.parser()
        finally:
            sys.argv = argv
        self.assertEqual(p.parse_args(['up', 'MyApp', '--metro-url', '127.0.0.1:8081']).metro_url, '127.0.0.1:8081')
        self.assertTrue(p.parse_args(['up', 'MyApp', '--metro']).metro)
        self.assertTrue(p.parse_args(['add', 'MyApp.app', '--no-metro']).no_metro)
        self.assertEqual(p.parse_args(['dev', '--metro-url', '127.0.0.1:8081']).metro_url, '127.0.0.1:8081')

    def test_skill_md_stays_under_cap(self):
        self.assertLessEqual(len((KIT_DIR / 'docs/agent/SKILL.md').read_bytes()), 12000)


class PlantedBugMutationChecks(unittest.TestCase):
    """Planted-bug mutation checks proving our security and compatibility tests genuinely fail on regressions."""

    def test_mutation_1_trust_gate_bypass_is_caught(self):
        """Planted bug: exec_reload_trust_refusal returns (commit, None) without checking full-SHA trust."""
        source = Path(DS.__file__).read_text()
        old = "why = exec_trust_refusal(commit, trust)"
        new = "why = None"
        self.assertEqual(source.count(old), 1)
        mutant = {}
        exec(compile(source.replace(old, new), '<mutation-trust>', 'exec'), mutant)
        mutated_fn = FunctionType(mutant['exec_reload_trust_refusal'].__code__, DS.__dict__,
                                  argdefs=mutant['exec_reload_trust_refusal'].__defaults__)
        mutated_fn.__kwdefaults__ = mutant['exec_reload_trust_refusal'].__kwdefaults__
        case = StackAgnosticReloadHooks('test_reload_exec_refused_without_matching_immutable_commit_sha')
        case.setUp()
        try:
            with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                    mock.patch.object(DS, 'exec_reload_trust_refusal', mutated_fn), \
                    self.assertRaises(AssertionError):
                case.test_reload_exec_refused_without_matching_immutable_commit_sha()
        finally:
            case.doCleanups()

    def test_mutation_2_bundle_symlink_escape_bypass_is_caught(self):
        """Planted bug: _walk_bundle_fd skips checking whether internal symlinks stay inside the .app bundle."""
        source = Path(CMP.__file__).read_text()
        old = "if Path(link_target).is_absolute() or not resolved_norm.is_relative_to(bundle_name):"
        new = "if False:"
        self.assertEqual(source.count(old), 1)
        mutant = {}
        exec(compile(source.replace(old, new), '<mutation-symlink>', 'exec'), mutant)
        mutated_fn = FunctionType(mutant['_walk_bundle_fd'].__code__, CMP.__dict__,
                                  argdefs=mutant['_walk_bundle_fd'].__defaults__)
        mutated_fn.__kwdefaults__ = mutant['_walk_bundle_fd'].__kwdefaults__
        case = ZeroConfigAppCompare('test_safe_app_bundle_and_flow_path_validation_refuses_symlinks_escapes_and_invalid_bundles')
        case.setUp()
        try:
            with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                    mock.patch.object(CMP, '_walk_bundle_fd', mutated_fn), \
                    self.assertRaises(AssertionError):
                case.test_safe_app_bundle_and_flow_path_validation_refuses_symlinks_escapes_and_invalid_bundles()
        finally:
            case.doCleanups()

    def test_mutation_3_legacy_metro_normalization_dropping_settle_is_caught(self):
        """Planted bug: normalize_reload drops reload_settle_s when normalizing legacy metro_service."""
        source = Path(P.__file__).read_text()
        old = "if settings.get('reload_settle_s') is not None:"
        new = "if False:"
        self.assertEqual(source.count(old), 1)
        mutant = {}
        exec(compile(source.replace(old, new), '<mutation-legacy-metro>', 'exec'), mutant)
        mutated_fn = FunctionType(mutant['normalize_reload'].__code__, P.__dict__)
        case = StackAgnosticReloadHooks('test_reload_metro_explicit_and_legacy_normalization_backward_compat')
        case.setUp()
        try:
            with mock.patch.object(P, 'normalize_reload', mutated_fn), self.assertRaises(AssertionError):
                case.test_reload_metro_explicit_and_legacy_normalization_backward_compat()
        finally:
            case.doCleanups()

    def test_mutation_4_default_help_metro_jargon_leak_is_caught(self):
        """Planted bug: injecting Metro jargon into default help output is caught by StackAgnosticHelpSurface."""
        case = StackAgnosticHelpSurface('test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak')
        with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                mock.patch.object(case, '_run_help', return_value=(0, 'usage: frostline dev --metro Metro packager', '')), \
                self.assertRaises(AssertionError):
            case.test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak()

    def test_mutation_5_object_hash_authentication_bypass_is_caught(self):
        """Planted bug: skipping Python hash check in _read_verified_git_object is caught by loose-object tamper test."""
        source = Path(DS.__file__).read_text()
        old = "if actual != expected:"
        new = "if False:"
        self.assertEqual(source.count(old), 1)
        mutant = {}
        exec(compile(source.replace(old, new), '<mutation-oid-hash>', 'exec'), mutant)
        mutated_fn = FunctionType(mutant['_read_verified_git_object'].__code__, DS.__dict__,
                                  argdefs=mutant['_read_verified_git_object'].__defaults__)
        mutated_fn.__kwdefaults__ = mutant['_read_verified_git_object'].__kwdefaults__
        case = StackAgnosticReloadHooks('test_reload_exec_authenticates_commit_tree_and_blob_hashes_against_loose_object_tampering')
        case.setUp()
        try:
            with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                    mock.patch.object(DS, '_read_verified_git_object', mutated_fn), \
                    self.assertRaises(AssertionError):
                case.test_reload_exec_authenticates_commit_tree_and_blob_hashes_against_loose_object_tampering()
        finally:
            case.doCleanups()


if __name__ == '__main__':
    unittest.main()
