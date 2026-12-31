"""ios27-r1 R1b: descriptor status `opt-in` (set up, derived and prewarmed only on request; never the default) in the loader
and in setup's rules. A fake second descriptor (99Z99, no Apple bytes) stands in for 27.2."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_runtime as F   # noqa: E402

TOOLS = F.RUNTIMES.parent / 'tools'
sys.path.insert(0, str(TOOLS))
import frostline_setup as S   # noqa: E402


def catalog(test, docs):
    t = tempfile.TemporaryDirectory()
    test.addCleanup(t.cleanup)
    root = F.kit_tree(Path(t.name) / 'C', docs)
    spec = importlib.util.spec_from_file_location('rd_optin_%d' % id(root), root / 'stack/runtimes/runtime_descriptor.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class LoaderOptIn(unittest.TestCase):
    def test_opt_in_loads_and_is_listed(self):
        rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: F.fake(status='opt-in')})
        self.assertEqual(rd.statuses(), {'ios-26.5-23F77-arm64': 'complete', F.FAKE_SETUP_KEY: 'opt-in'})
        self.assertEqual(rd.default_setup_key(), 'ios-26.5-23F77-arm64')
        self.assertEqual(rd.load_descriptor(F.FAKE_SETUP_KEY)['key'], F.FAKE_KEY)
        self.assertEqual(rd.check_catalog()['unstaged_partial'], [])

    def test_opt_in_without_anchors_is_valid(self):
        d = F.fake(status='opt-in')
        d['patch_anchors'] = []
        rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: d})
        self.assertEqual(rd.validate_descriptor(d), [])

    def test_opt_in_is_never_the_default(self):
        rd = catalog(self, {F.DEFAULT_KEY: F.not_default(F.doc(F.DEFAULT_KEY)), F.FAKE_KEY: F.fake(default=True, status='opt-in')})
        with self.assertRaises(rd.DescriptorError) as cm:
            rd.statuses()
        self.assertIn('an opt-in runtime is never the default', str(cm.exception))

    def test_opt_in_pins_its_fingerprint(self):
        d = F.fake(status='opt-in')
        d['pins']['base_layer']['inventory_sha256'] = None
        rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: d})
        self.assertIn('pins.base_layer.inventory_sha256: a opt-in runtime pins it (derive checks its layer by it)',
                      rd.validate_descriptor(d))

    def test_every_runtime_has_a_status(self):   # setup reads the status of each row it can be asked for, before it does anything
        self.assertEqual(list(S.STATUS), list(S.BUILDS))
        for status in (None, '', 'ready'):
            with self.subTest(status=status):
                d = dict(F.fake(), status=status)
                if status is None:
                    del d['status']   # somebody adds a runtime and forgets the line
                rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: d})
                for table in (rd.setup_rows, rd.statuses):
                    with self.assertRaises(rd.DescriptorError) as cm:
                        table()
                    self.assertIn('status: expected one of', str(cm.exception))

    def test_a_setup_key_is_a_plain_name(self):   # setup, derive and launch join it into folder paths
        rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY)})
        for bad in ('../x', 'a/b', '..', '.hidden', '/etc', 'a\nb', 'x y'):
            d = F.fake(status='opt-in')
            d['runtime']['cache_key'] = bad
            self.assertTrue([e for e in rd.validate_descriptor(d) if e.startswith('runtime.cache_key: ')], bad)
        self.assertEqual(rd.validate_descriptor(F.fake(status='opt-in')), [])

    def test_a_runtime_that_lives_in_apples_cache_lies_in_apples_folders(self):
        rd = catalog(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: F.fake(status='opt-in')})
        self.assertEqual(rd.layer_paths(), {'ios-26.5-23F77-arm64': 'ios-26.5-23F77-arm64', F.FAKE_SETUP_KEY: F.FAKE_SETUP_KEY})
        self.assertEqual(S.LAYERS, {'ios-26.5-23F77-arm64': 'ios-26.5-23F77-arm64',
                                    'ios-27.2-24B8117-arm64': 'ios-27.2-24B8117-arm64.simruntime/Contents/Resources',
                                    'ios-27.2-duo-24B91016s-arm64': 'ios-27.2-duo-24B91016s-arm64.simruntime/Contents/Resources'})
        self.assertEqual(str(S.layer_dir(Path('/c'), S.DEFAULT_KEY)), '/c/runtimes/ios-26.5-23F77-arm64')
        for d in S.RD.all_descriptors():   # the words that runtime's dyld looks for before it asks its cache
            if d['capabilities']['libdyld_in_prebuilt_cache_only']['value']:
                self.assertIn('simruntime/Contents/Resources/RuntimeRoot', S.layer_dir(Path('/c'), d['runtime']['cache_key']).as_posix() + '/RuntimeRoot')

    def test_the_descriptor_says_who_brings_the_library_cache(self):
        rd = S.RD
        self.assertIsNone(rd.own_cache(F.doc(F.DEFAULT_KEY)))   # 26.5: files, and a cache Frostline may build from them
        cache = rd.own_cache(F.doc('ios-27.2-24B8117'))
        self.assertEqual({k: v for k, v in cache.items() if k != 'images'}, {
            'directory': 'System/Library/Caches/com.apple.dyld', 'stem': 'dyld_sim_shared_cache_arm64', 'uuid': 'c54ad6fa9ff23edb9c8a53a82682d342'})
        duo = rd.own_cache(F.doc('ios-27.2-duo-24B91016s'))
        self.assertEqual(rd.own_caches(), {'24B8117': cache, '24B91016s': duo})   # the default runtime is not in the table
        self.assertNotEqual(cache['uuid'], duo['uuid'], 'one version, two caches')
        # every framework DisplayHost opens by its identity has a row (run.py, PROVIDER_PINNED_FRAMEWORKS)
        for own in (cache, duo):
            self.assertEqual(sorted(i.rsplit('/', 1)[1] for i in own['images']), [
                'BackBoardServices', 'BaseBoard', 'BoardServices', 'FrontBoardServices', 'QuartzCore', 'UIKitCore', 'UIKitServices'])
        own = F.with_own_cache(F.fake(status='opt-in'))
        self.assertEqual(rd.validate_descriptor(own), [])
        self.assertEqual(rd.layer_path(own), F.FAKE_SETUP_KEY + '.simruntime/Contents/Resources')
        self.assertEqual(rd.layer_path(F.fake()), F.FAKE_SETUP_KEY)

        def wrong(change, base=own):
            d = json.loads(json.dumps(base))
            change(d['dyld_cache'], d['capabilities']['libdyld_in_prebuilt_cache_only'])
            return [e.split(':')[0] for e in rd.validate_descriptor(d)]
        for uuid in (None, '', 'C' * 32, 'c' * 31, 'c' * 32 + '\n', 7):
            self.assertEqual(wrong(lambda c, cap, u=uuid: c.update(uuid=u)), ['dyld_cache.uuid'], uuid)
        self.assertEqual(wrong(lambda c, cap: c.pop('uuid')), ['dyld_cache.uuid'])
        self.assertEqual(wrong(lambda c, cap: c.pop('cache_stem')), ['dyld_cache.cache_stem'])
        for images in (None, {}, {'UIKitCore': 'c' * 32}, {'/x': 'c' * 31}, ['/x']):
            self.assertEqual(wrong(lambda c, cap, i=images: c.update(images=i)), ['dyld_cache.images'], images)
        # the measured fact and the launch rule never say two things
        self.assertEqual(wrong(lambda c, cap: cap.update(value=False)), ['dyld_cache.mode'])
        self.assertEqual(wrong(lambda c, cap: (c.update(mode='optional'), c.pop('uuid'), c.pop('images'))), ['dyld_cache.mode'])
        plain = F.fake()
        self.assertEqual(wrong(lambda c, cap: cap.update(value=True), plain), ['dyld_cache.mode'])
        self.assertEqual(wrong(lambda c, cap: c.update(uuid='c' * 32), plain), ['dyld_cache.uuid'])
        self.assertEqual(wrong(lambda c, cap: c.update(images={'/x': 'c' * 32}), plain), ['dyld_cache.images'])

    def test_status_looks_where_the_runtime_lies(self):
        runtime = 'ios-27.2-24B8117-arm64'
        checked = []
        module = types.SimpleNamespace(verify=lambda d, sha, deep: checked.append(d) or {'deep_checked': deep, 'entries_count': 3})
        for where in (runtime + '.simruntime/Contents/Resources', runtime, None):   # this kit's folder, an earlier kit's, nothing there
            with self.subTest(where), tempfile.TemporaryDirectory() as t:
                rt = Path(t) / 'cache/runtimes'
                rt.mkdir(parents=True)
                if where:
                    (rt / where).mkdir(parents=True)
                (rt / (runtime + '.setup.json')).write_text(json.dumps({'receipt_sha256': 'a' * 64, 'files': 3}))
                checked.clear()
                out = io.StringIO()
                with mock.patch.dict(os.environ, {'FROSTLINE_STATE': t + '/state', 'HOME': t}), mock.patch('sys.stdout', out), \
                        mock.patch.object(S, 'base_layer_module', lambda p: (module, 'x')):
                    self.assertEqual(S.main(['--status', '--verify', '--cache-dir', t + '/cache', '--json']), 0)
                e = json.loads(out.getvalue())['runtimes'][runtime]
                here = bool(where) and where != runtime
                self.assertEqual(e['installed'], here)
                self.assertEqual(checked, [rt / where] if here else [])   # never a folder that is not there
                self.assertEqual(e.get('old_folder'), str(rt / runtime) if where == runtime else None)

    def test_a_runtime_in_the_old_folder_gets_one_sentence(self):
        runtime = 'ios-27.2-24B8117-arm64'
        with tempfile.TemporaryDirectory() as t:
            old = Path(t) / 'cache/runtimes' / runtime
            old.mkdir(parents=True)
            old.with_name(runtime + '.setup.json').write_text(json.dumps({'receipt_sha256': 'a' * 64}))
            env = dict(os.environ, HOME=t, FROSTLINE_STATE=t + '/state', FROSTLINE_OUTPUT='human')
            env.pop('FROSTLINE_HOME', None)
            r = subprocess.run([sys.executable, '-B', str(TOOLS / 'frostline_setup.py'), '--status', '--verify', '--cache-dir', t + '/cache'],
                               env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        said = [line for line in r.stdout.splitlines() if 'iOS 27.2' in line]
        self.assertEqual(len(said), 1, r.stdout)
        self.assertIn('frostline setup --runtime %s, then remove %s' % (runtime, old), said[0])

    def test_checkout_catalog_is_unchanged(self):
        self.assertEqual(S.STATUS, {'ios-26.5-23F77-arm64': 'complete', 'ios-27.2-24B8117-arm64': 'opt-in', 'ios-27.2-duo-24B91016s-arm64': 'partial'})
        self.assertEqual(S.OFFERED, frozenset({'ios-26.5-23F77-arm64'}))


class SetupOptIn(unittest.TestCase):
    def setUp(self):
        status = dict(S.STATUS, **{F.FAKE_SETUP_KEY: 'opt-in'})
        p = mock.patch.object(S, 'STATUS', status)
        p.start()
        self.addCleanup(p.stop)

    def test_data_only_is_partial_only(self):
        with mock.patch.dict(S.STATUS, {'ios-77.0-77A1-arm64': 'partial'}):
            self.assertTrue(S.data_only('ios-77.0-77A1-arm64'))
        self.assertFalse(S.data_only('ios-27.2-24B8117-arm64'))
        self.assertFalse(S.data_only(F.FAKE_SETUP_KEY))
        self.assertFalse(S.data_only(S.DEFAULT_KEY))

    def test_derive_passes_the_key_only_for_another_runtime(self):
        seen = []

        class P:
            def __init__(self, argv, **kw):
                seen.append(argv)
                self.stdout, self.stderr = io.StringIO(json.dumps({'trees': []}) + '\n'), io.StringIO('')

            def wait(self):
                return 0

        class Stage:
            def __enter__(self):
                return types.SimpleNamespace(progress=lambda *a: None, note=lambda *a: None, ok=lambda *a: None)

            def __exit__(self, *a):
                return False

        ui = types.SimpleNamespace(stage=lambda *a, **k: Stage())
        a = types.SimpleNamespace(cache_dir=None, xctest_platform=None)
        with mock.patch.dict(os.environ, {'FROSTLINE_HOME': '/k'}), mock.patch.object(S.subprocess, 'Popen', P):
            S.derive_with_progress(a, ui)
            S.derive_with_progress(a, ui, F.FAKE_SETUP_KEY)
        self.assertEqual(seen[0][-1], '/k/stack/tools/frostline_derive.py')
        self.assertEqual(seen[1][-3:], ['/k/stack/tools/frostline_derive.py', '--key', F.FAKE_SETUP_KEY])

    def test_derive_stale_reads_the_keys_own_entry(self):
        with tempfile.TemporaryDirectory() as t:
            home, state = Path(t) / 'home', Path(t) / 'state'
            (home / 'stack').mkdir(parents=True)
            state.mkdir()
            (home / 'stack/KIT-FILES.json').write_text(json.dumps({'content_sha256': 'kit-now'}))
            m = {'kit_recipe_sha256': 'kit-now', 'runtimes': {F.FAKE_SETUP_KEY: {'kit_recipe_sha256': 'kit-old'}}}
            (state / 'machine.json').write_text(json.dumps(m))
            with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(home), 'FROSTLINE_STATE': str(state)}):
                self.assertFalse(S.derive_stale())
                self.assertTrue(S.derive_stale(F.FAKE_SETUP_KEY))
                self.assertTrue(S.derive_stale('ios-27.2-24B8117-arm64'))   # never derived
                m['runtimes'][F.FAKE_SETUP_KEY]['kit_recipe_sha256'] = 'kit-now'
                (state / 'machine.json').write_text(json.dumps(m))
                self.assertFalse(S.derive_stale(F.FAKE_SETUP_KEY))

    def test_an_xcode_given_later_reaches_the_ios_beside_the_default(self):
        """a person sets the second iOS up first and gives their Xcode afterwards, with the same kit: the default alone had its files, and
        `frostline setup --runtime` said that the second one was set up already"""
        with tempfile.TemporaryDirectory() as t:
            home, state = Path(t) / 'home', Path(t) / 'state'
            (home / 'stack').mkdir(parents=True)
            state.mkdir()
            (home / 'stack/KIT-FILES.json').write_text(json.dumps({'content_sha256': 'kit'}))
            for given, had, stale in ((None, None, False), ('one', None, True), ('one', 'one', False), ('two', 'one', True), (None, 'one', True)):
                m = {'kit_recipe_sha256': 'kit', 'derived': {'additions-xct': {'receipt_sha256': given}} if given else {},
                     'runtimes': {F.FAKE_SETUP_KEY: {'kit_recipe_sha256': 'kit', 'xctest_from': had}}}
                (state / 'machine.json').write_text(json.dumps(m))
                with (self.subTest(given=given, had=had), mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(home), 'FROSTLINE_STATE': str(state)}),
                      mock.patch('frostline_derive.xctest_given', return_value=True)):
                    self.assertFalse(S.derive_stale())
                    self.assertEqual(S.derive_stale(F.FAKE_SETUP_KEY), stale)

    def test_list_rows_name_the_status(self):
        rows = {k: dict(v) for k, v in S.BUILDS.items()}
        rows[F.FAKE_SETUP_KEY] = dict(rows[S.DEFAULT_KEY])
        with mock.patch.object(S, 'BUILDS', rows):
            got = S.list_rows()
        self.assertEqual({k: v['status'] for k, v in got.items()},
                         {S.DEFAULT_KEY: 'complete', 'ios-27.2-24B8117-arm64': 'opt-in', 'ios-27.2-duo-24B91016s-arm64': 'partial',
                          F.FAKE_SETUP_KEY: 'opt-in'})


if __name__ == '__main__':
    unittest.main()
