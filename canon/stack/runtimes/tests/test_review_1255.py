"""Regression tests for the eight findings of the #1255 review, one class per finding.

R1 catalog integrity, R2 complete rows carry every pin, R3 sealed catalog and one catalog per layout, R4 explicit partial
setup, R5 one default for every selector, R6 custody refresh identity, R7 view key covers the pins, R8 one runtime
identity in the resource-view and TextInputUI checks.
"""
import argparse
import contextlib
import copy
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[2]
TOOLS = REPO / 'canon/stack/tools'
INPUTS = REPO / 'runtime/ui-runtime-inputs'
D265, D272 = 'ios-26.5-23F77', 'ios-27.2-24B8117'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def doc(key):
    """The kit's own descriptor; 27.2's as it was while the kit held it as data only, which is what most of these rules are about"""
    d = json.loads((RUNTIMES / (key + '.json')).read_text())
    return d | {'status': 'partial'} if key == D272 else d


class Catalog:
    """A temporary descriptor folder with the real loader in it."""
    def __init__(self, test, docs, raw=None):
        t = tempfile.TemporaryDirectory()
        test.addCleanup(t.cleanup)
        self.dir = Path(t.name) / 'runtimes'
        self.dir.mkdir()
        shutil.copy(RUNTIMES / 'runtime_descriptor.py', self.dir)
        for name, d in docs.items():
            (self.dir / (name + '.json')).write_text(json.dumps(d))
        for name, text in (raw or {}).items():
            (self.dir / (name + '.json')).write_text(text)

    def loader(self):
        return load('rd_cat_%d' % id(self), self.dir / 'runtime_descriptor.py')


def both():
    return {D265: doc(D265), D272: doc(D272)}


