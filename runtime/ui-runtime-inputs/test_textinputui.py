"""Synthetic 240-node bundle tests. No Apple bytes and no native execution."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

import test_resource_view as fixtures
from test_resource_view import digest, receipt, snapshot, write, resource_view

T = resource_view.textinputui


NEEDS = Path(__file__).resolve().parents[1] / 'arm-workqueue/incremental_admission.py'
MISSING = ('needs runtime/arm-workqueue/incremental_admission.py (the launcher loads it): added in 868f9ba49 on '
           'tooling/r32-ship-incremental-admission, never merged into main')


class TextInputUITests(unittest.TestCase):
    def setUp(self):
        old_umask = os.umask(0o022)   # the fixture's trees are compared by mode: not the caller's umask (0002 on a developer box)
        self.addCleanup(os.umask, old_umask)
        # Reuse the existing owned resource fixtures without inheriting its tests.
        self.fixture = fixtures.ResourceViewTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.work, self.base = self.fixture.work, self.fixture.base
        self.directory = self.work / 'textinputui'
        bundle = self.directory / 'bundle'
        bundle.mkdir(parents=True)
        bundle.chmod(0o755)
        root = T.RUNTIME_PREFIX + T.FRAMEWORK
        rows = [dict(path=root, type='dir', mode=0o40755, uid=0, gid=0, nlink=74, mtime_ns=123)]
        for n in range(57):
            (bundle / ('d%02d' % n)).mkdir(mode=0o755)
            rows.append(dict(path=root + '/d%02d' % n, type='dir', mode=0o40755,
                             uid=0, gid=0, nlink=2, mtime_ns=123))
        data = {}
        files = ['TextInputUI', 'Info.plist'] + ['d%02d/f%03d' % (n % 57, n) for n in range(168)]
        for name in files + ['h%02d' % n for n in range(12)]:
            payload = ('SYNTHETIC TEXTINPUTUI ' + name).encode()
            data[name] = payload
            mode = 0o755 if name == 'TextInputUI' else 0o644
            write(bundle / name, payload, mode)
            entry = dict(path=root + '/' + name, type='file', mode=0o100000 | mode,
                         sha256=digest(payload), size=len(payload), uid=0, gid=0, mtime_ns=123, nlink=1)
            if name.startswith('h'):
                entry.update(type='hardlink', nlink=4000,
                             target=T.RUNTIME_PREFIX + 'Library/Other.bundle/external-original-role')
            rows.append(entry)
        rows.sort(key=lambda r: r['path'])
        self.rows = rows
        self.receipt = dict(kind='pinned-runtime-additive-framework-input', runtime_version='26.5', runtime_build='23F77',
                            source_full_manifest_sha256=T.FULL_MANIFEST, source_full_receipt_sha256=T.FULL_RECEIPT,
                            framework_relative=T.FRAMEWORK, consumer=T.CONSUMER, source_entries=rows,
                            source_entries_sha256=digest(T.canonical(rows)), binary_sha256=digest(data['TextInputUI']), normalization=T.NORMALIZATION)
        self.digest = receipt(self.directory / 'receipt.json', self.receipt)
        write(self.base / T.CONSUMER['path'][len(T.RUNTIME_PREFIX):], b'SYNTHETIC UIKIT CONSUMER', 0o755)
        pins = patch.multiple(T, ENTRIES_SHA=self.receipt['source_entries_sha256'],
                              FILE_BYTES=sum(len(v) for v in data.values()),
                              BINARY_SHA=digest(data['TextInputUI']), BINARY_SIZE=len(data['TextInputUI']),
                              CONSUMER=dict(T.CONSUMER, sha256=digest(b'SYNTHETIC UIKIT CONSUMER')))
        pins.start()
        self.addCleanup(pins.stop)
        self.receipt['consumer'] = T.CONSUMER
        self.digest = receipt(self.directory / 'receipt.json', self.receipt)

    def install(self, glyph=False, icu=False):
        kwargs = dict(textinputui_directory=self.directory, textinputui_digest=self.digest)
        if glyph:
            kwargs.update(glyph_directory=self.fixture.glyph, glyph_digest=self.fixture.glyph_digest)
        if icu:
            kwargs.update(icu_directory=self.fixture.icu, icu_digest=self.fixture.icu_digest)
        return resource_view.install(self.fixture.font, self.fixture.font_digest, self.fixture.prefix(), self.base, **kwargs)

    def test_all_240_nodes_independent_and_readonly_in_view_with_or_without_glyphs(self):
        for glyph in (False, True):
            with self.subTest(glyph=glyph):
                before, source = snapshot(self.base), snapshot(self.directory)
                record = self.install(glyph=glyph, icu=True)
                self.assertEqual(len(record['textinputui_bundle']['copies']), 240)
                self.assertEqual(len(record['image_copies']), 3)
                self.assertEqual(record['dyld_root'], record['view_root'])
                self.assertEqual(before, snapshot(self.base))
                self.assertEqual(source, snapshot(self.directory))
                for node in record['textinputui_bundle']['copies']:
                    a, b = node['source_identity'], node['installed']['identity']
                    self.assertNotEqual((a['device'], a['inode']), (b['device'], b['inode']))
                    self.assertEqual(b['mode'], 0o40700 if node['relative'] in ('.', *('d%02d' % n for n in range(57)))
                                     else 0o100555 if node['relative'] == 'TextInputUI' else 0o100444)
                    if node['relative'] not in ('.', *('d%02d' % n for n in range(57))):
                        self.assertEqual(b['nlink'], 1)
                self.assertTrue(resource_view.after(record)['resource_view_unchanged'])

    def test_matching_base_subset_is_preserved_and_never_linked(self):
        base_bundle = self.base / T.FRAMEWORK
        for name in ('Info.plist', 'd00/f000'):
            write(base_bundle / name, (self.directory / 'bundle' / name).read_bytes())
        before = snapshot(base_bundle)
        record = self.install()
        self.assertEqual(before, snapshot(base_bundle))
        self.assertTrue(resource_view.after(record)['resource_view_unchanged'])
        write(base_bundle / 'Info.plist', b'DIFFERENT')
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_matching_full_base_remains_unchanged_and_installed_files_never_alias_it(self):
        shutil.copytree(self.directory / 'bundle', self.base / T.FRAMEWORK)
        before = snapshot(self.base)
        record = self.install()
        self.assertEqual(before, snapshot(self.base))
        for copy in record['textinputui_bundle']['copies']:
            installed = Path(copy['destination']).stat()
            base = (self.base / T.FRAMEWORK / copy['relative']).stat()
            self.assertNotEqual((installed.st_dev, installed.st_ino), (base.st_dev, base.st_ino))
        resource_view.after(record)

    def test_rejects_base_collisions_extra_nodes_and_unpinned_consumer_before_view(self):
        for case in ('different', 'extra', 'link', 'consumer'):
            with self.subTest(case=case):
                base_bundle = self.base / T.FRAMEWORK
                if base_bundle.exists():
                    shutil.rmtree(base_bundle)
                if case == 'different':
                    write(base_bundle / 'Info.plist', b'WRONG')
                elif case == 'extra':
                    write(base_bundle / 'unsupported', b'EXTRA')
                elif case == 'link':
                    base_bundle.symlink_to(self.directory / 'bundle', target_is_directory=True)
                else:
                    write(self.base / T.CONSUMER['path'][len(T.RUNTIME_PREFIX):], b'WRONG')
                prefix = self.fixture.prefix()
                with self.assertRaises(AssertionError):
                    resource_view.install(self.fixture.font, self.fixture.font_digest, prefix, self.base,
                                          textinputui_directory=self.directory, textinputui_digest=self.digest)
                self.assertFalse((prefix / 'runtime-resources').exists())
                if base_bundle.is_symlink():
                    base_bundle.unlink()

    def test_input_exact_inventory_modes_links_hashes_and_missing_nodes(self):
        for case in ('extra-root', 'extra-bundle', 'missing', 'symlink', 'hardlink', 'mode', 'hash', 'root-link'):
            with self.subTest(case=case):
                directory = self.work / ('input-' + case)
                shutil.copytree(self.directory, directory)
                target = directory / 'bundle/Info.plist'
                if case.startswith('extra'):
                    write(directory / ('other' if case == 'extra-root' else 'bundle/other'), b'EXTRA')
                elif case == 'missing':
                    target.unlink()
                elif case == 'symlink':
                    target.unlink(); target.symlink_to(self.directory / 'bundle/Info.plist')
                elif case == 'hardlink':
                    target.unlink(); os.link(self.directory / 'bundle/Info.plist', target)
                elif case == 'mode':
                    target.chmod(0o600)
                elif case == 'hash':
                    target.write_bytes(b'x' * target.stat().st_size)
                else:
                    alias = self.work / 'input-root-alias'; alias.symlink_to(directory, target_is_directory=True); directory = alias
                try:
                    with self.assertRaises(AssertionError):
                        T.verify(directory, self.digest)
                finally:
                    if case == 'hardlink':
                        target.unlink()

    def test_receipt_original_rows_chain_and_paths_cannot_be_resealed_by_caller(self):
        for field in ('source_entries', 'source_full_manifest_sha256', 'source_full_receipt_sha256',
                      'consumer', 'framework_relative', 'binary_sha256', 'source_entries_sha256'):
            with self.subTest(field=field):
                r = json.loads(json.dumps(self.receipt))
                if field == 'source_entries':
                    r[field][1]['path'] = T.RUNTIME_PREFIX + T.FRAMEWORK + '/../escape'
                    r['source_entries_sha256'] = digest(T.canonical(r[field]))
                else:
                    r[field] = {} if field == 'consumer' else 'wrong'
                pin = receipt(self.directory / 'receipt.json', r)
                with self.assertRaises((AssertionError, ValueError)):
                    T.verify(self.directory, pin)
        receipt(self.directory / 'receipt.json', self.receipt)
        with self.assertRaises(AssertionError):
            T.verify(self.directory, '0' * 64)

    def test_after_rechecks_source_destination_metadata_inventory_and_copy_records(self):
        for case in ('source-bytes', 'source-replaced', 'receipt-replaced', 'installed-bytes', 'installed-mode',
                     'installed-link', 'installed-extra', 'installed-replaced', 'copies-missing'):
            with self.subTest(case=case):
                record = self.install()
                source = self.directory / ('receipt.json' if case == 'receipt-replaced' else 'bundle/Info.plist')
                target = Path(record['view_root']) / T.FRAMEWORK / 'Info.plist'
                if case in ('source-replaced', 'receipt-replaced', 'installed-replaced'):
                    path = source if case != 'installed-replaced' else target
                    saved = path.read_bytes(); mode = path.stat().st_mode & 0o777
                    temporary = path.with_name(path.name + '.replacement')
                    write(temporary, saved, mode); os.replace(temporary, path)
                elif case == 'source-bytes':
                    source.write_bytes(b'x' * source.stat().st_size)
                elif case == 'installed-bytes':
                    target.chmod(0o644); target.write_bytes(b'x' * target.stat().st_size); target.chmod(0o444)
                elif case == 'installed-mode':
                    target.chmod(0o644)
                elif case == 'installed-link':
                    target.unlink(); target.symlink_to(source)
                elif case == 'installed-extra':
                    write(target.parent / 'unexpected', b'EXTRA')
                else:
                    record['textinputui_bundle']['copies'].pop()
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                # A fresh input fixture is needed only after source damage.
                if case == 'source-bytes':
                    write(source, b'SYNTHETIC TEXTINPUTUI Info.plist')

    def test_pairs_and_shared_icu_refuse_before_view_creation(self):
        for kwargs in (dict(textinputui_directory=self.directory), dict(textinputui_digest=self.digest),
                       dict(textinputui_directory=self.directory, textinputui_digest=self.digest, icu_shared=True)):
            prefix = self.fixture.prefix()
            with self.assertRaises(AssertionError):
                resource_view.install(self.fixture.font, self.fixture.font_digest, prefix, self.base, **kwargs)
            self.assertFalse((prefix / 'runtime-resources').exists())

    @unittest.skipUnless(NEEDS.is_file(), MISSING)
    def test_app_cli_validates_pairs_font_dependency_and_copy_only(self):
        spec = importlib.util.spec_from_file_location('tui_app_cli', Path(__file__).parent.parent / 'demoapp-launch/run.py')
        cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
        required = ['run.py', '--core-record', 'unused', '--core-sha256', 'unused', '--app-directory', 'unused',
                    '--runtime-composition', 'unused', '--runtime-receipt', 'unused']
        pair = ['--textinputui-input', 'unused', '--textinputui-receipt', 'unused']
        font = ['--font-input', 'unused', '--font-receipt', 'unused']
        shared = ['--icu-input', 'unused', '--icu-receipt', 'unused', '--glyph-input', 'unused',
                  '--glyph-receipt', 'unused', '--software-display', '--icu-shared']
        for args, message in ((pair[:2], 'required together'), (pair[2:], 'required together'),
                              (pair, 'requires the font resource view'), (pair + font + shared, 'not qualified')):
            with self.subTest(args=args), patch.object(sys, 'argv', required + args), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as stopped:
                    cli.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(message, errors.getvalue())


if __name__ == '__main__':
    unittest.main()
