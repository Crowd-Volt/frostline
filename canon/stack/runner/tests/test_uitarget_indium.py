"""lab 2 t70 (pre-integration review 4.36, #452): C180's rule for the Indium Metal layer in a UI test's app under test, as a table
(launch.py uitarget_indium_decision), plus flutter_metal_auto on fake target bundles for the branches that need no host
libraries. Host-only; nothing is launched."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)

ON = {'need': True, 'on': True, 'why': 'imports MTLCreateSystemDefaultDevice', 'warm': []}
NO_METAL = {'need': False, 'on': False, 'why': 'no Metal device use'}
NO_LAYER = {'need': True, 'on': False, 'why': 'this kit does not provision the Indium Metal layer'}
TARGET = {'mode': 'ui', 'ui_target': {'path': '/apps/Target.app'}}


def rule_for(target_rule):
    calls = []

    def auto(app_directory, recipe, app=None):
        calls.append((app_directory, str(app)))
        return target_rule
    return auto, calls


class UITargetIndiumDecision(unittest.TestCase):
    # name, xct, tokens, env, the target's own rule, want on, want the rule consulted
    TABLE = [
        ('target-only Metal', TARGET, set(), {}, ON, True, True),
        # host-only: the XCTRunner host links Metal, the target does not. The host rule is launch's indiummetal check and is
        # not consulted here: only the target's images decide.
        ('host-only Metal', TARGET, set(), {}, NO_METAL, False, True),
        ('both', TARGET, set(), {}, ON, True, True),
        ('neither', TARGET, set(), {}, NO_METAL, False, True),
        ('forced (indiummetal)', TARGET, {'indiummetal'}, {}, NO_METAL, True, True),
        ('missing layer', TARGET, set(), {}, NO_LAYER, False, True),
        ('missing layer, forced (run.py refuses)', TARGET, {'indiummetal'}, {}, NO_LAYER, True, True),
        ('off: noindiummetal', TARGET, {'noindiummetal'}, {}, ON, False, False),
        ('off: FROSTLINE_UITEST_INDIUM=0', TARGET, set(), {'FROSTLINE_UITEST_INDIUM': '0'}, ON, False, False),
        ('off: child-env form', TARGET, set(), {'FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_INDIUM': '0'}, ON, False, False),
        ('direct switch wins over child-env', TARGET, set(),
         {'FROSTLINE_UITEST_INDIUM': '1', 'FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_INDIUM': '0'}, ON, True, True),
        ('no xct', None, set(), {}, ON, False, False),
        ('xct without ui_target (hosted/logic)', {'mode': 'hosted'}, set(), {}, ON, False, False),
    ]

    def test_table(self):
        for name, xct, tokens, env, rule, want_on, want_called in self.TABLE:
            with self.subTest(name):
                auto, calls = rule_for(rule)
                on, got = launch.uitarget_indium_decision(xct, set(tokens), env, {}, auto=auto)
                self.assertEqual(on, want_on)
                self.assertEqual(bool(calls), want_called)
                if want_called:
                    self.assertEqual(calls, [(None, '/apps/Target.app')])   # the target's own bundle, not the runner
                    self.assertIs(got, rule)
                else:
                    self.assertIsNone(got)


class FlutterMetalAutoOnTarget(unittest.TestCase):
    """flutter_metal_auto(app=) on fake bundles: the branches that run without host Vulkan/LLVM."""

    def bundle(self, d, flutter=False):
        app = Path(d) / 'T.app'; app.mkdir()
        (app / 'T').write_bytes(b'\0' * 64)   # not a Mach-O: no Metal imports
        if flutter:
            (app / 'Frameworks/Flutter.framework').mkdir(parents=True)
            (app / 'Frameworks/Flutter.framework/Flutter').write_bytes(b'\0')
        return app

    def test_no_metal_target_is_off(self):
        with tempfile.TemporaryDirectory() as d:
            r = launch.flutter_metal_auto(None, {}, app=self.bundle(d))
            self.assertEqual((r['on'], r['need']), (False, False))
            self.assertIsNone(launch.metal_refusal(r))

    def test_flutter_target_without_layer_is_off_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            additions = Path(d) / 'add'; (additions / 'resources/usr/lib').mkdir(parents=True)   # no layer files
            r = launch.flutter_metal_auto(None, {'additions': {'path': str(additions)}}, app=self.bundle(d, flutter=True))
            self.assertEqual((r['on'], r['need']), (False, True))
            self.assertIn('does not provision', r['detail'][0])
            self.assertEqual(launch.metal_refusal(r)['next'], 'frostline doctor')

    def test_flutter_target_host_missing_is_off(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / 'add/resources/usr/lib'
            for n in launch.FLUTTER_METAL_NEED:
                (lib / n).parent.mkdir(parents=True, exist_ok=True); (lib / n).write_bytes(b'')
            old = os.environ.get('FROSTLINE_TEST_NO_HOST_VULKAN'); os.environ['FROSTLINE_TEST_NO_HOST_VULKAN'] = '1'
            try:
                r = launch.flutter_metal_auto(None, {'additions': {'path': str(Path(d) / 'add')}}, app=self.bundle(d, flutter=True))
            finally:
                if old is None: os.environ.pop('FROSTLINE_TEST_NO_HOST_VULKAN')
                else: os.environ['FROSTLINE_TEST_NO_HOST_VULKAN'] = old
            self.assertEqual((r['on'], r['need'], r['missing']), (False, True, ['libllvm19', 'libdrm2']))
            refused = launch.metal_refusal(r, 'the app under test')
            self.assertEqual(refused['next'], 'sudo apt install libllvm19 libdrm2')
            self.assertIn('the app under test draws with Metal (Flutter.framework)', refused['message'])
            self.assertIn('ready but draw blank', refused['message'])
            self.assertTrue(refused['or'].startswith('--variant noindiummetal'))

    def test_a_libllvm_the_loader_finds_but_cannot_load_is_missing(self):
        """the kit's lavapipe links libLLVM.so.19.1: one the loader finds without the symbol versions it needs is no LLVM 19"""
        from unittest import mock
        launch.host_libraries.cache_clear()
        self.addCleanup(launch.host_libraries.cache_clear)
        ldd = subprocess.CompletedProcess([], 0, '\tlibLLVM.so.19.1 => /usr/lib/aarch64-linux-gnu/libLLVM.so.19.1 (0x1)\n',
                                          "ldd: ./libvulkan_lvp.so: version `LLVM_19.1' not found (required by ./libvulkan_lvp.so)\n")
        cache = subprocess.CompletedProcess([], 0, '\tlibLLVM.so.19.1 (libc6,AArch64) => /usr/lib/aarch64-linux-gnu/libLLVM.so.19.1\n', '')
        with mock.patch.object(launch.subprocess, 'run', side_effect=[ldd, cache]), mock.patch.dict(os.environ, {'FROSTLINE_TEST_NO_HOST_VULKAN': ''}):
            h = launch.metal_host('/kit/usr/lib')
            self.assertEqual(launch.metal_host('/kit/usr/lib'), h)   # the runtime's daemons, after the app: nothing is started for it
        self.assertEqual(h['missing'], ['libllvm19', 'libdrm2'])
        self.assertIn("version `LLVM_19.1' not found", h['detail'][0])
        ok = subprocess.CompletedProcess([], 0, ldd.stdout, '')
        launch.host_libraries.cache_clear()   # another launch: one asks the machine once
        with mock.patch.object(launch.subprocess, 'run', side_effect=[ok, cache]), mock.patch.dict(os.environ, {'FROSTLINE_TEST_NO_HOST_VULKAN': ''}):
            self.assertEqual(launch.metal_host('/kit/usr/lib')['missing'], [])


