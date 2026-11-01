"""Loader control acceptance tests use data only; never invoke main/native tools."""
import copy
import importlib.util
from pathlib import Path
import types
import unittest

spec = importlib.util.spec_from_file_location('tui_loader_control',
    Path(__file__).parent.parent / 'arm-textinputui-loader/run.py')
control = importlib.util.module_from_spec(spec); spec.loader.exec_module(control)


class LoaderControlAcceptanceTests(unittest.TestCase):
    def test_loader_flags_require_same_consumer_function_path_and_grounding(self):
        evidence = dict(consumer_sha256='synthetic-uikit', function='TextInputUILibrary',
                        path='/' + control.FRAMEWORK + '/TextInputUI', dlopen_flags=1,
                        grounding='synthetic read-only instruction reference')
        self.assertEqual(control.validate_evidence(evidence, 'synthetic-uikit'), 1)
        for field, wrong in (('consumer_sha256', 'other'), ('function', 'other'), ('path', '/other'),
                             ('dlopen_flags', 0), ('dlopen_flags', True), ('dlopen_flags', 3),
                             ('dlopen_flags', 0x11), ('dlopen_flags', 13), ('grounding', '')):
            with self.subTest(field=field, wrong=wrong), self.assertRaises(AssertionError):
                control.validate_evidence(dict(evidence, **{field: wrong}), 'synthetic-uikit')

    def test_green_requires_new_authenticated_image_and_same_view_bundle_resources(self):
        framework = control.FRAMEWORK
        root = '/Volumes/SystemRoot/synthetic/p/runtime-resources'
        roots = dict.fromkeys(('SIMULATOR_ROOT', 'IPHONE_SIMULATOR_ROOT', 'DYLD_ROOT_PATH'), root)
        binary = root + '/' + framework + '/TextInputUI'
        resources = {n: {'exists': True, 'sha256': 'synthetic-' + n}
                     for n in ('Info.plist', 'Assets.car', 'DefaultKeyboards.plist', 'KBLayouts_iPhone.dat')}
        entries = [dict(path='Contents/Resources/RuntimeRoot/' + framework + '/' + n,
                        sha256=r['sha256']) for n, r in resources.items()]
        tui = types.SimpleNamespace(BINARY_SHA='synthetic-image', RUNTIME_PREFIX='Contents/Resources/RuntimeRoot/')
        row = dict(case='textinputui-loader', nonce='nonce', flags=1, roots=roots,
                   before_images=0, loaded_images=1, dlopen_ok=True, dlerror=None,
                   dladdr_ok=True, image_sha256='synthetic-image', dladdr_sha256='synthetic-image',
                   image=binary, dladdr_image=binary, bundle_info={'CFBundleExecutable': 'TextInputUI',
                   'CFBundleIdentifier': 'synthetic.bundle'}, bundle_identifier='synthetic.bundle',
                   bundle_executable=binary, bundle_path=binary.rsplit('/', 1)[0],
                   bundle_resource_path=binary.rsplit('/', 1)[0], resources=resources)
        control.validate_observation(row, 'nonce', 1, roots, tui, entries)
        for field, wrong in (('before_images', 1), ('loaded_images', 2), ('dlopen_ok', False),
                             ('dladdr_sha256', 'other'), ('image', '/tmp/other/TextInputUI'),
                             ('bundle_path', '/tmp/other'), ('bundle_resource_path', '/tmp/other'),
                             ('bundle_info', {}), ('nonce', 'old')):
            with self.subTest(field=field), self.assertRaises(AssertionError):
                control.validate_observation(dict(row, **{field: wrong}), 'nonce', 1, roots, tui, entries)
        for change in ('missing', 'wrong-hash', 'extra'):
            bad = copy.deepcopy(row)
            if change == 'missing':
                bad['resources']['Info.plist']['exists'] = False
            elif change == 'wrong-hash':
                bad['resources']['Info.plist']['sha256'] = 'other'
            else:
                bad['resources']['extra'] = {'exists': True, 'sha256': 'other'}
            with self.subTest(change=change), self.assertRaises(AssertionError):
                control.validate_observation(bad, 'nonce', 1, roots, tui, entries)


if __name__ == '__main__':
    unittest.main()