class R1CatalogFailsClosed(unittest.TestCase):
    def assertCatalogError(self, docs, needle, raw=None):
        rd = Catalog(self, docs, raw).loader()
        with self.assertRaises(rd.DescriptorError) as cm:
            rd.setup_rows()
        self.assertIn(needle, str(cm.exception))
        for fn in (rd.base_layer_manifests, rd.additions_pins, rd.default_setup_key, lambda: rd.load_descriptor()):
            with self.assertRaises(rd.DescriptorError):
                fn()

    def test_valid_catalog_loads(self):
        rd = Catalog(self, both()).loader()
        self.assertEqual(list(rd.setup_rows()), ['ios-26.5-23F77-arm64', 'ios-27.2-24B8117-arm64'])

    def test_missing_default(self):
        docs = both()
        del docs[D265]['default']
        self.assertCatalogError(docs, 'default')

    def test_partial_alone_is_not_a_default(self):
        self.assertCatalogError({D272: doc(D272)}, 'default')

    def test_two_defaults(self):
        docs = both()
        docs[D272]['default'] = True
        self.assertCatalogError(docs, 'default')

    def test_default_must_be_complete(self):
        docs = both()
        del docs[D265]['default']
        docs[D272]['default'] = True
        self.assertCatalogError(docs, 'complete')

    def test_unknown_and_legacy_schema(self):
        for v in (99, 1):
            docs = both()
            docs[D272]['schema_version'] = v
            self.assertCatalogError(docs, 'schema_version')

    def test_repeated_json_field(self):
        text = json.dumps(doc(D272))
        text = text.replace('"status": "partial"', '"status": "partial", "status": "complete"', 1)
        self.assertCatalogError({D265: doc(D265)}, 'repeated', raw={D272: text})

    def test_malformed_json_and_field_types(self):
        self.assertCatalogError({D265: doc(D265)}, D272, raw={D272: '{"kind": '})
        docs = both()
        docs[D272]['runtime'] = 'x'
        self.assertCatalogError(docs, D272)
        text = json.dumps(doc(D272) | {'extra': float('nan')})
        self.assertCatalogError({D265: doc(D265)}, 'NaN', raw={D272: text})

    def test_filename_key_mismatch(self):
        docs = both()
        docs['ios-27.2-other'] = docs.pop(D272)
        self.assertCatalogError(docs, 'file name')

    def test_duplicate_build_under_another_setup_key(self):
        docs = both()
        dup = copy.deepcopy(docs[D265])
        dup['key'] = 'ios-26.5-23F77-copy'
        del dup['default']
        dup['runtime']['cache_key'] = 'ios-26.5-23F77-copy-arm64'
        dup['pins']['additions']['source_full_receipt_sha256'] = 'f' * 64
        docs['ios-26.5-23F77-copy'] = dup
        self.assertCatalogError(docs, 'build')

    def test_duplicate_build_across_architectures(self):
        docs = both()
        docs[D272]['runtime']['build'] = docs[D265]['runtime']['build']
        docs[D272]['runtime']['arch'] = 'x86_64'
        self.assertCatalogError(docs, 'runtime build')

    def test_setup_key_cannot_shadow_a_descriptor_key(self):
        docs = both()
        docs[D272]['runtime']['cache_key'] = D265
        self.assertCatalogError(docs, 'setup key')

    def test_nested_malformed_types_report_the_field(self):
        for path, bad in (
                (('runtime', 'arch'), []),
                (('runtime', 'archive', 'sha256'), 10**63),
                (('runtime', 'archive', 'bytes'), True),
                (('runtime', 'manifest'), 'invalid'),
                (('patch_anchors', 0, 'offset_hint'), 'invalid'),
                (('patch_anchors', 0, 'id'), []),
                (('daemons', 'default_route', 0, 'service'), {}),
                (('audit', 'version_patterns', 0), 1),
                (('status',), {})):
            with self.subTest(path=path):
                docs = both()
                field = docs[D265]
                for part in path[:-1]:
                    field = field[part]
                field[path[-1]] = bad
                self.assertCatalogError(docs, str(path[-1] if isinstance(path[-1], str) else path[-2]))

    def test_duplicate_manifest_digest(self):
        docs = both()
        m = docs[D265]['runtime']['manifest']['sha256']
        docs[D272]['runtime']['manifest']['sha256'] = m
        docs[D272]['pins']['base_layer']['full_manifest_sha256'] = m
        docs[D272]['pins']['additions']['source_full_manifest_sha256'] = m
        self.assertCatalogError(docs, 'manifest')

    def test_cli_reader_uses_the_same_rules(self):
        docs = both()
        docs[D265]['schema_version'] = 99
        cat = Catalog(self, docs)
        fr = load('fr_cat', TOOLS / 'frostline_runtimes.py')
        fr.DESCRIPTORS = cat.dir
        fr.loader.cache_clear()
        fr.default_descriptor.cache_clear()
        with self.assertRaises(SystemExit) as cm:
            fr.default_setup_key()
        self.assertIn('schema_version', str(cm.exception))
        self.assertIn('runtime catalog error', fr.default_label())   # display-only diagnosis, never a crash


class R2CompleteRowsCarryEveryPin(unittest.TestCase):
    def problems(self, d):
        rd = load('rd_r2', RUNTIMES / 'runtime_descriptor.py')
        return rd.validate_descriptor(d)

    def test_complete_rejects_null_or_missing_receipts(self):
        for field in ('source_full_receipt_sha256', 'trampolines_receipt_sha256'):
            for mutate in ('null', 'drop'):
                d = doc(D265)
                if mutate == 'null':
                    d['pins']['additions'][field] = None
                else:
                    del d['pins']['additions'][field]
                self.assertTrue(any(field in p for p in self.problems(d)), (field, mutate))

    def test_complete_requires_additions(self):
        d = doc(D265)
        del d['pins']['additions']
        self.assertTrue(any('pins.additions' in p for p in self.problems(d)))

    def test_dmg_bytes_required(self):
        for bad in (None, 0, 'x'):
            d = doc(D265)
            if bad is None:
                del d['runtime']['archive']['dmg_bytes']
            else:
                d['runtime']['archive']['dmg_bytes'] = bad
            self.assertTrue(any('dmg_bytes' in p for p in self.problems(d)), bad)

    def test_partial_keeps_its_null_receipts(self):
        self.assertEqual(self.problems(doc(D272)), [])