class MetalRefusal(unittest.TestCase):
    """first-run-metal 12-14: an app the rule says needs Metal is refused with the fix, never launched blank"""

    def test_only_a_need_without_on_refuses(self):
        self.assertIsNone(launch.metal_refusal(None))
        self.assertIsNone(launch.metal_refusal(NO_METAL))
        self.assertIsNone(launch.metal_refusal(ON))

    def test_shader_compiler_only_offers_metal_without_it(self):
        rule = {'need': True, 'on': False, 'why': 'Flutter.framework', 'missing': list(launch.SHADER_COMPILER_PACKAGES),
                'detail': ['shader compiler: clang-19']}
        refused = launch.metal_refusal(rule)
        self.assertEqual(refused['next'], 'sudo apt install clang-19 llvm-19 llvm-19-dev')
        self.assertTrue(refused['or'].startswith('--variant indiummetal'))

    def test_metal_host_names_shader_compiler_packages(self):
        class FS:
            @staticmethod
            def check(msl_dir, home):
                return {'usable': False, 'missing': ['clang-19'], 'hint': 'needs clang-19'}
        with tempfile.TemporaryDirectory() as d:
            import sys
            sys.modules['flmsl_service'] = FS
            try:
                h = launch.metal_host(Path(d), Path(d), Path(d))
            finally:
                sys.modules.pop('flmsl_service')
            self.assertEqual(h['missing'][-3:], ['clang-19', 'llvm-19', 'llvm-19-dev'])
            self.assertIn('shader compiler: needs clang-19', h['detail'])


