"""Compare built apps and verify the framework-agnostic CLI help.

Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_extension_seam_stack_agnostic
"""
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import FunctionType
from unittest import mock

from _scratch import scratch_dir

TOOLS_DIR = Path(__file__).resolve().parents[1]
KIT_DIR = TOOLS_DIR.parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-seam2-'))
sys.dont_write_bytecode = True

import frostline_compare as CMP  # noqa: E402
import frostline_compare_images as IMG  # noqa: E402

W, H = 96, 160
_UMASK = []


def setUpModule():
    # Tests write project.yaml fixtures whose permission check refuses group/world-writable files under umask 002.
    # Refusal tests explicitly chmod their own fixtures.
    _UMASK.append(os.umask(0o022))


def tearDownModule():
    if _UMASK:
        os.umask(_UMASK.pop())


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
        fl_src = (TOOLS_DIR / 'frostline_core.py').read_text()
        relaunch_start = fl_src.index('def _relaunch_stage_locked(s, a):')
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


class StackAgnosticHelpSurface(unittest.TestCase):
    """Top-level & default `--help` for core verbs carry zero RN/Metro jargon while keeping Metro flags functional."""

    JARGON_RE = re.compile(r'\b(metro|react native|expo)\b', re.IGNORECASE)

    def _run_cli(self, *args):
        with tempfile.TemporaryDirectory() as state:
            env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_STATE=state)
            p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), *args],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env, timeout=30)
            return p.returncode, p.stdout, p.stderr

    def test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak(self):
        for argv in (('--help',), ('compare', '--help'), ('up', '--help'), ('add', '--help')):
            with self.subTest(argv=argv):
                rc, out, err = self._run_cli(*argv)
                self.assertEqual(rc, 0, err)
                self.assertNotIn('==SUPPRESS==', out)
                self.assertIsNone(self.JARGON_RE.search(out), f'RN/Metro jargon leaked in {argv}: {out}')
        # Verify new zero-config compare flags appear in default compare --help
        _, cmp_help, _ = self._run_cli('compare', '--help')
        for flag in ('--base-app', '--head-app', '--flow'):
            self.assertIn(flag, cmp_help)

    def test_generated_help_is_framework_agnostic(self) -> None:
        rc, out, err = self._run_cli('help', '--json')
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)['verbs'])
        self.assertIsNone(self.JARGON_RE.search(out))

    def test_forward_usage_error_is_framework_agnostic(self) -> None:
        rc, out, err = self._run_cli('forward', 'agent', '--json')
        self.assertEqual(rc, 2, err)
        error = json.loads(out)
        self.assertEqual(error['error'], 'usage')
        self.assertIn('frostline --device NAME forward 8081', error['next'])
        self.assertIsNone(self.JARGON_RE.search(out))

    def test_first_hour_is_framework_agnostic(self) -> None:
        for args in ((), ('--json',)):
            with self.subTest(args=args):
                rc, out, err = self._run_cli('help', 'first-hour', *args)
                self.assertEqual(rc, 0, err)
                self.assertIsNone(self.JARGON_RE.search(out), out)

    def test_packager_flags_and_the_reload_verb_are_gone_from_core(self):
        argv = sys.argv
        sys.argv = ['frostline']
        try:
            import frostline_core as FL
            p = FL.parser()
        finally:
            sys.argv = argv
        for words in (['up', 'MyApp', '--metro-url', '127.0.0.1:8081'], ['up', 'MyApp', '--metro'], ['restart-app']):
            with self.subTest(words=words), mock.patch('sys.stderr'), self.assertRaises(SystemExit):
                p.parse_args(words)
        rc, out, err = self._run_cli('dev', '--metro-url', '127.0.0.1:8081')
        self.assertEqual(rc, 2, err)

    def test_add_refuses_retired_packager_options(self) -> None:
        rc, out, err = self._run_cli('add', 'MyApp.app', '--metro-url', '127.0.0.1:8081')
        self.assertEqual(rc, 2, err)
        self.assertEqual(json.loads(out)['error'], 'usage')

    def test_skill_md_stays_under_cap(self):
        self.assertLessEqual(len((KIT_DIR / 'docs/agent/SKILL.md').read_bytes()), 12000)


class PlantedBugMutationChecks(unittest.TestCase):
    """Planted-bug mutation checks proving our security and compatibility tests genuinely fail on regressions."""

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

    def test_mutation_4_default_help_metro_jargon_leak_is_caught(self):
        """Planted bug: injecting Metro jargon into default help output is caught by StackAgnosticHelpSurface."""
        case = StackAgnosticHelpSurface('test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak')
        with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                mock.patch.object(case, '_run_cli', return_value=(0, 'usage: frostline dev --metro Metro packager', '')), \
                self.assertRaises(AssertionError):
            case.test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak()

if __name__ == '__main__':
    unittest.main()