class R3SealedCatalog(unittest.TestCase):
    def test_seal_records_and_checks_the_catalog(self):
        seal = load('seal_r3', REPO / 'canon/stack/seal.py')
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'runtimes'
            shutil.copytree(RUNTIMES, root, ignore=shutil.ignore_patterns('tests', '__pycache__'))
            recorded = seal.tree(root)
            self.assertEqual(seal.runtimes_problems(recorded, root), [])
            (root / (D272 + '.json')).write_text((root / (D272 + '.json')).read_text().replace('"opt-in"', '"complete"'))
            self.assertTrue(seal.runtimes_problems(recorded, root))
            shutil.copy(RUNTIMES / (D272 + '.json'), root)
            (root / 'runtime_descriptor.py').unlink()
            self.assertTrue(any('missing' in p for p in seal.runtimes_problems(recorded, root)))
            shutil.copy(RUNTIMES / 'runtime_descriptor.py', root)
            (root / 'ios-99.0-99A1.json').write_text('{}')
            self.assertTrue(any('not sealed' in p for p in seal.runtimes_problems(recorded, root)))
        src = (REPO / 'canon/stack/seal.py').read_text()
        self.assertIn("'runtimes_files'", src)

    def test_stack_layout_catalog_wins_over_a_provider_checkout(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t)
            inputs = c / 'frostline/runtime/ui-runtime-inputs'
            inputs.mkdir(parents=True)
            shutil.copy(INPUTS / 'runtime_pins.py', inputs)
            (c / 'stack/tools').mkdir(parents=True)
            shutil.copytree(RUNTIMES, c / 'stack/runtimes', ignore=shutil.ignore_patterns('tests', '__pycache__'))
            stray = c / 'frostline/canon/stack/runtimes'
            shutil.copytree(RUNTIMES, stray, ignore=shutil.ignore_patterns('tests', '__pycache__'))
            (stray / (D265 + '.json')).write_text('{}')     # a provider-tree catalog must never be read
            pins = load('pins_r3', inputs / 'runtime_pins.py')
            self.assertEqual(pins.CATALOG, (c / 'stack/runtimes').resolve())
            self.assertIn('23F77', pins.MANIFESTS)
            again = load('pins_r3_again', inputs / 'runtime_pins.py')   # as a start does, for each module that needs the pins
            self.assertIs(again.RD, pins.RD)
            (c / 'stack/runtimes' / (D265 + '.json')).unlink()   # a folder that changed is read again
            with self.assertRaises(pins.RD.DescriptorError):
                load('pins_r3_changed', inputs / 'runtime_pins.py')
            own = load('pins_r3_own', INPUTS / 'runtime_pins.py')   # and another layout's catalog is another module
            self.assertIsNot(own.RD, pins.RD)
            self.assertEqual(Path(own.RD.__file__).parent, RUNTIMES)

    def test_kit_verifier_checks_the_exact_catalog_inventory(self):
        kit = load('kit_verify_r3', TOOLS / 'kit_verify.py')
        with tempfile.TemporaryDirectory() as t:
            kit.HOME = Path(t)
            root = kit.HOME / 'stack/runtimes'
            root.mkdir(parents=True)
            files = {}
            for name in ('runtime_descriptor.py', D265 + '.json', D272 + '.json'):
                p = shutil.copy(RUNTIMES / name, root)
                files['stack/runtimes/' + name] = kit.sha(p)
            self.assertEqual(kit.runtime_catalog_problems(files), [])
            extra = root / 'ios-99.0-99A1.json'
            extra.write_text('{}')
            self.assertIn('not sealed: stack/runtimes/' + extra.name, kit.runtime_catalog_problems(files))
            extra.unlink()
            del files['stack/runtimes/runtime_descriptor.py']
            self.assertTrue(kit.runtime_catalog_problems(files))
            files = {'stack/runtimes/runtime_descriptor.py': 'unused',
                     'stack/runtimes/subfolder/' + D265 + '.json': 'unused'}
            self.assertTrue(any('missing' in p for p in kit.runtime_catalog_problems(files)))

    def test_kit_requires_the_catalog_members(self):
        src = (REPO / 'canon/stack/kit/install.sh').read_text()
        self.assertIn('./stack/runtimes/runtime_descriptor.py', src)
        kit = (REPO / 'canon/stack/kit/make_kit412.py').read_text()
        self.assertIn('check_catalog', kit)