class DaemonMetalJobs(unittest.TestCase):
    """daemon_metal_jobs: the runtime daemons that draw with Metal get the layer through the app rule's layer and host check."""
    ICON = 'com.apple.iconservices.iconservicesagent'
    READY = (Path('/lib'), {'detail': [], 'missing': [], 'msl': None, 'warm': []})

    def run_with(self, layer, jobs, tokens=frozenset()):
        old, seen = launch.metal_layer, []
        launch.metal_layer = lambda recipe, msl=True: seen.append(msl) or (layer() if callable(layer) else layer)
        try:
            return launch.daemon_metal_jobs(jobs, {}, set(tokens)), seen
        finally:
            launch.metal_layer = old

    def test_icon_agent_gets_the_layer_when_ready(self):
        (tags, why), seen = self.run_with(self.READY, ['com.apple.lsd', self.ICON])
        self.assertEqual(tags, ['iconservicesagent'])
        self.assertEqual(seen, [False])   # a daemon compiles no MSL source: the run-time shader compiler is not asked for

    def test_no_metal_daemon_is_none(self):
        (tags, why), seen = self.run_with(self.READY, ['com.apple.lsd', 'com.apple.FileCoordination'])
        self.assertEqual((tags, seen), ([], []))
        self.assertIn('no Metal daemon', why)

    def test_noindiummetal_is_none(self):
        self.assertEqual(self.run_with(self.READY, [self.ICON], {'noindiummetal'}), (([], 'noindiummetal'), []))

    def test_host_without_layer_libraries_is_none_with_its_reason(self):
        (tags, why), _ = self.run_with((Path('/lib'), {'detail': ['libLLVM.so.19.1'], 'missing': ['libllvm19']}), [self.ICON])
        self.assertEqual((tags, why), ([], 'host lacks libLLVM.so.19.1'))

    def test_failed_probe_is_none(self):
        def boom():
            raise OSError('ldd gone')
        (tags, why), _ = self.run_with(boom, [self.ICON])
        self.assertEqual(tags, [])
        self.assertIn('check failed', why)

    def test_kit_without_the_layer(self):
        """the kit without the layer: the daemon is launched without it, and the app rule says the same"""
        with tempfile.TemporaryDirectory() as d:
            additions = Path(d) / 'add'; (additions / 'resources/usr/lib').mkdir(parents=True)
            recipe = {'additions': {'path': str(additions)}}
            self.assertIsNone(launch.metal_layer(recipe))
            self.assertEqual(launch.daemon_metal_jobs([self.ICON], recipe, set()), ([], 'this kit does not provision the Indium Metal layer'))


if __name__ == '__main__':
    unittest.main()
