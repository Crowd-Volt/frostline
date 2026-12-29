"""The launch-input lists of a runtime that brings every file of Apple's itself (frostline_runtimes.own_lists): made from the
default runtime's list and the descriptor, used by the derive and by the launch alike. No Apple bytes: a fake runtime, and for
iOS 27.2 the lists alone (names, sizes and digests of the repository's own spec and descriptor)."""
import contextlib
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_runtime as F   # noqa: E402
import test_derive_opt_in as D   # noqa: E402

STACK = F.RUNTIMES.parent
RUNTIME = STACK.parents[1] / 'runtime'
K27 = 'ios-27.2-24B8117'
FONT, TRAMP = b'the fake runtime own font', b'the fake runtime own trampolines'
OURS = {'usr/lib/libFrostlineOne.dylib': (b'ours, code', 0o555), 'Library/Frostline/two.plist': (b'ours, data', 0o444)}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Of27(unittest.TestCase):
    """What the checkout's own spec and 27.2's descriptor give."""

    @classmethod
    def setUpClass(cls):
        cls.R = load('frostline_runtimes_own', STACK / 'tools/frostline_runtimes.py')
        cls.doc = F.doc(K27)
        cls.spec = json.loads((STACK / 'derive-spec/spec.json').read_text())

    def kit(self):
        kit = Path(self.enterContext(D.tempfile.TemporaryDirectory()))
        shutil.copytree(STACK / 'derive-spec', kit / 'derive')
        return kit

    def test_the_lists_name_our_files_and_two_of_the_runtime(self):
        lists = self.R.own_lists(self.doc, self.kit())
        self.assertEqual(sorted(lists), ['additions-glass', 'font'])
        pins = self.doc['pins']
        self.assertEqual([(e['p'], e['src'], e['h'], e['s']) for e in lists['font']['entries'] if e['src'] != 'made'],
                         [('SFUI.ttf', 'layer:' + pins['font']['relative'], pins['font']['sha256'], pins['font']['size'])])
        files = {e['p']: e for e in lists['additions-glass']['entries'] if e['k'] == 'f' and e['src'] != 'made'}
        tramp = files.pop('libobjc-trampolines.dylib')
        self.assertEqual((tramp['src'], tramp['h'], tramp['s']),
                         ('layer:usr/lib/libobjc-trampolines.dylib', pins['additions']['trampolines']['sha256'], 67968))
        self.assertEqual({p: e['h'] for p, e in files.items()}, {p: s['sha256'] for p, s in self.spec['ours'].items()})   # all of ours, and no other
        self.assertNotRegex(json.dumps(lists), r'@[LU]\d+@')   # no file of 26.5: the spec names each by a token

    def test_a_kit_with_a_folder_for_the_runtime_uses_that(self):
        kit = self.kit()
        (kit / 'derive/runtimes' / self.doc['runtime']['cache_key']).mkdir(parents=True)
        self.assertEqual(self.R.own_lists(self.doc, kit), {})

    def test_the_default_and_a_runtime_without_a_font_pin_get_none(self):
        self.assertEqual(self.R.own_lists(F.doc(F.DEFAULT_KEY), self.kit()), {})
        self.assertEqual(self.R.own_lists(F.fake(status='opt-in'), self.kit()), {})

    def test_the_descriptor_check_reads_the_font_pin(self):
        rd = self.R.loader()
        self.assertEqual(rd.validate_descriptor(self.doc), [])
        for bad in ({'sha256': 'x'}, {'size': 0}, {'size': True}, {'relative': '../SFUI.ttf'}):
            d = copy.deepcopy(self.doc)
            d['pins']['font'].update(bad)
            self.assertTrue([p for p in rd.validate_descriptor(d) if p.startswith('pins.font')], bad)

    def test_the_files_a_view_holds_itself_are_named_in_full(self):
        rd = self.R.loader()
        d = next(x for x in rd.all_descriptors() if (x.get('pins') or {}).get('files_in_view'))
        self.assertEqual([p for p in rd.validate_descriptor(d) if 'files_in_view' in p], [])
        for bad in ({'relative': '/System/Library/a.ttc'}, {'relative': 'System/Library/../a.ttc'}, {'sha256': 'x'}, {'size': 0}, {'more': 1}):
            other = copy.deepcopy(d)
            other['pins']['files_in_view'][0].update(bad)
            self.assertTrue([p for p in rd.validate_descriptor(other) if p.startswith('pins.files_in_view')], bad)