class R4ExplicitPartialSetup(unittest.TestCase):
    def setUp(self):
        sys.argv = ['frostline_setup']
        self.S = load('setup_r4', TOOLS / 'frostline_setup.py')
        self.S.STATUS = self.S.STATUS | {'ios-27.2-24B8117-arm64': 'partial'}   # as a runtime that this kit holds as data only
        rows = self.S.BUILDS
        self.S.BUILDS = rows | {'ios-27.2-24B8117-arm64': rows['ios-27.2-24B8117-arm64'] | {'status': 'partial'}}

    def test_unstaged_manifest_is_unavailable_before_fetch(self):
        with tempfile.TemporaryDirectory() as t:
            self.S.SETUP_DATA = Path(t)
            row = dict(self.S.BUILDS['ios-27.2-24B8117-arm64'], inventory_sha256=None)   # as a runtime nobody measured yet
            with self.assertRaises(self.S.SetupError) as cm:
                self.S.require_available(row)
            self.assertIn('not available in this kit', str(cm.exception))
            (Path(t) / 'manifests').mkdir()
            (Path(t) / row['manifest']).write_bytes(b'x')
            self.S.require_available(row)

    def test_partial_setup_is_data_only(self):
        self.assertTrue(self.S.data_only('ios-27.2-24B8117-arm64'))
        self.assertFalse(self.S.data_only(self.S.DEFAULT_KEY))

    def test_partial_setup_publishes_only_the_layer(self):
        key = 'ios-27.2-24B8117-arm64'
        row = dict(self.S.BUILDS[key], inventory_sha256=None)   # as a runtime nobody measured yet: only a manifest can check it
        for default_present in (False, True):
            with self.subTest(default_present=default_present), tempfile.TemporaryDirectory() as t:
                root = Path(t)
                manifest = root / row['manifest']
                manifest.parent.mkdir()
                machine = root / 'machine.json'
                if default_present:
                    machine.write_text('{"active": "23F77"}')
                ui = MagicMock()   # ui.stage(...) is a context manager (setup's stages)
                ui.elapsed.return_value = 0.0
                with (patch.dict('os.environ', {'FROSTLINE_HOME': t, 'FROSTLINE_STATE': t}),
                      patch.dict(sys.modules, {'frostline_ui': Mock(UI=Mock(return_value=ui))}),
                      patch.object(self.S, 'SETUP_DATA', root),
                      patch.object(self.S, 'free_bytes', return_value=10**12),
                      patch.dict(self.S.BUILDS, {key: row}),
                      patch.object(self.S, '_fetch', return_value=Mock(   # the download route (frostline_fetch)
                          run_setup_stream=Mock(return_value={'key': key, 'complete': True}),
                          Fallback=type('Fallback', (Exception,), {}))) as route,
                      patch.object(self.S, 'start_lab2_check'),
                      patch.object(self.S, 'refresh_base_layer_custody'),
                      patch.object(self.S, 'derive_with_progress') as derive,
                      patch.object(self.S, 'gc_views_after_derive') as gc,
                      patch.object(self.S, 'prewarm') as prewarm):
                    args = ['--key', key, '--cache-dir', t, '--json', '--quiet']
                    publish = route.return_value.run_setup_stream
                    self.assertEqual(self.S.main(args), 2)
                    publish.assert_not_called()
                    manifest.touch()
                    self.assertEqual(self.S.main(args), 0)
                    publish.assert_called_once()
                    derive.assert_not_called()
                    gc.assert_not_called()
                    prewarm.assert_not_called()
                    self.assertEqual(ui.result.call_args.args[0]['descriptor_status'], 'partial')
                if default_present:
                    self.assertEqual(machine.read_text(), '{"active": "23F77"}')
                else:
                    self.assertFalse(machine.exists())

    def said(self, status, *args, already=False, key='ios-27.2-24B8117-arm64'):
        """What setup prints for KEY with that status: (before the first byte is fetched, on stderr; the result, on stdout)."""
        before = []
        prov = {'key': key, 'complete': True, 'files': 3, 'already': already}
        sys.path.insert(0, str(TOOLS))
        self.addCleanup(sys.path.remove, str(TOOLS))
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            if already:
                (Path(t) / 'layer').mkdir()
                (Path(t) / 'runtimes').mkdir()
                (Path(t) / 'runtimes' / (key + '.setup.json')).write_text('{}')
            route = Mock(run_setup_stream=Mock(side_effect=lambda *a: before.append(err.getvalue()) or prov), Fallback=type('Fallback', (Exception,), {}))
            with (patch.dict('os.environ', {'FROSTLINE_HOME': t, 'FROSTLINE_STATE': t, 'FROSTLINE_OUTPUT': 'human'}),
                  patch.dict(self.S.STATUS, {key: status}),
                  patch.object(self.S, '_fetch', return_value=route),
                  patch.object(self.S, 'layer_dir', return_value=Path(t) / 'layer'),
                  patch.object(self.S, 'free_bytes', return_value=10**12),
                  patch.object(self.S, 'already_set_up', return_value=prov),
                  patch.object(self.S, 'installer_command', return_value=None),
                  patch.object(self.S, 'image_layer'),
                  patch.object(self.S, 'start_lab2_check'),
                  patch.object(self.S, 'refresh_base_layer_custody', return_value={}),
                  patch.object(self.S, 'derive_with_progress', return_value={}),
                  patch.object(self.S, 'gc_views_after_derive', return_value={})):
                self.assertEqual(self.S.main(['--key', key, '--cache-dir', t, *args]), 0, err.getvalue())
        self.assertEqual(len(before), 0 if already else 1)
        return before[0] if before else '', out.getvalue()

    def test_setup_says_before_the_download_that_the_runtime_does_not_start(self):
        for args in ((), ('--json',)):   # an agent reads stderr too
            with self.subTest(args=args):
                before = self.said('partial', *args)[0]
                self.assertIn('iOS 27.2 is only laid down as data, this kit cannot start it yet. For a runtime that starts apps: frostline setup\n', before)
                self.assertNotIn('Frostline needs', before)
        before = self.said('opt-in')[0]
        self.assertIn("This gets Apple's iOS 27.2", before)   # somebody asked for it; what Frostline needs is iOS 26.5
        self.assertNotIn('cannot start', before)

    def test_setup_ends_without_a_next_step_for_a_runtime_that_does_not_start(self):
        for already, end in ((False, 'iOS 27.2 is laid down as data, this kit cannot start it yet  ('), (True, 'cannot start it yet. Nothing to do.\n')):
            with self.subTest(already=already):
                out = self.said('partial', already=already)[1]
                self.assertIn(end, out)
                for word in ('Next', 'frostline up', 'is ready', 'is set up'):
                    self.assertNotIn(word, out)
                out = self.said('opt-in', already=already)[1]
                self.assertIn('is set up. Nothing to do.' if already else 'iOS 27.2 is ready', out)
                self.assertRegex(out, r'  iOS 27\.2 is early, some things do not work on it yet\. iOS 26\.5 stays the default\.\n  Next: +frostline up settings --runtime 27\.2\n')
                self.assertNotIn('cannot start', out)
        self.assertEqual(json.loads(self.said('partial', '--json')[1])['note'], self.S.DATA_ONLY)
        self.assertNotIn('note', json.loads(self.said('opt-in', '--json')[1]))

    def test_a_runtime_that_is_only_laid_down_is_told_nothing_of_a_shared_cache(self):
        with patch.object(self.S, 'kick_shared_cache', return_value={'state': 'unavailable', 'note': 'no room'}) as asked:
            for status in ('partial', 'opt-in'):   # no phone starts on it; one beside the default brings its own cache, or starts without
                for already in (False, True):
                    with self.subTest(status=status, already=already):
                        self.assertNotIn('cache', self.said(status, already=already)[1])
            asked.assert_not_called()
            out = self.said('complete', already=True, key=self.S.DEFAULT_KEY)[1]   # the one that phones start on is told
            self.assertIn('is set up.\n  Phones work here', out)
            self.assertIn('Why: no room', out)

    def test_list_says_which_runtime_does_not_start(self):
        key = 'ios-27.2-24B8117-arm64'
        for status, told in (('partial', ' · laid down as data, this kit cannot start it yet: --runtime 27.2'), ('opt-in', ' · early, some things do not work on it yet: --runtime 27.2')):
            with self.subTest(status=status), patch.dict(self.S.STATUS, {key: status}), patch.dict('os.environ', {'FROSTLINE_OUTPUT': 'human'}):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(self.S.main(['--list']), 0)
                default, other, duo = out.getvalue().splitlines()
                self.assertTrue(duo.startswith('ios-27.2-duo-24B91016s-arm64  iOS 27.2-duo (24B91016s)') and duo.endswith(' · early, some things do not work on it yet: --runtime 27.2-duo'), duo)
                self.assertTrue(other.endswith(told), other)
                self.assertTrue(default.endswith(' download'), default)
                self.assertEqual(self.S.list_rows()[key].get('note'), self.S.DATA_ONLY if status == 'partial' else None)
        self.assertNotIn('note', self.S.list_rows()[self.S.DEFAULT_KEY])

    def test_list_and_status_carry_structured_status(self):
        rows = self.S.list_rows()
        self.assertEqual(rows['ios-27.2-24B8117-arm64']['status'], 'partial')
        self.assertEqual(rows[self.S.DEFAULT_KEY]['status'], 'complete')
        self.assertIn('available', rows[self.S.DEFAULT_KEY])


class R5OneDefaultForEverySelector(unittest.TestCase):
    def setUp(self):
        sys.argv = ['frostline_setup']
        self.S = load('setup_r5', TOOLS / 'frostline_setup.py')

    def test_omitted_selectors_use_the_descriptor_default(self):
        ns = argparse.Namespace(key=None, build=None, arch=None)
        self.assertEqual(self.S.select(ns)[0], self.S.DEFAULT_KEY)
        self.S.DEFAULT_KEY = 'ios-27.2-24B8117-arm64'     # a different default: setup follows it as derive and APFS do
        self.assertEqual(self.S.select(ns)[0], 'ios-27.2-24B8117-arm64')
        self.assertEqual(self.S.select(argparse.Namespace(key=None, build='23F77', arch='arm64'))[0], 'ios-26.5-23F77-arm64')

    def test_arch_without_build_filters_the_default_build(self):
        with self.assertRaises(self.S.SetupError):
            self.S.select(argparse.Namespace(key=None, build=None, arch='x86_64'))

    def test_parser_has_no_literal_build_default(self):
        self.assertNotIn("'--build', default='23F77'", (TOOLS / 'frostline_setup.py').read_text())

    def test_legacy_base_layer_module_keeps_its_own_manifest(self):
        legacy = argparse.Namespace(FULL_MANIFEST=self.S.BUILDS['ios-26.5-23F77-arm64']['manifest_sha256'])
        self.S.DEFAULT_KEY = 'ios-27.2-24B8117-arm64'
        self.assertEqual(self.S.layer_manifest_pin(legacy, '23F77'), legacy.FULL_MANIFEST)
        self.assertIsNone(self.S.layer_manifest_pin(legacy, '24B8117'))