class Kit(D.Kit):
    """test_derive_opt_in's kit with a default list like the real one, and a fake runtime that brings its font itself."""

    def __init__(self, test):
        super().__init__(test, fake_trees=())
        shutil.rmtree(self.home / 'derive/runtimes')
        root = self.cache / 'runtimes' / D.FAKE / 'RuntimeRoot'
        D.write(root / 'System/Library/Fonts/Core/SFUI.ttf', FONT)
        D.write(root / 'usr/lib/libobjc-trampolines.dylib', TRAMP)
        path = self.home / 'stack/runtimes' / (F.FAKE_KEY + '.json')
        self.doc = json.loads(path.read_text())
        pin = lambda rel, data: {'relative': rel, 'sha256': D.sha(data), 'size': len(data)}
        self.doc['pins']['font'] = pin('System/Library/Fonts/Core/SFUI.ttf', FONT)
        self.doc['pins']['additions'].update(source_full_receipt_sha256=None, trampolines_receipt_sha256=None,   # no Mac captured them
                                             trampolines=pin('usr/lib/libobjc-trampolines.dylib', TRAMP))
        path.write_text(json.dumps(self.doc))
        real = json.loads((STACK / 'derive-spec/font/files/receipt.json').read_text())
        self.default_list('font', dict(real), [('SFUI.ttf', b'of 26.5', 0o644, 'layer:System/Library/Fonts/Core/SFUI.ttf')])
        real = json.loads((STACK / 'derive-spec/additions-glass/files/receipt.json').read_text())
        rows = [dict({'relative': rel, 'sha256': D.sha(data), 'size': len(data), 'origin': 'ours'}, **({'mode': mode} if mode == 0o555 else {}))
                for rel, (data, mode) in OURS.items()]
        rows.append({'relative': 'System/genuine.plist', 'sha256': '@L1@', 'size': 1, 'origin': '/Library/Developer/CoreSimulator/x'})
        files = [('resources/' + rel, data, mode, 'kit') for rel, (data, mode) in OURS.items()]
        files += [('resources/System/genuine.plist', b'x', 0o444, 'layer:System/genuine.plist'),
                  ('libobjc-trampolines.dylib', b'of 26.5', 0o755, 'layer:usr/lib/libobjc-trampolines.dylib')]
        self.default_list('additions-glass', dict(real, resources=rows), files)

    def default_list(self, name, receipt, files):
        folder = self.home / 'derive' / name
        raw = json.dumps(receipt).encode()
        entries = [{'p': 'receipt.json', 'k': 'f', 'm': 0o644, 't_ns': D.MT, 'h': D.sha(raw), 's': len(raw), 'src': 'kit'}]
        D.write(folder / 'files/receipt.json', raw)
        for p, data, mode, src in files:
            entries.append({'p': p, 'k': 'f', 'm': mode, 't_ns': D.MT, 'h': D.sha(data), 's': len(data), 'src': src})
            if src == 'kit':
                D.write(folder / 'files' / p, data)
        folders = {str(up) for p, *_ in files for up in Path(p).parents if str(up) != '.'}
        entries += [{'p': p, 'k': 'd', 'm': 0o755, 't_ns': D.MT} for p in sorted(folders)]
        (folder / 'layout.json').write_text(json.dumps({'name': name, 'root_mode': 0o700, 'root_t_ns': D.MT,
                                                        'receipt_sha256': D.sha(raw), 'entries': entries}))