class R6CustodyRefreshIdentity(unittest.TestCase):
    def test_refresh_uses_the_writer_identity(self):
        blc = load('blc_r6', INPUTS / 'base_layer_cache.py')
        bl = load('bl_r6', INPUTS / 'base_layer.py')
        path = INPUTS / 'base_layer.py'
        with tempfile.TemporaryDirectory() as layer:
            (Path(layer) / 'receipt.json').write_text('{"runtime_build": "23F77"}')
            writer = blc.custody_modules(bl, path, layer)
            self.assertEqual(writer[0], blc._module_id(bl, path, layer))
        self.assertNotEqual(writer[0], blc._sha(path))      # the pins digest is part of the identity
        src = (TOOLS / 'frostline_setup.py').read_text()
        self.assertIn('blc.custody_modules(', src)
        self.assertNotIn('mods = (blc._sha(launch_module), blc._sha(blc.__file__))', src)


class R7ViewKeyCoversPins(unittest.TestCase):
    def test_pins_change_the_view_key(self):
        vc = load('vc_r7', INPUTS / 'view_cache.py')
        args = (INPUTS / 'resource_view.py', {'a': 1}, '/r', 'tree', None, None, '/x/n-1/p')
        k1, d1 = vc.key(*args)
        self.assertIn('view_pins', d1)
        vc._view_pins = lambda view_source, install_args: 'changed'
        k2, _ = vc.key(*args)
        self.assertNotEqual(k1, k2)


class KeysTakeTheirOwnRuntimesPins(unittest.TestCase):
    """A view of 0.6 GB and the check of 727,770 entries are kept under a key that holds the pins they were checked against. The pins of
    another runtime are none of theirs: a new one for 27.x must not cost every 26.5 machine both."""

    def keys(self, catalog: Path) -> dict:
        """{build: (the view's key, the base layer's module identity)} with the descriptors in CATALOG"""
        inputs = catalog.parents[2] / 'runtime/ui-runtime-inputs'
        vc, blc = load('vc_own', inputs / 'view_cache.py'), load('blc_own', inputs / 'base_layer_cache.py')
        bl, keys = load('bl_own', inputs / 'base_layer.py'), {}
        for build in ('23F77', '24B8117'):
            tree = catalog.parents[2] / build
            tree.mkdir(exist_ok=True)
            (tree / 'receipt.json').write_text(json.dumps({'runtime_build': build}))
            view, _ = vc.key(inputs / 'resource_view.py', {'directory': tree, 'glyph_directory': None, 'digest': 'x'}, '/r', 'tree', None, None, '/x/n-1/p')
            keys[build] = view, blc._module_id(bl, inputs / 'base_layer.py', tree)
        return keys

    def test_a_pin_of_one_runtime_changes_no_key_of_another(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            catalog = root / 'canon/stack/runtimes'
            shutil.copytree(RUNTIMES, catalog, ignore=shutil.ignore_patterns('tests', '__pycache__'))
            shutil.copytree(INPUTS, root / 'runtime/ui-runtime-inputs', ignore=shutil.ignore_patterns('test_*', '__pycache__'))
            before = self.keys(catalog)
            self.assertNotEqual(before['23F77'], before['24B8117'])

            def after(name: str, group: str, field: str) -> list:
                """which of (26.5's view, 26.5's layer, 27.2's view, 27.2's layer) keep their key when NAME's pins.GROUP.FIELD is another"""
                file = catalog / (name + '.json')
                old = file.read_text()
                d = json.loads(old)
                value = d['pins'][group].get(field)   # none: 27.2's fingerprint is not pinned yet, and will be
                d['pins'][group][field] = 'e' * 64
                text = json.dumps(d)
                file.write_text(text.replace(value, 'e' * 64) if value else text)   # wherever the descriptor names it
                now = self.keys(catalog)
                file.write_text(old)
                return [a == b for build in ('23F77', '24B8117') for a, b in zip(before[build], now[build], strict=True)]
            self.assertEqual(after(D272, 'font', 'sha256'), [True, True, False, True])
            self.assertEqual(after(D272, 'base_layer', 'full_manifest_sha256'), [True, True, False, False])
            self.assertEqual(after(D272, 'base_layer', 'inventory_sha256'), [True, True, True, False])
            self.assertEqual(after(D265, 'base_layer', 'inventory_sha256'), [True, False, True, True])
            self.assertEqual(after(D265, 'additions', 'trampolines_receipt_sha256'), [False, True, True, True])


class R8OneRuntimeIdentity(unittest.TestCase):
    def test_relabelled_and_partial_records_are_refused(self):
        a = doc(D265)['pins']['additions']
        ok = {'runtime_version': '26.5', 'runtime_build': '23F77',
              'source_full_manifest_sha256': a['source_full_manifest_sha256'], 'source_full_receipt_sha256': a['source_full_receipt_sha256']}
        relabelled = dict(ok, runtime_version='27.2', runtime_build='24B8117')
        p = doc(D272)['pins']['additions']
        genuine = {'runtime_version': '27.2', 'runtime_build': '24B8117',
                   'source_full_manifest_sha256': p['source_full_manifest_sha256'], 'source_full_receipt_sha256': None}
        for name in ('resource_view', 'textinputui'):
            m = load(name + '_r8', INPUTS / (name + '.py'))
            self.assertTrue(m._pinned_runtime(ok), name)
            self.assertFalse(m._pinned_runtime(relabelled), name)
            self.assertFalse(m._pinned_runtime(genuine), name)


if __name__ == '__main__':
    unittest.main()