class Derived(unittest.TestCase):
    """The fake runtime through the real frostline_derive.py, then through the checks that a launch makes."""

    def setUp(self):
        self.kit = Kit(self)
        (self.kit.state / 'derived').mkdir(parents=True)
        (self.kit.state / 'machine.json').write_text(json.dumps({'kit_recipe_sha256': self.kit.recipe['kit']['recipe_content_sha256'], 'seconds': 0}))

    def derive(self, *args):
        r = self.kit.derive('--key', D.FAKE, *args)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return self.kit.machine()['runtimes'][D.FAKE]['derived']

    def checks(self, name):
        """runtime/ui-runtime-inputs/NAME.py over the kit's own descriptors"""
        lab = self.kit.root / 'lab'
        if not lab.exists():
            F.kit_tree(lab, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: self.kit.doc},
                       ['ui-runtime-inputs/' + p.name for p in (RUNTIME / 'ui-runtime-inputs').glob('*.py') if not p.name.startswith('test_')])
        return load(name + '_own', lab / 'frostline/runtime/ui-runtime-inputs' / (name + '.py'))

    def test_two_trees_that_a_launch_accepts_and_nothing_composed(self):
        derived = self.derive()
        self.assertEqual(sorted(derived), ['additions-glass', 'font'])
        got = self.checks('additions').verify(derived['additions-glass']['path'], derived['additions-glass']['receipt_sha256'])
        self.assertEqual({r['relative']: (Path(r['source']).read_bytes(), r['mode']) for r in got['resources']}, OURS)
        self.assertEqual((Path(got['file']).read_bytes(), got['runtime_build']), (TRAMP, F.FAKE_BUILD))
        font = self.checks('resource_view').verify(derived['font']['path'], derived['font']['receipt_sha256'])
        self.assertEqual(Path(font['source']).read_bytes(), FONT)
        self.assertEqual(self.derive(), derived)   # a second derive finds them and keeps them

    def test_the_launch_asks_for_the_receipts_that_the_derive_made(self):
        derived = self.derive()
        sys.path.insert(0, str(STACK / 'runner'))
        self.addCleanup(sys.path.remove, str(STACK / 'runner'))
        import launch
        runtimes = load('frostline_runtimes_kit', self.kit.home / 'stack/tools/frostline_runtimes.py')
        recipe = {'runtime_base': {}, **{k: {'receipt_sha256': 'of 26.5'} for k in ('additions', 'additions_glass', 'additions_car')}}
        machine = self.kit.machine()
        with mock.patch.object(launch, 'FL_HOME', self.kit.home), mock.patch.dict(sys.modules, {'frostline_runtimes': runtimes}):
            bound, _ = launch.runtime_bound(recipe, machine, D.FAKE)
            del machine['runtimes'][D.FAKE]['derived']['font']   # no file of the kit says that this runtime has a font: the made list does
            with self.assertRaisesRegex(SystemExit, 'lacks its font files on this box: run `frostline setup --runtime ' + D.FAKE):
                launch.runtime_bound(recipe, machine, D.FAKE)
        self.assertEqual({k: v for k, v in bound.items() if k != 'runtime_base'},
                         {'additions_glass': {'receipt_sha256': derived['additions-glass']['receipt_sha256']}, 'view_trees': ['font']})   # none of 26.5's

    def test_a_file_that_is_not_the_descriptors_is_refused(self):
        font = self.kit.cache / 'runtimes' / D.FAKE / 'RuntimeRoot/System/Library/Fonts/Core/SFUI.ttf'
        font.write_bytes(FONT[:-1] + b'x')
        r = self.kit.derive('--key', D.FAKE)
        self.assertEqual(r.returncode, 1)
        self.assertIn('SFUI.ttf does not hash as pinned', r.stderr)
        font.write_bytes(FONT)
        derived = self.derive()
        view = self.checks('resource_view')
        path = Path(derived['font']['path']) / 'receipt.json'
        relabelled = dict(json.loads(path.read_text()), runtime_version='26.5', runtime_build='23F77')
        path.write_text(json.dumps(relabelled))
        with self.assertRaises(AssertionError):
            view.verify(derived['font']['path'], hashlib.sha256(path.read_bytes()).hexdigest())

    def given(self):
        """the XCTest files that the default runtime was given on this box: {path below Developer/: (its bytes, its mode)}"""
        files = {'Library/Frameworks/XCTest.framework/XCTest': 0o555, 'Library/PrivateFrameworks/XCTestCore.framework/XCTestCore': 0o555,
                 'Library/Xcode/Agents/xctest': 0o555, 'Library/Xcode/Agents/XCTRunner.app/Info.plist': 0o444, 'usr/lib/libXCTestBundleInject.dylib': 0o555}
        tree = self.kit.state / 'derived/additions-xct'
        for rel, mode in files.items():
            D.write(tree / 'resources/Developer' / rel, rel.encode())
            (tree / 'resources/Developer' / rel).chmod(mode)
        receipt = json.dumps({'resources': [{'relative': 'Developer/' + rel, 'sha256': D.sha(rel.encode())} for rel in files]}).encode()
        D.write(tree / 'receipt.json', receipt)
        machine = self.kit.state / 'machine.json'
        machine.write_text(json.dumps(dict(json.loads(machine.read_text()), derived={'additions-xct': {
            'path': str(tree), 'receipt_sha256': D.sha(receipt), 'xctest': {'form': 'pinned', 'version': '26.6', 'build': '17F113'}}})))
        return {'Developer/' + rel: (rel.encode(), mode) for rel, mode in files.items()}

    def test_it_takes_the_xctest_files_that_the_default_runtime_has(self):
        developer = self.given()
        derived = self.derive()
        self.assertEqual(sorted(derived), ['additions-glass', 'additions-xct', 'font'])
        tests = derived['additions-xct']
        self.assertEqual(self.kit.machine()['runtimes'][D.FAKE]['xctest_from'], self.kit.machine()['derived']['additions-xct']['receipt_sha256'])
        self.assertEqual(tests['xctest'], {'form': 'derived', 'version': '26.6', 'build': '17F113', 'files': len(developer)})
        got = self.checks('additions').verify(tests['path'], tests['receipt_sha256'])   # as a launch checks them
        self.assertEqual({r['relative']: (Path(r['source']).read_bytes(), r['mode']) for r in got['resources']}, OURS | developer)
        self.assertEqual((Path(got['file']).read_bytes(), got['runtime_build']), (TRAMP, F.FAKE_BUILD))
        self.assertEqual(self.derive(), derived)
        machine = self.kit.machine()   # a launch of a test takes them, with the receipt this box made
        sys.path.insert(0, str(STACK / 'runner'))
        self.addCleanup(sys.path.remove, str(STACK / 'runner'))
        import launch
        runtimes = load('frostline_runtimes_kit', self.kit.home / 'stack/tools/frostline_runtimes.py')
        recipe = {'runtime_base': {}, 'additions_glass': {'receipt_sha256': 'of 26.5'}, 'additions_xct': {'receipt_sha256': 'of 26.5'}}
        with mock.patch.object(launch, 'FL_HOME', self.kit.home), mock.patch.dict(sys.modules, {'frostline_runtimes': runtimes}):
            self.assertIn('additions_xct', launch.runtime_bound(recipe, machine, D.FAKE)[0])

    def test_a_row_says_which_file_of_the_runtime_it_stands_in_for(self):
        """iOS 27.2 brings XCTestSupport and XCTAutomationSupport for its test daemon; the first test run on it was refused for that"""
        self.given()
        support, same = ('Library/PrivateFrameworks/XCTestCore.framework/XCTestCore', 'usr/lib/libXCTestBundleInject.dylib')
        root = self.kit.cache / 'runtimes' / D.FAKE / 'RuntimeRoot/Developer'
        D.write(root / support, b'of the runtime itself')
        D.write(root / same, same.encode())
        tests = self.derive()['additions-xct']
        rows = json.loads((Path(tests['path']) / 'receipt.json').read_text())['resources']
        self.assertEqual({r['relative']: r['replaces'] for r in rows if 'replaces' in r}, {'Developer/' + support: D.sha(b'of the runtime itself')})
        got = self.checks('additions').verify(tests['path'], tests['receipt_sha256'])
        self.assertEqual({r['relative'] for r in got['resources'] if 'replaces' in r}, {'Developer/' + support})

    def test_xctest_files_that_changed_since_are_not_taken(self):
        self.given()
        D.write(self.kit.state / 'derived/additions-xct/receipt.json', b'{"other": 1}')
        self.assertEqual(sorted(self.derive()), ['additions-glass', 'font'])

    def test_one_changed_xctest_file_is_not_given_a_new_receipt(self):
        """the receipt of the default runtime's tree is the right one, a file beside it is not: a list made from it would call it right"""
        self.given()
        file = self.kit.state / 'derived/additions-xct/resources/Developer/usr/lib/libXCTestBundleInject.dylib'
        file.unlink()
        D.write(file, b'other')
        self.assertEqual(sorted(self.derive()), ['additions-glass', 'font'])
        self.assertIsNone(self.kit.machine()['runtimes'][D.FAKE]['xctest_from'])   # the same Xcode given again is taken then
        import frostline_setup as S
        D.write(self.kit.home / 'stack/KIT-FILES.json', json.dumps({'content_sha256': self.kit.machine()['kit_recipe_sha256']}).encode())
        with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(self.kit.home), 'FROSTLINE_STATE': str(self.kit.state)}):
            self.assertFalse(S.derive_stale(D.FAKE))   # the next derive would find the same: `frostline setup --runtime` never ended
            file.unlink()
            D.write(file, b'usr/lib/libXCTestBundleInject.dylib')
            self.assertTrue(S.derive_stale(D.FAKE))

    def test_the_same_xctest_files_are_not_laid_down_twice(self):
        self.given()
        tree = Path(self.derive()['additions-xct']['path'])
        was = tree.stat().st_ino
        self.derive()
        self.assertEqual(tree.stat().st_ino, was)

    def test_xctest_files_of_its_own_are_refused_with_the_way(self):
        r = self.kit.derive('--key', D.FAKE, '--xctest-platform', str(self.kit.root))
        self.assertEqual(r.returncode, 1)
        self.assertIn('iOS 99.0 (99Z99) arm64 takes the XCTest files that the default runtime has', r.stderr)

    def test_a_partial_runtime_is_still_refused(self):
        path = self.kit.home / 'stack/runtimes' / (F.FAKE_KEY + '.json')
        path.write_text(json.dumps(dict(self.kit.doc, status='partial')))
        r = self.kit.derive('--key', D.FAKE)
        self.assertEqual(r.returncode, 1)
        self.assertIn('no launch inputs', r.stderr)


if __name__ == '__main__':
    with contextlib.suppress(KeyboardInterrupt):
        unittest.main()
