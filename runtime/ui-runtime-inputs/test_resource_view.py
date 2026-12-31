"""Owned synthetic filesystem tests; these contain no Apple resource bytes.

Only this test module replaces explicit production pins with synthetic receipt
and payload hashes. The production verifier has no unpinned test mode.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs.
"""
import hashlib
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('resource_view', Path(__file__).with_name('resource_view.py'))
resource_view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resource_view)
PRODUCTION_GLYPH_RECEIPT = resource_view.GLYPH_RECEIPT
PRODUCTION_IMAGE_HASHES = dict(resource_view.GLYPH_IMAGE_HASHES)
PRODUCTION_EXTRA_FONTS = dict(resource_view.EXTRA_FONTS)
PRODUCTION_ICU_FILES = dict(resource_view.ICU_FILES)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def receipt(path, value):
    data = (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()
    write(path, data, 0o600)
    return digest(data)


def snapshot(directory):
    result = {}
    for parent, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs + files:
            path = Path(parent) / name
            mode = path.lstat().st_mode
            value = os.readlink(path) if stat.S_ISLNK(mode) else digest(path.read_bytes()) if stat.S_ISREG(mode) else None
            result[str(path.relative_to(directory))] = (mode, value, path.lstat().st_nlink)
    return result


def guest_link_target(prefix, guest_parent, target):
    """Synthetic model of the measured vchroot rule, not a native guest probe.

    Bare guest paths clamp '..' at the guest root. Only the explicit Darling
    host-escape prefix denotes an absolute native path outside that root.
    """
    namespace = '/Volumes/SystemRoot'
    if target.startswith(namespace + '/'):
        return Path(target[len(namespace):])
    components = [] if target.startswith('/') else list(PurePosixPath(guest_parent).parts[1:])
    for component in PurePosixPath(target).parts:
        if component == '..':
            if components:
                components.pop()
        elif component not in ('/', '.'):
            components.append(component)
    return prefix.joinpath(*components)




class ResourceViewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name).resolve()
        self.counter = 0
        self.base = self.work / 'base'
        for relative in (
            'System/Library/PrivateFrameworks/SFSymbols.framework/SFSymbols',
            'System/Library/PrivateFrameworks/SFSymbols.framework/Info.plist',
            'System/Library/PrivateFrameworks/Other.framework/Other',
            'System/Library/CoreServices/Other.bundle/Info.plist',
            'System/Library/Fonts/Core/Existing.ttf',
            'usr/lib/dyld_sim',
            'usr/lib/system/libdyld.dylib',
            'usr/lib/libExisting.dylib',
        ):
            write(self.base / relative, ('SYNTHETIC BASE ' + relative).encode())
        for relative in PRODUCTION_IMAGE_HASHES:
            (self.base / relative).chmod(0o555)
        self.image_hashes = {relative: digest((self.base / relative).read_bytes())
                             for relative in PRODUCTION_IMAGE_HASHES}
        self.font_bytes = b'SYNTHETIC FONT, NOT AN APPLE FONT\n'
        self.font = self.work / 'font-input'
        write(self.font / 'SFUI.ttf', self.font_bytes)
        common = {
            'runtime_version': '26.5', 'runtime_build': '23F77',
            'source_full_manifest_sha256': digest(b'SYNTHETIC FULL MANIFEST'),
            'source_full_receipt_sha256': digest(b'SYNTHETIC FULL RECEIPT'),
        }
        font_receipt = dict(common, kind='pinned-runtime-additive-file-input', entry={
            'path': resource_view.RUNTIME_PREFIX + resource_view.RELATIVE,
            'type': 'file', 'mode': 0o100644, 'size': len(self.font_bytes),
            'sha256': digest(self.font_bytes),
        })
        self.font_digest = receipt(self.font / 'receipt.json', font_receipt)
        self.extra_fonts = self.work / 'extra-font-input'
        self.extra_font_bytes = {
            relative: ('SYNTHETIC EXTRA FONT ' + relative).encode()
            for relative in PRODUCTION_EXTRA_FONTS
        }
        self.extra_font_pins = {relative: {'size': len(data), 'sha256': digest(data)}
                                for relative, data in self.extra_font_bytes.items()}
        extra_entries = []
        for relative, data in self.extra_font_bytes.items():
            write(self.extra_fonts / Path(relative).name, data)
            extra_entries.append(dict(path=resource_view.RUNTIME_PREFIX + relative,
                                      type='file', mode=0o100644, size=len(data), sha256=digest(data)))
        self.extra_font_digest = receipt(self.extra_fonts / 'receipt.json',
            dict(common, kind='pinned-runtime-additive-font-input', entries=extra_entries))
        self.icu = self.work / 'icu-input'
        self.icu_bytes = {relative: ('SYNTHETIC ICU DATA ' + relative).encode() for relative in PRODUCTION_ICU_FILES}
        self.icu_pins = {relative: {'mode': PRODUCTION_ICU_FILES[relative]['mode'], 'size': len(data), 'sha256': digest(data)}
                         for relative, data in self.icu_bytes.items()}
        icu_entries = []
        for relative, data in self.icu_bytes.items():
            write(self.icu / Path(relative).name, data)
            icu_entries.append(dict(path=resource_view.RUNTIME_PREFIX + relative, type='file',
                                    mode=PRODUCTION_ICU_FILES[relative]['mode'], size=len(data), sha256=digest(data)))
        self.icu_digest = receipt(self.icu / 'receipt.json',
            dict(common, kind='pinned-runtime-additive-icu-input', entries=icu_entries,
                 consumer=dict(resource_view.ICU_CONSUMER)))
        self.glyph = self.work / 'glyph-input'
        bundle = self.glyph / 'bundle'
        (bundle / '_CodeSignature').mkdir(parents=True)
        bundle.chmod(0o755)
        (bundle / '_CodeSignature').chmod(0o755)
        canonical = resource_view.RUNTIME_PREFIX + resource_view.GLYPH_RELATIVE
        entries = [dict(path=canonical, type='dir', mode=0o40755),
                   dict(path=canonical + '/_CodeSignature', type='dir', mode=0o40755)]
        for name in (
            'Assets.car', 'Info.plist', '_CodeSignature/CodeDirectory',
            '_CodeSignature/CodeRequirements', '_CodeSignature/CodeRequirements-1',
            '_CodeSignature/CodeResources', '_CodeSignature/CodeSignature',
            'categories.plist', 'legacy_flippable.plist', 'name_aliases.strings',
            'name_availability.plist', 'nofill_to_fill.strings',
            'semantic_to_descriptive_name.strings', 'symbol_categories.plist',
            'symbol_order.plist', 'symbol_restrictions.strings', 'symbol_search.plist',
        ):
            data = ('SYNTHETIC COREGlyphs DATA ' + name + '\n').encode()
            write(bundle / name, data)
            entry = dict(path=canonical + '/' + name, type='file', mode=0o100644,
                         size=len(data), sha256=digest(data))
            if name in ('_CodeSignature/CodeRequirements', '_CodeSignature/CodeSignature'):
                entry.update(type='hardlink', target='SYNTHETIC/UNMATERIALIZED/ORIGINAL/ROLE')
            entries.append(entry)
        glyph_receipt = dict(common, kind='pinned-runtime-additive-bundle-input',
                             canonical_path=resource_view.GLYPH_RELATIVE, entries=entries,
                             alias=dict(path=resource_view.RUNTIME_PREFIX + resource_view.GLYPH_ALIAS,
                                        type='symlink', mode=0o120755,
                                        target=resource_view.GLYPH_ALIAS_TARGET))
        self.glyph_digest = receipt(self.glyph / 'receipt.json', glyph_receipt)
        # Explicit synthetic pins are scoped to each test, never persisted in source.
        pins = patch.multiple(resource_view, FONT_SHA=digest(self.font_bytes), FONT_SIZE=len(self.font_bytes),
                              EXTRA_FONTS=self.extra_font_pins, ICU_FILES=self.icu_pins,
                              GLYPH_RECEIPT=self.glyph_digest, GLYPH_IMAGE_HASHES=self.image_hashes)
        pins.start()
        self.addCleanup(pins.stop)
        default = resource_view._PINS.DEFAULT_BUILD
        row = dict(resource_view._PINS.ADDITIONS[default],
                   source_full_manifest_sha256=common['source_full_manifest_sha256'],
                   source_full_receipt_sha256=common['source_full_receipt_sha256'])
        rows = patch.dict(resource_view._PINS.ADDITIONS, {default: row})
        rows.start()
        self.addCleanup(rows.stop)

    def prefix(self):
        self.counter += 1
        prefix = self.work / ('run-' + str(self.counter))
        prefix.mkdir()
        return prefix

    def install(self, glyph=True, extra=False, icu=False):
        kwargs = dict(glyph_directory=self.glyph, glyph_digest=self.glyph_digest) if glyph else {}
        if extra:
            kwargs.update(extra_font_directory=self.extra_fonts, extra_font_digest=self.extra_font_digest)
        if icu:
            kwargs.update(icu_directory=self.icu, icu_digest=self.icu_digest)
        return resource_view.install(self.font, self.font_digest, self.prefix(), self.base, **kwargs)

    def clone_extra_fonts(self):
        self.counter += 1
        path = self.work / ('extra-font-copy-' + str(self.counter))
        shutil.copytree(self.extra_fonts, path)
        return path

    def clone_glyph(self):
        self.counter += 1
        path = self.work / ('glyph-copy-' + str(self.counter))
        shutil.copytree(self.glyph, path)
        return path

    def test_font_only_api_and_repeat_after_remain_compatible(self):
        before = snapshot(self.base)
        record = self.install(glyph=False)
        view = Path(record['view_root'])
        self.assertEqual(record['source'], str(self.font / 'SFUI.ttf'))
        self.assertEqual(record['receipt_sha256'], self.font_digest)
        self.assertEqual((view / resource_view.RELATIVE).read_bytes(), self.font_bytes)
        self.assertEqual((view / resource_view.RELATIVE).lstat().st_mode, 0o100444)
        self.assertTrue((view / 'System/Library/PrivateFrameworks').is_symlink())
        self.assertTrue((view / 'usr').is_symlink())
        self.assertNotIn('glyph_input', record)
        self.assertNotIn('glyph_bundle_link', record)
        self.assertNotIn('image_copies', record)
        self.assertNotIn('dyld_root', record)
        self.assertNotIn('extra_font_input', record)
        self.assertNotIn('extra_font_copies', record)
        self.assertEqual(resource_view.after(record), record)
        self.assertEqual(resource_view.after(record), record)
        self.assertEqual(snapshot(self.base), before)

    def test_bundle_is_shared_by_canonical_and_genuine_alias_across_prefixes(self):
        base_before, input_before = snapshot(self.base), snapshot(self.glyph)
        first, second = self.install(), self.install()
        for record in (first, second):
            view = Path(record['view_root'])
            canonical, alias = view / resource_view.GLYPH_RELATIVE, view / resource_view.GLYPH_ALIAS
            self.assertTrue(canonical.is_symlink())
            self.assertEqual(os.readlink(canonical), '/Volumes/SystemRoot' + str(self.glyph / 'bundle'))
            self.assertEqual(record['glyph_bundle_link']['namespace'], 'darling-host-escape')
            self.assertEqual(record['glyph_bundle_link']['namespace_prefix'], '/Volumes/SystemRoot')
            self.assertEqual(record['glyph_bundle_link']['source'], str(self.glyph / 'bundle'))
            self.assertEqual(record['glyph_bundle_link']['target'], os.readlink(canonical))
            self.assertEqual(os.readlink(alias), resource_view.GLYPH_ALIAS_TARGET)
            guest_canonical = PurePosixPath('/runtime-resources') / resource_view.GLYPH_RELATIVE
            guest_alias = PurePosixPath('/runtime-resources') / resource_view.GLYPH_ALIAS
            self.assertEqual(guest_link_target(view.parent, guest_alias.parent, os.readlink(alias)), canonical)
            source = guest_link_target(view.parent, guest_canonical.parent, os.readlink(canonical))
            self.assertEqual(source, self.glyph / 'bundle')
            self.assertEqual((source / 'Assets.car').read_bytes(), (self.glyph / 'bundle/Assets.car').read_bytes())
            self.assertEqual((source / 'Assets.car').stat().st_ino, (self.glyph / 'bundle/Assets.car').stat().st_ino)
            framework_binary = view / 'System/Library/PrivateFrameworks/SFSymbols.framework/SFSymbols'
            self.assertFalse(framework_binary.is_symlink())
            self.assertEqual(framework_binary.resolve(), framework_binary)
            self.assertTrue((view / 'usr/lib/libExisting.dylib').is_symlink())
            self.assertTrue((framework_binary.parent / 'Info.plist').is_symlink())
            for link in record['symlinks']:
                path = view / link['relative']
                self.assertFalse(os.path.isabs(os.readlink(path)))
                self.assertEqual(path.resolve(), Path(link['source']).resolve())
            self.assertEqual(resource_view.after(record), record)
            self.assertEqual(resource_view.after(record), record)
        self.assertEqual(snapshot(self.base), base_before)
        self.assertEqual(snapshot(self.glyph), input_before)

    def test_an_addition_covers_only_the_file_that_its_row_names(self):
        relative = 'System/Library/PrivateFrameworks/Other.framework/Other'
        source = self.work / 'xcode-file'
        write(source, b'SYNTHETIC FILE OF XCODE')
        item = {'relative': relative, 'source': str(source), 'size': source.stat().st_size, 'sha256': digest(source.read_bytes()),
                'origin': 'synthetic', 'mode': 0o444}
        view = lambda **more: resource_view.install(self.font, self.font_digest, self.prefix(), self.base,
                                                    runtime_additions={'receipt_sha256': digest(b'receipt'), 'resources': [dict(item, **more)]})
        base = digest((self.base / relative).read_bytes())
        copy = view(replaces=base)['addition_copies'][0]
        self.assertEqual(Path(copy['destination']).read_bytes(), source.read_bytes())
        for wrong in ({}, {'replaces': digest(b'another file')}):
            with self.assertRaisesRegex(AssertionError, 'differs from base file'):
                view(**wrong)

    def test_exact_existing_dangling_base_alias_is_preserved(self):
        alias = self.base / resource_view.GLYPH_ALIAS
        alias.symlink_to(resource_view.GLYPH_ALIAS_TARGET)
        before = snapshot(self.base)
        record = self.install()
        view = Path(record['view_root'])
        alias = view / resource_view.GLYPH_ALIAS
        guest_parent = (PurePosixPath('/runtime-resources') / resource_view.GLYPH_ALIAS).parent
        self.assertEqual(guest_link_target(view.parent, guest_parent, os.readlink(alias)), view / resource_view.GLYPH_RELATIVE)
        self.assertEqual(snapshot(self.base), before)

    def test_absolute_runtime_link_keeps_its_target_inside_the_view(self):
        """lab 3 v190: Apple's absolute '/System/...' link text in a branched directory (a complete runtime as the composition,
        as 27.2) becomes the same link relative to the view; resolving it on the host found no /System (FileNotFoundError)."""
        write(self.base / 'System/Library/Frameworks/QuickLookThumbnailing.framework/QuickLookThumbnailing', b'SYNTHETIC QLT')
        link = self.base / 'System/Library/PrivateFrameworks/QuickLookThumbnailing.framework'
        link.symlink_to('/System/Library/Frameworks/QuickLookThumbnailing.framework')
        record = self.install()   # install() ends with after(), which re-checks the link
        view = Path(record['view_root'])
        q = view / 'System/Library/PrivateFrameworks/QuickLookThumbnailing.framework'
        self.assertEqual(os.readlink(q), '../Frameworks/QuickLookThumbnailing.framework')
        row = [x for x in record['symlinks'] if x['relative'] == 'System/Library/PrivateFrameworks/QuickLookThumbnailing.framework']
        self.assertEqual(row[0]['absolute_target'], '/System/Library/Frameworks/QuickLookThumbnailing.framework')
        os.unlink(q)
        q.symlink_to('../../Frameworks/QuickLookThumbnailing.framework')
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_guest_root_clamps_the_former_native_relative_escape(self):
        record = self.install()
        view = Path(record['view_root'])
        canonical = view / resource_view.GLYPH_RELATIVE
        guest_parent = (PurePosixPath('/runtime-resources') / resource_view.GLYPH_RELATIVE).parent
        former_target = os.path.relpath(self.glyph / 'bundle', canonical.parent)
        # The old host-only check succeeds while the guest interpretation fails.
        self.assertEqual((canonical.parent / former_target).resolve(strict=True), self.glyph / 'bundle')
        guest_destination = guest_link_target(view.parent, guest_parent, former_target)
        self.assertNotEqual(guest_destination, self.glyph / 'bundle')
        self.assertFalse(guest_destination.exists())
        self.assertEqual(guest_link_target(view.parent, guest_parent, os.readlink(canonical)), self.glyph / 'bundle')
        original_resolve = Path.resolve

        def reject_native_guest_link_resolution(path, *args, **kwargs):
            alias = view / resource_view.GLYPH_ALIAS
            if path == canonical or canonical in path.parents or path == alias or alias in path.parents:
                self.fail('native Path.resolve cannot authenticate a guest-only host-escape link')
            return original_resolve(path, *args, **kwargs)

        with patch.object(Path, 'resolve', reject_native_guest_link_resolution):
            self.assertEqual(resource_view.after(record), record)
        canonical.unlink()
        canonical.symlink_to(former_target, target_is_directory=True)
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_host_escape_target_and_namespace_are_bound_to_exact_verified_input(self):
        original = str(self.glyph / 'bundle')
        copied = str(self.clone_glyph() / 'bundle')
        for target in (original, '/Volumes/SystemRoots' + original,
                       '/Volumes//SystemRoot' + original, '/Volumes/SystemRoot' + copied,
                       '/Volumes/SystemRoot' + original + '/../bundle'):
            with self.subTest(target=target):
                record = self.install()
                canonical = Path(record['view_root']) / resource_view.GLYPH_RELATIVE
                canonical.unlink()
                canonical.symlink_to(target, target_is_directory=True)
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                # Changing the record along with the link cannot authorize it.
                record['glyph_bundle_link']['target'] = target
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
        for key, value in (('namespace_prefix', '/Volumes/OtherRoot'), ('source', copied)):
            with self.subTest(record_field=key):
                record = self.install()
                record['glyph_bundle_link'][key] = value
                with self.assertRaises(AssertionError):
                    resource_view.after(record)

    def test_three_pinned_images_are_real_independent_read_only_copies(self):
        originals = snapshot(self.base)
        font_before, glyph_before = snapshot(self.font), snapshot(self.glyph)
        first, second = self.install(), self.install()
        for record in (first, second):
            view = Path(record['view_root'])
            self.assertEqual(record['dyld_root'], str(view))
            self.assertEqual(len(record['image_copies']), 3)
            self.assertEqual({image['relative'] for image in record['image_copies']}, set(PRODUCTION_IMAGE_HASHES))
            for image in record['image_copies']:
                source, destination = self.base / image['relative'], view / image['relative']
                self.assertEqual(image['source'], str(source))
                self.assertEqual(image['destination'], str(destination))
                self.assertEqual(image['sha256'], self.image_hashes[image['relative']])
                self.assertEqual(image['size'], source.stat().st_size)
                self.assertEqual(image['mode'], 0o100444)
                self.assertEqual(image['source_mode'], source.stat().st_mode)
                self.assertEqual(image['source_nlink'], source.stat().st_nlink)
                self.assertEqual(destination.lstat().st_mode, 0o100444)
                self.assertEqual(destination.stat().st_nlink, 1)
                self.assertEqual(destination.read_bytes(), source.read_bytes())
                self.assertFalse(os.path.samefile(source, destination))
                self.assertEqual(destination.resolve(), destination)
                other = Path(second['view_root']) / image['relative']
                if record is first:
                    self.assertFalse(os.path.samefile(destination, other))
            self.assertEqual(resource_view.after(record), record)
        self.assertEqual(snapshot(self.base), originals)
        self.assertEqual(snapshot(self.font), font_before)
        self.assertEqual(snapshot(self.glyph), glyph_before)

    def test_image_sources_must_exist_be_real_files_and_match_pins(self):
        def wrong_bytes(path):
            data = path.read_bytes()
            path.chmod(0o644)
            path.write_bytes(b'X' + data[1:])

        def directory(path):
            path.unlink()
            path.mkdir()

        def symlink(path):
            original = path.with_name(path.name + '-original')
            path.rename(original)
            path.symlink_to(original)

        for relative in PRODUCTION_IMAGE_HASHES:
            for name, mutate in (('missing', lambda p: p.unlink()), ('bytes', wrong_bytes),
                                 ('directory', directory), ('symlink_same_bytes', symlink)):
                with self.subTest(relative=relative, mutation=name):
                    self.counter += 1
                    base = self.work / ('bad-base-' + str(self.counter))
                    shutil.copytree(self.base, base)
                    mutate(base / relative)
                    prefix = self.prefix()
                    with self.assertRaises((AssertionError, OSError)):
                        resource_view.install(self.font, self.font_digest, prefix, base,
                                              glyph_directory=self.glyph, glyph_digest=self.glyph_digest)
                    self.assertFalse((prefix / 'runtime-resources').exists())
        with patch.object(resource_view, 'GLYPH_IMAGE_HASHES', PRODUCTION_IMAGE_HASHES):
            with self.assertRaises(AssertionError):
                self.install()
        escaped_base = self.work / 'image-parent-escape'
        shutil.copytree(self.base, escaped_base)
        system = escaped_base / 'usr/lib/system'
        outside = self.work / 'outside-system'
        system.rename(outside)
        system.symlink_to(outside, target_is_directory=True)
        prefix = self.prefix()
        with self.assertRaises(AssertionError):
            resource_view.install(self.font, self.font_digest, prefix, escaped_base,
                                  glyph_directory=self.glyph, glyph_digest=self.glyph_digest)
        self.assertFalse((prefix / 'runtime-resources').exists())
        for relative in PRODUCTION_IMAGE_HASHES:
            (self.base / relative).unlink()
        self.assertNotIn('image_copies', self.install(glyph=False))

    def test_after_rejects_modified_or_linked_image_copies(self):
        def bytes_changed(destination):
            data = destination.read_bytes()
            destination.chmod(0o644)
            destination.write_bytes(b'X' + data[1:])
            destination.chmod(0o444)

        for relative in PRODUCTION_IMAGE_HASHES:
            for mutation in ('bytes', 'mode', 'source_symlink', 'outside_hardlink'):
                with self.subTest(relative=relative, mutation=mutation):
                    record = self.install()
                    destination = Path(record['view_root']) / relative
                    if mutation == 'bytes':
                        bytes_changed(destination)
                    elif mutation == 'mode':
                        destination.chmod(0o555)
                    elif mutation == 'source_symlink':
                        destination.unlink()
                        destination.symlink_to(self.base / relative)
                    else:
                        os.link(destination, self.work / ('linked-copy-' + str(self.counter)))
                    with self.assertRaises((AssertionError, OSError)):
                        resource_view.after(record)

    def test_after_reauthenticates_image_source_bytes_modes_and_link_counts(self):
        for relative in PRODUCTION_IMAGE_HASHES:
            with self.subTest(relative=relative):
                record = self.install()
                source = self.base / relative
                original_bytes, original_mode = source.read_bytes(), source.stat().st_mode
                source.chmod(0o644)
                source.write_bytes(b'X' + original_bytes[1:])
                source.chmod(stat.S_IMODE(original_mode))
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                source.chmod(0o644)
                source.write_bytes(original_bytes)
                source.chmod(stat.S_IMODE(original_mode))
                self.assertEqual(resource_view.after(record), record)
                source.chmod(0o444)
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                source.chmod(stat.S_IMODE(original_mode))
                extra_link = self.work / ('linked-source-' + str(self.counter))
                os.link(source, extra_link)
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                extra_link.unlink()
                self.assertEqual(resource_view.after(record), record)

    def test_after_requires_exact_image_record_set_and_loader_root(self):
        record = self.install()
        record['image_copies'].pop()
        with self.assertRaises(AssertionError):
            resource_view.after(record)
        record = self.install()
        record['dyld_root'] = str(self.base)
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_existing_bundle_or_different_base_alias_is_never_masked(self):
        canonical = self.base / resource_view.GLYPH_RELATIVE
        canonical.mkdir()
        with self.assertRaises(AssertionError):
            self.install()
        canonical.rmdir()
        canonical.symlink_to('/SYNTHETIC-MISSING-BUNDLE')
        with self.assertRaises(AssertionError):
            self.install()
        canonical.unlink()
        alias = self.base / resource_view.GLYPH_ALIAS
        for target in ('../Other.bundle', '/SYNTHETIC-ESCAPE'):
            alias.symlink_to(target)
            with self.assertRaises(AssertionError):
                self.install()
            alias.unlink()
        write(alias, b'SYNTHETIC EXISTING FILE')
        with self.assertRaises(AssertionError):
            self.install()

    def test_glyph_arguments_must_be_paired_before_view_creation(self):
        for kwargs in (dict(glyph_directory=self.glyph), dict(glyph_digest=self.glyph_digest)):
            prefix = self.prefix()
            with self.assertRaises(AssertionError):
                resource_view.install(self.font, self.font_digest, prefix, self.base, **kwargs)
            self.assertFalse((prefix / 'runtime-resources').exists())

    def test_digest_must_match_both_launch_and_source_pin(self):
        with self.assertRaises(AssertionError):
            resource_view.verify_glyph(self.glyph, digest(b'WRONG LAUNCH PIN'))
        with patch.object(resource_view, 'GLYPH_RECEIPT', PRODUCTION_GLYPH_RECEIPT):
            with self.assertRaises(AssertionError):
                resource_view.verify_glyph(self.glyph, self.glyph_digest)
        with (self.glyph / 'receipt.json').open('ab') as output:
            output.write(b' ')
        with self.assertRaises(AssertionError):
            resource_view.verify_glyph(self.glyph, self.glyph_digest)

    def test_synthetic_receipt_still_checks_provenance_and_paths(self):
        mutations = {
            'canonical': lambda r: r.update(canonical_path='System/Library/Elsewhere/CoreGlyphs.bundle'),
            'full_manifest': lambda r: r.update(source_full_manifest_sha256=digest(b'WRONG MANIFEST')),
            'full_receipt': lambda r: r.update(source_full_receipt_sha256=digest(b'WRONG RECEIPT')),
            'runtime': lambda r: r.update(runtime_build='WRONG'),
            'alias_target': lambda r: r['alias'].update(target='../../SYNTHETIC-ESCAPE'),
            'alias_path': lambda r: r['alias'].update(path='System/Library/CoreGlyphs.bundle'),
            'entry_escape': lambda r: r['entries'][2].update(path=r['entries'][0]['path'] + '/../escape'),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                directory = self.clone_glyph()
                value = json.loads((directory / 'receipt.json').read_text())
                mutate(value)
                synthetic_pin = receipt(directory / 'receipt.json', value)
                with patch.object(resource_view, 'GLYPH_RECEIPT', synthetic_pin):
                    with self.assertRaises((AssertionError, ValueError)):
                        resource_view.verify_glyph(directory, synthetic_pin)

    def test_input_inventory_types_modes_and_bytes_are_exact(self):
        def symlink_file(directory):
            path = directory / 'bundle/Assets.car'
            outside = directory.with_name(directory.name + '-outside')
            shutil.copy2(path, outside)
            path.unlink()
            path.symlink_to(outside)

        def symlink_directory(directory):
            path = directory / 'bundle/_CodeSignature'
            outside = directory.with_name(directory.name + '-outside')
            path.rename(outside)
            path.symlink_to(outside, target_is_directory=True)

        def symlink_receipt(directory):
            path = directory / 'receipt.json'
            outside = directory.with_name(directory.name + '-receipt')
            path.rename(outside)
            path.symlink_to(outside)

        def symlink_root(directory):
            outside = directory.with_name(directory.name + '-outside')
            directory.rename(outside)
            directory.symlink_to(outside, target_is_directory=True)

        def same_size_tamper(directory):
            path = directory / 'bundle/Assets.car'
            data = path.read_bytes()
            path.write_bytes(b'X' + data[1:])

        mutations = {
            'bytes': same_size_tamper,
            'missing': lambda d: (d / 'bundle/Info.plist').unlink(),
            'extra_file': lambda d: write(d / 'bundle/Extra.plist', b'EXTRA'),
            'extra_dir': lambda d: (d / 'bundle/Extra').mkdir(),
            'extra_top': lambda d: write(d / 'unreceipted', b'EXTRA'),
            'file_mode': lambda d: (d / 'bundle/Assets.car').chmod(0o664),
            'directory_mode': lambda d: (d / 'bundle/_CodeSignature').chmod(0o775),
            'receipt_mode': lambda d: (d / 'receipt.json').chmod(0o644),
            'file_symlink_escape': symlink_file,
            'directory_symlink_escape': symlink_directory,
            'receipt_symlink': symlink_receipt,
            'input_root_symlink': symlink_root,
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                directory = self.clone_glyph()
                mutate(directory)
                with self.assertRaises((AssertionError, OSError)):
                    resource_view.verify_glyph(directory, self.glyph_digest)

    def test_after_rechecks_input_and_all_overlay_nodes(self):
        def replace_font(view):
            font = view / resource_view.RELATIVE
            font.unlink()
            font.symlink_to(self.font / 'SFUI.ttf')

        def retarget_bundle(view):
            bundle = view / resource_view.GLYPH_RELATIVE
            bundle.unlink()
            bundle.symlink_to(self.clone_glyph() / 'bundle', target_is_directory=True)

        def retarget_alias(view):
            alias = view / resource_view.GLYPH_ALIAS
            alias.unlink()
            alias.symlink_to('../PrivateFrameworks/SFSymbols.framework/CoreGlyphs.bundle')

        def replace_branch(view):
            branch = view / 'System/Library/PrivateFrameworks/SFSymbols.framework'
            outside = self.work / ('branch-copy-' + str(self.counter))
            shutil.copytree(branch, outside, symlinks=True)
            shutil.rmtree(branch)
            branch.symlink_to(outside, target_is_directory=True)

        def replace_root(view):
            outside = view.with_name('moved-resources')
            view.rename(outside)
            view.symlink_to(outside, target_is_directory=True)

        def retarget_base_link(view):
            link = view / 'usr/lib/libExisting.dylib'
            outside = self.work / ('base-copy-' + str(self.counter))
            shutil.copy2(self.base / 'usr/lib/libExisting.dylib', outside)
            link.unlink()
            link.symlink_to(outside)

        mutations = {
            'font_symlink_same_bytes': replace_font,
            'font_mode': lambda v: (v / resource_view.RELATIVE).chmod(0o644),
            'bundle_same_bytes_elsewhere': retarget_bundle,
            'alias_equivalent_but_not_genuine': retarget_alias,
            'extra_empty_directory': lambda v: (v / 'unexpected-empty').mkdir(),
            'branch_mode': lambda v: (v / 'System/Library').chmod(0o755),
            'branch_symlink': replace_branch,
            'root_symlink': replace_root,
            'base_link_retarget': retarget_base_link,
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                record = self.install()
                self.assertEqual(resource_view.after(record), record)
                mutate(Path(record['view_root']))
                with self.assertRaises((AssertionError, OSError)):
                    resource_view.after(record)
        record = self.install()
        path = self.glyph / 'bundle/Assets.car'
        data = path.read_bytes()
        path.write_bytes(b'X' + data[1:])
        with self.assertRaises(AssertionError):
            resource_view.after(record)
        path.write_bytes(data)
        self.assertEqual(resource_view.after(record), record)
        write(self.glyph / 'bundle/unreceipted', b'EXTRA')
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_after_detects_changed_base_link_resolution(self):
        linked = self.base / 'System/Library/Fonts/Core/Existing.ttf'
        first = self.base / 'System/Library/Fonts/Core/first-target'
        second = self.base / 'System/Library/Fonts/Core/second-target'
        linked.rename(first)
        write(second, first.read_bytes())
        linked.symlink_to(first.name)
        record = self.install()
        linked.unlink()
        linked.symlink_to(second.name)
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_runtime_dangling_link_is_kept_as_the_runtime_has_it(self):
        # lab 3 v192: iOS 27.2 ships links whose target the runtime lacks (Frameworks/ServiceExtensions.framework ->
        # ../PrivateFrameworks/ServiceExtensions.framework); a materialised directory holding one must not fail the view
        core = self.base / 'System/Library/Fonts/Core'
        (core / 'Gone.ttf').symlink_to('../Missing/Gone.ttf')
        before = snapshot(self.base)
        record = self.install()
        view = Path(record['view_root'])
        link = view / 'System/Library/Fonts/Core/Gone.ttf'
        self.assertTrue(link.is_symlink())
        self.assertFalse(os.path.exists(link))
        self.assertEqual(os.path.realpath(link), os.path.realpath(core / 'Gone.ttf'))
        self.assertEqual([x['relative'] for x in record['dangling_links']], ['System/Library/Fonts/Core/Gone.ttf'])
        self.assertNotIn('System/Library/Fonts/Core/Gone.ttf', {x['relative'] for x in record['symlinks']})
        self.assertEqual(resource_view.after(record), record)
        self.assertEqual(snapshot(self.base), before)
        # the runtime gains the target: the view no longer describes it
        write(self.base / 'System/Library/Fonts/Missing/Gone.ttf', b'NOW PRESENT')
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_after_detects_a_changed_runtime_dangling_link(self):
        core = self.base / 'System/Library/Fonts/Core'
        (core / 'Gone.ttf').symlink_to('../Missing/Gone.ttf')
        record = self.install()
        (core / 'Gone.ttf').unlink()
        (core / 'Gone.ttf').symlink_to('../Elsewhere/Gone.ttf')
        with self.assertRaises(AssertionError):
            resource_view.after(record)

    def test_extra_fonts_are_independent_read_only_copies_with_and_without_glyphs(self):
        before = {str(p): snapshot(p) for p in (self.base, self.font, self.glyph, self.extra_fonts)}
        for glyph in (False, True):
            first, second = self.install(glyph=glyph, extra=True), self.install(glyph=glyph, extra=True)
            for record in (first, second):
                self.assertEqual(record['extra_font_input'],
                                 resource_view.verify_extra_fonts(self.extra_fonts, self.extra_font_digest))
                self.assertEqual(len(record['extra_font_copies']), 2)
                for font in record['extra_font_copies']:
                    source = self.extra_fonts / Path(font['relative']).name
                    destination = Path(record['view_root']) / font['relative']
                    self.assertEqual(destination.read_bytes(), self.extra_font_bytes[font['relative']])
                    self.assertEqual(destination.lstat().st_mode, 0o100444)
                    self.assertEqual(destination.stat().st_nlink, 1)
                    self.assertEqual(font['installed_identity'], resource_view._identity(destination))
                    self.assertEqual(font['source_identity'], resource_view._identity(source))
                    self.assertFalse(os.path.samefile(source, destination))
                    if record is first:
                        self.assertFalse(os.path.samefile(destination, Path(second['view_root']) / font['relative']))
                self.assertEqual(resource_view.after(record), record)
                self.assertEqual(resource_view.after(record), record)
        self.assertEqual({str(p): snapshot(p) for p in (self.base, self.font, self.glyph, self.extra_fonts)}, before)

    def test_icu_files_are_independent_read_only_copies_with_and_without_glyphs(self):
        before = {str(p): snapshot(p) for p in (self.base, self.font, self.glyph, self.icu)}
        for glyph in (False, True):
            first, second = self.install(glyph=glyph, icu=True), self.install(glyph=glyph, icu=True)
            for record in (first, second):
                self.assertEqual(record['icu_input'], resource_view.verify_icu(self.icu, self.icu_digest))
                self.assertEqual({item['relative'] for item in record['icu_copies']}, set(PRODUCTION_ICU_FILES))
                for item in record['icu_copies']:
                    source = self.icu / Path(item['relative']).name
                    destination = Path(record['view_root']) / item['relative']
                    self.assertEqual(destination.read_bytes(), self.icu_bytes[item['relative']])
                    self.assertEqual(destination.lstat().st_mode, 0o100444)
                    self.assertEqual(destination.stat().st_nlink, 1)
                    self.assertFalse(os.path.samefile(source, destination))
                self.assertEqual((Path(record['view_root']) / 'usr/share/icu').lstat().st_mode, 0o40700)
                self.assertEqual(resource_view.after(record), record)
            plain = self.install(glyph=glyph)
            self.assertNotIn('icu_input', plain)
            self.assertFalse(os.path.lexists(Path(plain['view_root']) / 'usr/share/icu'))
        self.assertEqual({str(p): snapshot(p) for p in (self.base, self.font, self.glyph, self.icu)}, before)

    def test_icu_pairs_inventory_consumer_and_copies_are_exact(self):
        for kwargs in (dict(icu_directory=self.icu), dict(icu_digest=self.icu_digest)):
            prefix = self.prefix()
            with self.assertRaisesRegex(AssertionError, 'must be paired'):
                resource_view.install(self.font, self.font_digest, prefix, self.base, **kwargs)
            self.assertFalse((prefix / 'runtime-resources').exists())
        extra = self.work / 'icu-extra'
        shutil.copytree(self.icu, extra)
        write(extra / 'unexpected.dat', b'x')
        with self.assertRaisesRegex(AssertionError, 'inventory'):
            resource_view.verify_icu(extra, self.icu_digest)
        with patch.object(resource_view, 'ICU_CONSUMER', dict(resource_view.ICU_CONSUMER, sha256='0' * 64)):
            with self.assertRaisesRegex(AssertionError, 'consumer'):
                resource_view.verify_icu(self.icu, self.icu_digest)
        record = self.install(glyph=False, icu=True)
        destination = Path(record['view_root']) / sorted(PRODUCTION_ICU_FILES)[0]
        destination.chmod(0o644); destination.write_bytes(b'changed'); destination.chmod(0o444)
        with self.assertRaises(AssertionError):
            resource_view.after(record)
        write(self.base / 'usr/share/icu/icudt78l.dat', b'base already has it')
        with self.assertRaisesRegex(AssertionError, 'already exists in base runtime'):
            self.install(glyph=False, icu=True)

    def test_extra_font_pairs_fail_before_view_creation(self):
        for kwargs in (dict(extra_font_directory=self.extra_fonts),
                       dict(extra_font_digest=self.extra_font_digest)):
            prefix = self.prefix()
            with self.assertRaisesRegex(AssertionError, 'must be paired'):
                resource_view.install(self.font, self.font_digest, prefix, self.base, **kwargs)
            self.assertFalse((prefix / 'runtime-resources').exists())

    def test_app_cli_rejects_unpaired_extra_fonts_and_missing_font_view(self):
        spec = importlib.util.spec_from_file_location('extra_font_app_cli',
            Path(__file__).parent.parent / 'app-runner/run.py')
        app_cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app_cli)
        required = ['run.py', '--core-record', 'unused', '--core-sha256', 'unused',
                    '--app-directory', 'unused', '--runtime-composition', 'unused', '--runtime-receipt', 'unused']
        cases = [(['--extra-font-input', str(self.extra_fonts)], 'required together'),
                 (['--extra-font-receipt', self.extra_font_digest], 'required together'),
                 (['--extra-font-input', str(self.extra_fonts), '--extra-font-receipt', self.extra_font_digest],
                  'require the font resource view')]
        for args, message in cases:
            with self.subTest(args=args), patch.object(sys, 'argv', required + args), \
                    patch.object(app_cli.platform, 'system', return_value='SYNTHETIC-NO-NATIVE-RUN'), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as stopped:
                    app_cli.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(message, errors.getvalue())

    def test_extra_font_receipt_pin_provenance_and_exact_entry_set(self):
        with self.assertRaises(AssertionError):
            resource_view.verify_extra_fonts(self.extra_fonts, digest(b'WRONG LAUNCH PIN'))
        mutations = {
            'kind': lambda r: r.update(kind='pinned-runtime-additive-file-input'),
            'runtime': lambda r: r.update(runtime_build='WRONG'),
            'manifest': lambda r: r.update(source_full_manifest_sha256=digest(b'WRONG')),
            'receipt': lambda r: r.update(source_full_receipt_sha256=digest(b'WRONG')),
            'missing': lambda r: r['entries'].pop(),
            'duplicate': lambda r: r['entries'].__setitem__(1, dict(r['entries'][0])),
            'extra': lambda r: r['entries'].append(dict(r['entries'][0])),
            'path': lambda r: r['entries'][0].update(path=resource_view.RUNTIME_PREFIX + 'Other/Helvetica.ttc'),
            'escape': lambda r: r['entries'][0].update(path=resource_view.RUNTIME_PREFIX + '../Helvetica.ttc'),
            'type': lambda r: r['entries'][0].update(type='hardlink'),
            'mode': lambda r: r['entries'][0].update(mode=0o100444),
            'size': lambda r: r['entries'][0].update(size=r['entries'][0]['size'] + 1),
            'sha256': lambda r: r['entries'][0].update(sha256=digest(b'WRONG')),
        }
        for name, mutate in mutations.items():
            with self.subTest(mutation=name):
                directory = self.clone_extra_fonts()
                value = json.loads((directory / 'receipt.json').read_text())
                mutate(value)
                launch_pin = receipt(directory / 'receipt.json', value)
                with self.assertRaises((AssertionError, ValueError)):
                    resource_view.verify_extra_fonts(directory, launch_pin)
        with patch.object(resource_view, 'EXTRA_FONTS', PRODUCTION_EXTRA_FONTS):
            with self.assertRaises(AssertionError):
                resource_view.verify_extra_fonts(self.extra_fonts, self.extra_font_digest)

    def test_extra_font_verifier_rejects_changed_input_nodes(self):
        name = 'Helvetica.ttc'

        def symlink_file(directory):
            path = directory / name
            outside = directory.with_name(directory.name + '-outside')
            path.rename(outside)
            path.symlink_to(outside)

        def symlink_receipt(directory):
            path = directory / 'receipt.json'
            outside = directory.with_name(directory.name + '-receipt')
            path.rename(outside)
            path.symlink_to(outside)

        def symlink_root(directory):
            outside = directory.with_name(directory.name + '-root')
            directory.rename(outside)
            directory.symlink_to(outside, target_is_directory=True)

        def wrong_bytes(directory):
            path = directory / name
            data = path.read_bytes()
            path.write_bytes(b'X' + data[1:])

        mutations = {
            'bytes': wrong_bytes,
            'missing': lambda d: (d / name).unlink(),
            'extra_file': lambda d: write(d / 'unreceipted', b'EXTRA'),
            'extra_directory': lambda d: (d / 'unreceipted').mkdir(),
            'font_mode': lambda d: (d / name).chmod(0o444),
            'font_symlink': symlink_file,
            'receipt_symlink': symlink_receipt,
            'root_symlink': symlink_root,
            'receipt_bytes': lambda d: (d / 'receipt.json').write_bytes(b'CHANGED'),
        }
        for mutation, change in mutations.items():
            with self.subTest(mutation=mutation):
                directory = self.clone_extra_fonts()
                change(directory)
                prefix = self.prefix()
                with self.assertRaises((AssertionError, OSError)):
                    resource_view.install(self.font, self.font_digest, prefix, self.base,
                        extra_font_directory=directory, extra_font_digest=self.extra_font_digest)
                self.assertFalse((prefix / 'runtime-resources').exists())

    def test_extra_fonts_never_mask_a_base_font(self):
        relative = next(iter(self.extra_font_bytes))
        write(self.base / relative, self.extra_font_bytes[relative])
        before = snapshot(self.base)
        with self.assertRaisesRegex(AssertionError, 'already exists'):
            self.install(extra=True)
        self.assertEqual(snapshot(self.base), before)

    def test_a_runtime_that_has_the_font_itself_must_have_the_very_same(self):
        """A runtime that brings every file itself has SFUI.ttf at its place; a composed one has not."""
        own = self.base / resource_view.RELATIVE
        write(own, self.font_bytes)
        r = resource_view.install(self.font, self.font_digest, self.prefix(), self.base)
        file = Path(r['view_root']) / resource_view.RELATIVE
        self.assertEqual((file.read_bytes(), file.is_symlink()), (self.font_bytes, False))
        resource_view.after(r)
        own.write_bytes(self.font_bytes + b'.')
        with self.assertRaisesRegex(AssertionError, 'font already exists in base runtime'):
            resource_view.install(self.font, self.font_digest, self.prefix(), self.base)

    def with_own_file(self, data=b'SYNTHETIC FONT OF MOVING STROKES'):
        relative = 'System/Library/PrivateFrameworks/FontServices.framework/CorePrivate/PingFangUI.ttc'
        write(self.base / relative, data)
        write(self.base / 'System/Library/PrivateFrameworks/FontServices.framework/CorePrivate/Beside.ttf', b'SYNTHETIC')
        build = resource_view._PINS.DEFAULT_BUILD
        pin = {'relative': relative, 'sha256': digest(data), 'size': len(data)}
        rows = patch.dict(resource_view._PINS.ADDITIONS, {build: dict(resource_view._PINS.ADDITIONS[build], files_in_view=[pin])})
        rows.start()
        self.addCleanup(rows.stop)
        return relative, data

    def test_a_file_that_must_lie_under_the_root_is_in_the_view_itself(self):
        """iOS 27's font parser follows the links of a font's path: outside the simulator's root it takes no font of moving strokes. The rest of the
        framework stays links."""
        relative, data = self.with_own_file()
        for how in ('a second name', 'a copy'):
            refused = patch.object(os, 'link', side_effect=PermissionError(errno.EPERM, 'another owner')) if how == 'a copy' else patch.object(os, 'link', os.link)
            with refused:
                r = self.install()
            root = Path(r['view_root'])
            file = root / relative
            self.assertEqual((os.path.realpath(file), file.read_bytes()), (str(root.resolve() / relative), data), how)
            self.assertEqual(file.stat().st_ino == (self.base / relative).stat().st_ino, how == 'a second name')
            self.assertTrue((file.parent / 'Beside.ttf').is_symlink(), how)
            resource_view.after(r)
            file.unlink()
            file.symlink_to(self.base / relative)
            with self.assertRaisesRegex(AssertionError, 'not a file|leads out of the view|in the view changed'):
                resource_view.after(r)

    def test_a_folder_that_leads_the_file_out_of_the_view_is_refused(self):
        """the file itself is the right one, but its folder is a link to the runtime's: a font there loses its moving strokes"""
        relative, _ = self.with_own_file()
        r = self.install()
        root = Path(r['view_root'])
        folder, aside = (root / relative).parent, self.work / 'aside'
        os.rename(folder, aside)
        folder.symlink_to(aside)
        self.assertEqual((root / relative).stat().st_ino, (aside / Path(relative).name).stat().st_ino)
        with self.assertRaisesRegex(AssertionError, 'leads out of the view'):
            resource_view.after(r)

    def test_a_file_in_the_view_has_the_bytes_of_its_pin(self):
        relative, data = self.with_own_file()
        (self.base / relative).write_bytes(data[:-1] + b'.')
        with self.assertRaisesRegex(AssertionError, 'the runtime has another'):
            self.install()

    def test_ios_27_holds_its_chinese_font_and_ios_26_holds_nothing(self):
        held = {build: [f['relative'] for f in row.get('files_in_view', ())] for build, row in resource_view._PINS.ADDITIONS.items()}
        for build in ('24B8117', '24B91016s'):      # the ordinary phones' iOS and the folding phone's
            self.assertEqual(held[build], ['System/Library/PrivateFrameworks/FontServices.framework/CorePrivate/PingFangUI.ttc'], build)
        self.assertEqual(held['23F77'], [])

    def test_extra_font_copy_checks_the_open_descriptor_identity(self):
        source = self.extra_fonts / 'Helvetica.ttc'
        outside = self.work / 'same-bytes-different-font-inode'
        write(outside, source.read_bytes())
        original_open, calls = os.open, []

        def replaced_descriptor(path, *args, **kwargs):
            if Path(path) == source:
                calls.append(path)
                # First open authenticates its bytes. The second is the copy
                # source: identical bytes at another inode cannot impersonate it.
                if len(calls) == 2:
                    return original_open(outside, *args, **kwargs)
            return original_open(path, *args, **kwargs)

        with patch.object(resource_view.os, 'open', replaced_descriptor):
            with self.assertRaisesRegex(AssertionError, 'source identity changed before copy'):
                self.install(extra=True)
        self.assertEqual(len(calls), 2)

    def test_extra_font_after_checks_installed_bytes_identity_and_complete_inventory(self):
        relative = next(iter(self.extra_font_bytes))
        for mutation in ('bytes', 'mode', 'missing', 'same_byte_replacement', 'source_symlink', 'hardlink', 'extra_node'):
            with self.subTest(mutation=mutation):
                record = self.install(extra=True)
                view = Path(record['view_root'])
                font = view / relative
                if mutation == 'bytes':
                    data = font.read_bytes()
                    font.chmod(0o644)
                    font.write_bytes(b'X' + data[1:])
                    font.chmod(0o444)
                elif mutation == 'mode':
                    font.chmod(0o644)
                elif mutation == 'missing':
                    font.unlink()
                elif mutation == 'same_byte_replacement':
                    outside = self.work / ('old-font-' + str(self.counter))
                    font.rename(outside)
                    write(font, outside.read_bytes(), 0o444)
                elif mutation == 'source_symlink':
                    font.unlink()
                    font.symlink_to(self.extra_fonts / Path(relative).name)
                elif mutation == 'hardlink':
                    os.link(font, self.work / ('linked-font-' + str(self.counter)))
                else:
                    write(view / 'System/Library/Fonts/Core/Unreceipted.ttf', b'EXTRA')
                with self.assertRaises((AssertionError, OSError)):
                    resource_view.after(record)

    def test_extra_font_after_rechecks_source_and_receipt_identities(self):
        relative = next(iter(self.extra_font_bytes))
        for mutation in ('font_bytes', 'font_mode', 'font_replacement', 'font_hardlink', 'receipt_replacement'):
            with self.subTest(mutation=mutation):
                original = self.extra_fonts
                self.extra_fonts = self.clone_extra_fonts()
                record = self.install(extra=True)
                path = self.extra_fonts / (Path(relative).name if mutation.startswith('font') else 'receipt.json')
                outside = self.work / ('source-copy-' + str(self.counter))
                if mutation == 'font_bytes':
                    data = path.read_bytes()
                    path.write_bytes(b'X' + data[1:])
                elif mutation == 'font_mode':
                    path.chmod(0o600)
                elif mutation == 'font_hardlink':
                    os.link(path, outside)
                else:
                    mode = stat.S_IMODE(path.stat().st_mode)
                    path.rename(outside)
                    write(path, outside.read_bytes(), mode)
                with self.assertRaises(AssertionError):
                    resource_view.after(record)
                self.extra_fonts = original

    def test_extra_font_after_requires_complete_copy_bindings(self):
        for mutation in ('missing', 'duplicate', 'destination', 'source', 'sha256', 'input_only', 'copies_only'):
            with self.subTest(mutation=mutation):
                record = self.install(extra=True)
                if mutation == 'missing':
                    record['extra_font_copies'].pop()
                elif mutation == 'duplicate':
                    record['extra_font_copies'][1] = dict(record['extra_font_copies'][0])
                elif mutation in ('destination', 'source', 'sha256'):
                    record['extra_font_copies'][0][mutation] = 'WRONG'
                elif mutation == 'input_only':
                    del record['extra_font_copies']
                else:
                    del record['extra_font_input']
                with self.assertRaises((AssertionError, KeyError)):
                    resource_view.after(record)


    def split_mount_store(self):
        """An installed store: the composed runtime and the base layer beside it. A composed image is the relative link into
        the layer that frostline_derive.py makes; 'Kept' is one derive leaves a real file (its LINK_KEEP set)."""
        layer = self.work / 'layer'
        shared = 'System/Library/PrivateFrameworks/Other.framework'
        cryptex = 'System/Cryptexes/OS/System/Library/PrivateFrameworks/Web.framework'
        kept = 'System/Cryptexes/OS/System/Library/PrivateFrameworks/Kept.framework'
        for framework in (shared, cryptex, kept):
            name = PurePosixPath(framework).name.split('.')[0]
            for leaf in (name, 'Info.plist', 'Assets.car', 'en.lproj/Localizable.strings'):
                write(layer / framework / leaf, ('SYNTHETIC LAYER ' + framework + '/' + leaf).encode())
            write(self.base / framework / 'Info.plist', (layer / framework / 'Info.plist').read_bytes())
            composed = self.base / framework / name
            if composed.exists():
                composed.unlink()
            if framework == kept:
                write(composed, (layer / framework / name).read_bytes(), 0o555)
            else:
                composed.symlink_to(os.path.relpath(layer / framework / name, composed.parent))
        entries = {}
        for parent, dirs, files in os.walk(layer):
            for name in dirs + files:
                relative = os.path.relpath(os.path.join(parent, name), layer)
                entries[relative] = ('d' if name in dirs else 'f', None)
        return layer, {'root': str(layer), 'entries': entries}, (shared, cryptex, kept)

    def split_mount_view(self, base_layer, **kwargs_install):
        real_link = os.link

        def across_mounts(source, destination, **kwargs):
            if Path(source).parts[:len(self.work.parts) + 1][-1] in ('base', 'layer'):
                raise OSError(errno.EXDEV, 'Invalid cross-device link', str(source))
            return real_link(source, destination, **kwargs)

        with patch.object(resource_view.os, 'link', across_mounts):
            return resource_view.install(self.font, self.font_digest, self.prefix(), self.base, base_layer=base_layer, **kwargs_install)

    def test_split_mount_image_resolves_into_the_layers_complete_bundle(self):
        """One-person box: the store is another mount than the view, so nothing of it can be hard linked into the view. An
        image's view link must still end in a folder that holds the bundle's resources, on the layer file's own inode (the
        dyld cache validates by inode), and no image is ever copied."""
        layer, base_layer, (shared, cryptex, kept) = self.split_mount_store()
        split = self.split_mount_view(base_layer)
        one = resource_view.install(self.font, self.font_digest, self.prefix(), self.base, base_layer=base_layer)
        for record in (split, one):
            view = Path(record['view_root'])
            for framework, name in ((shared, 'Other'), (cryptex, 'Web')):
                image = view / framework / name
                self.assertTrue(image.is_symlink() and not os.path.isabs(os.readlink(image)), image)
                real = image.resolve(strict=True)
                self.assertEqual(real, layer / framework / name)
                self.assertEqual(image.stat().st_ino, (layer / framework / name).stat().st_ino)
                self.assertTrue((real.parent / 'Assets.car').is_file())
                self.assertTrue((real.parent / 'en.lproj/Localizable.strings').is_file())
            self.assertFalse([x for x in record['bundle_executable_links'] if x.get('copied')])
            resource_view.after(record)

    def test_split_mount_framework_with_extensions_has_a_regular_executable(self):
        """LaunchServices registers a framework's extensions only when its executable is a regular Mach-O at its view path.
        A composed image (a link into the layer) and a framework only the layer has both become checked copies there; a
        framework without extensions keeps its link."""
        layer, base_layer, (shared, cryptex, _) = self.split_mount_store()
        uuid = (0x1b).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + bytes(range(16))
        dylib = (b'\xcf\xfa\xed\xfe' + bytes(8) + (6).to_bytes(4, 'little') + (1).to_bytes(4, 'little') + (24).to_bytes(4, 'little')
                 + bytes(8) + uuid + bytes(resource_view.VIEW_COPY_MAX))
        only = 'System/Library/Frameworks/Only.framework'
        write(layer / shared / 'Other', dylib)
        write(layer / only / 'Only', dylib, 0o555)
        for framework, folder in ((shared, 'PlugIns'), (only, 'Extensions')):
            write(layer / framework / folder / 'Ext.appex/Info.plist', b'SYNTHETIC EXTENSION PLIST')
        write(layer / only / 'Info.plist', b'SYNTHETIC ONLY PLIST')
        entries = {}
        for parent, dirs, files in os.walk(layer):
            for name in dirs + files:
                relative = os.path.relpath(os.path.join(parent, name), layer)
                entries[relative] = ('d' if name in dirs else 'f', None)
        record = self.split_mount_view({'root': str(layer), 'entries': entries}, ls_bundles=True)
        view = Path(record['view_root'])
        for framework, name in ((shared, 'Other'), (only, 'Only')):
            image = view / framework / name
            self.assertFalse(image.is_symlink(), image)
            self.assertEqual(image.read_bytes(), dylib)
        self.assertEqual(int((view / shared / 'Other').stat().st_mtime), int((layer / shared / 'Other').stat().st_mtime))
        self.assertTrue((view / cryptex / 'Web').is_symlink())
        resource_view.after(record)

    def test_split_mount_real_image_is_a_link_and_never_a_copy(self):
        layer, base_layer, (_, _, kept) = self.split_mount_store()
        record = self.split_mount_view(base_layer)
        image = Path(record['view_root']) / kept / 'Kept'
        self.assertTrue(image.is_symlink())
        self.assertEqual(image.resolve(strict=True), self.base / kept / 'Kept')
        self.assertIn(kept + '/Kept', {x['relative'] for x in record['bundle_executable_degraded']})
        resource_view.after(record)

    def test_split_mount_program_is_a_copy_at_its_view_path_and_other_payload_a_link(self):
        """A bundle's program is started from its view path (the process's bundle), so it is a real file there; the rest of
        the large payload stays the host escape of the layer file."""
        layer, _, _ = self.split_mount_store()
        execute = b'\xcf\xfa\xed\xfe' + bytes(8) + (2).to_bytes(4, 'little') + bytes(resource_view.VIEW_COPY_MAX)
        dylib = b'\xcf\xfa\xed\xfe' + bytes(8) + (6).to_bytes(4, 'little') + bytes(resource_view.VIEW_COPY_MAX)
        app = 'Applications/Service.app'
        write(layer / app / 'Service', execute, 0o555)
        write(layer / app / 'Plugin.dylib', dylib, 0o555)
        write(layer / app / 'Info.plist', b'SYNTHETIC SERVICE PLIST')
        entries = {}
        for parent, dirs, files in os.walk(layer):
            for name in dirs + files:
                relative = os.path.relpath(os.path.join(parent, name), layer)
                entries[relative] = ('d' if name in dirs else 'f', None)
        record = self.split_mount_view({'root': str(layer), 'entries': entries}, ls_bundles=True)
        view = Path(record['view_root'])
        program = view / app / 'Service'
        self.assertFalse(program.is_symlink())
        self.assertEqual(program.read_bytes(), execute)
        self.assertEqual(stat.S_IMODE(program.stat().st_mode), 0o555)
        self.assertTrue((view / app / 'Plugin.dylib').is_symlink())
        resource_view.after(record)

    def test_a_complete_runtime_has_its_apps_programs_as_files_of_the_view(self):
        """iOS 27.2 is one complete runtime, its own layer. LaunchServices' scanner opens a bundle's program without following a link and wants its
        real path inside the bundle; every other large file stays a link. A composed runtime beside its layer is made as before."""
        layer = self.work / 'layer'
        uuid = (0x1b).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + bytes(range(16))

        def macho(kind):
            return (b'\xcf\xfa\xed\xfe' + bytes(8) + kind.to_bytes(4, 'little') + (1).to_bytes(4, 'little') + (24).to_bytes(4, 'little')
                    + bytes(8) + uuid + bytes(resource_view.VIEW_COPY_MAX))
        app, extension = 'Applications/Service.app', 'System/Library/ExtensionKit/Extensions/Picture.appex'
        for bundle, program in ((app, 'Service'), (extension, 'Picture')):
            for root in (layer, self.base):
                write(root / bundle / program, macho(2), 0o555)
                write(root / bundle / 'Plugin.dylib', macho(6), 0o555)
                write(root / bundle / 'Info.plist', b'SYNTHETIC SERVICE PLIST')

        def view(root):
            entries = {}
            for parent, dirs, files in os.walk(root):
                for name in dirs + files:
                    path = os.path.join(parent, name)
                    entries[os.path.relpath(path, root)] = ('l', os.readlink(path)) if os.path.islink(path) else ('d' if name in dirs else 'f', None)
            record = self.split_mount_view({'root': str(root), 'entries': entries}, ls_bundles=True)
            resource_view.after(record)
            return record, Path(record['view_root'])
        record, made = view(self.base)
        for rel in (app + '/Service', extension + '/Picture'):
            fd = os.open(made / rel, os.O_RDONLY | os.O_NOFOLLOW)
            self.addCleanup(os.close, fd)
            self.assertEqual(os.read(fd, 1 << 20), macho(2))
            self.assertEqual(stat.S_IMODE((made / rel).stat().st_mode), 0o555)
            self.assertIn(rel, {x['relative'] for x in record['bundle_executable_links'] if x['copied']})
        self.assertTrue((made / app / 'Plugin.dylib').is_symlink())
        record, made = view(layer)   # the default iOS: composed files that lie on another mount than the view stay links
        self.assertTrue((made / app / 'Service').is_symlink())

    def test_the_programs_we_start_are_files_of_the_view_where_the_runtime_brings_them(self):
        """A runtime with its own files has no added file under usr/libexec, so the whole folder was a link out of the view, and a process
        started there has no main bundle (MEASURED: trustd ended at its first question, and no certificate was judged)."""
        layer, _, _ = self.split_mount_store()
        uuid = (0x1b).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + bytes(range(16))
        program = (b'\xcf\xfa\xed\xfe' + bytes(8) + (2).to_bytes(4, 'little') + (1).to_bytes(4, 'little') + (24).to_bytes(4, 'little')
                   + bytes(8) + uuid + bytes(resource_view.VIEW_COPY_MAX))
        started, other = ('usr/libexec/trustd', 'usr/libexec/securityd'), 'usr/libexec/another'
        for rel in (*started, other):
            for root in (layer, self.base):
                write(root / rel, program + rel.encode(), 0o555)
        for of_the_layer in (started, ()):   # and a runtime whose layer has none of them: the folder stays the link it was
            if not of_the_layer:
                shutil.rmtree(layer / 'usr')
            entries = {}
            for parent, dirs, files in os.walk(layer):
                for name in dirs + files:
                    relative = os.path.relpath(os.path.join(parent, name), layer)
                    entries[relative] = ('d' if name in dirs else 'f', None)
            record = self.split_mount_view({'root': str(layer), 'entries': entries}, ls_bundles=True)
            view = Path(record['view_root'])
            real = [rel for rel in started if (view / rel).resolve(strict=True) == view / rel]
            self.assertEqual(real, list(of_the_layer))
            for rel in real:
                self.assertEqual((view / rel).read_bytes(), program + rel.encode())
                self.assertEqual(stat.S_IMODE((view / rel).stat().st_mode), 0o555)
                self.assertIn(rel, {x['relative'] for x in record['bundle_executable_links'] if x['copied']})
            self.assertNotEqual((view / other).resolve(strict=True), view / other)
            resource_view.after(record)

    def test_a_program_we_start_is_a_file_only_where_both_have_it(self):
        """The default iOS has them in its layer and not in the composed runtime: its view is made as before. Where the folder is one of the view for another
        reason, a program that the layer lacks, a link and a file that is no program stay links."""
        layer, base_layer, _ = self.split_mount_store()
        program = b'\xcf\xfa\xed\xfe' + bytes(8) + (2).to_bytes(4, 'little') + (1).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + bytes(8) + (0x1b).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + bytes(range(16))
        trustd, securityd = 'usr/libexec/trustd', 'usr/libexec/securityd'
        merged = set()

        def view(**changes):
            entries = {}
            for parent, dirs, files in os.walk(layer):
                for name in dirs + files:
                    relative = os.path.relpath(os.path.join(parent, name), layer)
                    entries[relative] = ('d' if name in dirs else 'f', None)
            plan = resource_view._layer_plan

            def planned(*args, **kwargs):
                made = plan(*args, **kwargs)
                merged.clear()
                merged.update(made['merge'])
                if changes.get('folder'):
                    made['merge'] |= {'usr', 'usr/libexec'}
                return made
            with patch.object(resource_view, '_layer_plan', planned):
                record = self.split_mount_view({'root': str(layer), 'entries': entries})
            resource_view.after(record)
            return Path(record['view_root'])

        for rel in (trustd, securityd):
            write(layer / rel, program, 0o555)
        view()
        self.assertNotIn('usr/libexec', merged)   # the default iOS
        write(self.base / trustd, program, 0o555)
        (layer / trustd).unlink()
        (self.base / securityd).symlink_to(layer / securityd)
        made = view(folder=True)
        self.assertTrue((made / trustd).is_symlink())   # the layer has none
        self.assertTrue((made / securityd).is_symlink())   # a link in the runtime
        (self.base / securityd).unlink()
        write(self.base / securityd, b'#!/bin/sh\n', 0o555)
        self.assertTrue((view(folder=True) / securityd).is_symlink())   # no program

    def test_a_runtime_that_brings_all_its_flag_files_has_them_all_read(self):
        """libsystem_featureflags follows no link to a flag file, but it does follow one to their folder. The default runtime has added files there,
        so its folder is opened and only NOFOLLOW_FILES are read; one with no added file (iOS 27.2) is read as Apple made it."""
        layer, _, _ = self.split_mount_store()
        flags = 'System/Library/FeatureFlags/'
        rels = [flags + 'Domain/UIKit.plist', flags + 'Domain/Another.plist', flags + 'Global.plist']
        for rel in rels:
            for root in (layer, self.base):
                write(root / rel, b'SYNTHETIC FLAGS ' + rel.encode())
        entries = {}
        for parent, dirs, files in os.walk(layer):
            for name in dirs + files:
                relative = os.path.relpath(os.path.join(parent, name), layer)
                entries[relative] = ('d' if name in dirs else 'f', None)
        view = Path(self.split_mount_view({'root': str(layer), 'entries': entries}, ls_bundles=True)['view_root'])
        for rel in rels:
            fd = os.open(view / rel, os.O_RDONLY | os.O_NOFOLLOW)
            self.addCleanup(os.close, fd)
            self.assertEqual(os.read(fd, 200), b'SYNTHETIC FLAGS ' + rel.encode())

    def preference_bundles_layer(self):
        """A layer with Settings pane bundles: directly in PreferenceBundles, in one of its grouping folders (Privacy), with a
        bundle nested in a pane bundle, and an unrelated layer-only bundle elsewhere."""
        layer = self.work / 'layer'
        panes = ('System/Library/PreferenceBundles/KeyboardSettings.bundle',
                 'System/Library/PreferenceBundles/Privacy/HealthPrivacySettings.bundle',
                 'System/Cryptexes/App/System/Library/PreferenceBundles/SafariSettings.bundle')
        self.pane_code = b'\xcf\xfa\xed\xfe' + bytes(8) + (8).to_bytes(4, 'little') + bytes(resource_view.VIEW_COPY_MAX)
        for pane in panes:
            name = PurePosixPath(pane).name.split('.')[0]
            write(layer / pane / name, self.pane_code, 0o555)
            for leaf in ('Info.plist', 'en.lproj/Localizable.strings', 'Inner.bundle/Info.plist'):
                write(layer / pane / leaf, ('SYNTHETIC LAYER ' + pane + '/' + leaf).encode())
        alias = 'System/Library/PreferenceBundles/SafariSettings.bundle'   # the runtime's link into the App cryptex
        (layer / alias).symlink_to('../../../System/Cryptexes/App/System/Library/PreferenceBundles/SafariSettings.bundle')
        other = 'System/Library/Other/Elsewhere.bundle'
        write(layer / other / 'Info.plist', b'SYNTHETIC ELSEWHERE PLIST')
        entries = {}
        for parent, dirs, files in os.walk(layer):
            for name in dirs + files:
                path = os.path.join(parent, name)
                relative = os.path.relpath(path, layer)
                entries[relative] = (('l', os.readlink(path)) if os.path.islink(path) else
                                     ('d', None) if name in dirs else ('f', None))
        return layer, {'root': str(layer), 'entries': entries}, panes + (alias,), other

    def test_settings_pane_bundles_are_real_directories_inside_the_view(self):
        """Settings derives a pane's plugin location from the pane bundle's own folder as NSBundle reports it, with symlinks
        resolved, and puts the simulator root in front of any folder outside it. A pane bundle that is a link into the layer
        resolved outside the root, the root went in front a second time and every lazily loaded General pane (Keyboard,
        Fonts, Language & Region, Dictionary) showed the controller error view. A pane bundle, and the folders above it, are
        real view directories, so the folder stays inside the root on one mount and on two; nothing else changes."""
        layer, base_layer, panes, other = self.preference_bundles_layer()
        for record in (resource_view.install(self.font, self.font_digest, self.prefix(), self.base, base_layer=base_layer),
                       self.split_mount_view(base_layer)):
            view = Path(record['view_root'])
            for pane in panes:
                bundle = view / pane
                name = PurePosixPath(pane).name.split('.')[0]
                real = Path(os.path.realpath(bundle))
                self.assertTrue(real.is_relative_to(view), (pane, real))   # the folder NSBundle reports stays in the root
                self.assertTrue(real.is_dir() and not real.is_symlink(), pane)
                self.assertFalse((real / 'Info.plist').is_symlink(), pane)
                self.assertEqual((real / 'Info.plist').read_bytes(), (layer / pane / 'Info.plist').read_bytes())
                code = real / name   # the image -[NSBundle classNamed:] checks: a regular file at its view path
                self.assertFalse(code.is_symlink(), pane)
                self.assertEqual(code.read_bytes(), self.pane_code)
                self.assertEqual(stat.S_IMODE(code.stat().st_mode), 0o555)
                self.assertTrue((real / 'Inner.bundle').is_symlink(), pane)
            self.assertTrue((view / panes[-1]).is_symlink())   # the runtime's own link, kept, now resolving inside the view
            self.assertTrue((view / other).is_symlink() or (view / PurePosixPath(other).parent).is_symlink())
            resource_view.after(record)

    def test_the_feature_files_that_apple_needs_as_files_are_no_links(self):
        """iOS reads a feature's file only when it is no link (O_NOFOLLOW). A link reads as a missing file and its features as off: the TV
        provider service threw at every start for want of VSA.plist, and the agent of Family Controls ended, and
        AlarmKit never opened. Every other domain stays a link, which costs a start nothing."""
        domain = 'System/Library/FeatureFlags/Domain/'
        real = ('VSA', 'FamilyControls', 'MobileTimerFlags', 'TCC', 'UIKit', 'Keyboards', 'TextInputUI')
        for name in (*real, 'Photos'):
            write(self.base / (domain + name + '.plist'), b'SYNTHETIC FEATURES ' + name.encode())
        ours = self.work / 'SwiftUI.plist'   # a file of ours in that folder makes it a real one, as in every kit
        write(ours, b'SYNTHETIC FEATURES SwiftUI')
        ours_row = {'relative': domain + 'SwiftUI.plist', 'source': str(ours), 'sha256': digest(ours.read_bytes()), 'size': ours.stat().st_size}
        record = resource_view.install(self.font, self.font_digest, self.prefix(), self.base, runtime_additions={'receipt_sha256': digest(b'SYNTHETIC'), 'resources': [ours_row]})
        view = Path(record['view_root'])
        for name in real:
            self.assertTrue(stat.S_ISREG((view / (domain + name + '.plist')).lstat().st_mode), name)
        self.assertTrue((view / (domain + 'Photos.plist')).is_symlink())

    def escape_view(self):
        """A view with escapes: three languages in one framework, two in another."""
        layer, base_layer, (shared, cryptex, _) = self.split_mount_store()
        for language in (shared + '/fr.lproj', shared + '/de.lproj', cryptex + '/fr.lproj'):
            write(layer / language / 'Localizable.strings', b'SYNTHETIC LANGUAGE')
            base_layer['entries'].update({language: ('d', None), language + '/Localizable.strings': ('f', None)})
        record = resource_view.install(self.font, self.font_digest, self.prefix(), self.base, base_layer=base_layer)
        return layer, record, Path(record['view_root']), shared, cryptex

    def test_languages_lead_through_one_short_link_per_folder(self):
        layer, record, view, shared, cryptex = self.escape_view()
        escapes = {x['relative']: x for x in record['base_layer_links'] + record['symlinks'] if x.get('escape')}
        for language in (shared + '/en.lproj', shared + '/fr.lproj', shared + '/de.lproj', cryptex + '/fr.lproj'):
            self.assertEqual(escapes[language]['target'], '/Volumes/SystemRoot' + str(layer / language), 'the record says the whole text')
        folders = {x['relative']: x['target'] for x in record['folder_links']}
        self.assertEqual(len(set(folders.values())), len(folders), 'one link per folder')
        self.assertEqual(set(folders.values()), {'/Volumes/SystemRoot' + str(layer / f) for f in (shared, cryptex)})
        for relative, link in escapes.items():
            text = os.readlink(view / relative)
            if PurePosixPath(relative).name not in ('fr.lproj', 'de.lproj'):
                self.assertEqual(text, link['target'], 'one link to follow, not two, for what every start reads')
                continue
            folder, name = os.path.split(os.path.normpath(os.path.join(os.path.dirname(relative), text)))
            self.assertLess(len(text), 60, 'ext4 keeps it in the inode')
            self.assertEqual(folders[folder] + '/' + name, link['target'])
            # what a guest reaches: the folder link inside the view, then the host folder
            here = PurePosixPath('/runtime-resources')
            self.assertEqual(guest_link_target(view.parent, (here / relative).parent, text), view / folder / name)
            self.assertEqual(guest_link_target(view.parent, here / folder, os.readlink(view / folder)) / name, Path(link['resolved']))
        self.assertEqual(os.readlink(view / shared / 'de.lproj').rpartition('/')[0], os.readlink(view / shared / 'fr.lproj').rpartition('/')[0])
        for link in record['base_layer_links'] + record['symlinks']:
            if not link.get('escape'):
                self.assertEqual(os.readlink(view / link['relative']), link['target'], 'any other link keeps its own text')
        self.assertEqual(resource_view.after(record), record)

    def test_after_rejects_a_changed_folder_link(self):
        def swap(path, text):
            path.unlink()
            path.symlink_to(text)

        for change in ('swapped', 'swapped_in_the_record_too', 'other_folder', 'unknown_folder', 'too_few_steps_up', 'additional',
                       'additional_in_the_record_too', 'a_real_folder', 'missing'):
            with self.subTest(change=change):
                shutil.rmtree(self.work / 'layer', ignore_errors=True)
                _, record, view, shared, cryptex = self.escape_view()
                resource_view.after(record)
                away = '/Volumes/SystemRoot' + str(self.work)
                link = view / shared / 'fr.lproj'
                text = os.readlink(link)
                folder = os.path.normpath(os.path.join(shared, text, '..'))
                if change.startswith('swapped'):
                    swap(view / folder, away)
                    if change.endswith('too'):
                        next(x for x in record['folder_links'] if x['relative'] == folder)['target'] = away
                elif change == 'other_folder':
                    deeper = cryptex.count('/') - shared.count('/')
                    swap(link, os.readlink(view / cryptex / 'fr.lproj')[3 * deeper:])
                elif change == 'unknown_folder':
                    swap(link, '../' * (shared.count('/') + 1) + resource_view.FOLDERS + '/999/fr.lproj')
                elif change == 'too_few_steps_up':
                    swap(link, text[3:])
                elif change.startswith('additional'):
                    (view / resource_view.FOLDERS / '999').symlink_to(away)
                    if change.endswith('too'):
                        record['folder_links'].append({'relative': resource_view.FOLDERS + '/999', 'target': away})
                else:
                    (view / folder).unlink()
                    if change == 'a_real_folder':
                        (view / folder).mkdir()
                with self.assertRaises((AssertionError, FileNotFoundError)):
                    resource_view.after(record)

    def test_a_view_from_before_folder_links_says_the_same(self):
        """An update builds the new view beside the old one and carries the shared cache over when the two say the same."""
        cache_spec = importlib.util.spec_from_file_location('view_cache_folders', Path(__file__).with_name('view_cache.py'))
        view_cache = importlib.util.module_from_spec(cache_spec)
        cache_spec.loader.exec_module(view_cache)
        _, record, view, shared, _ = self.escape_view()
        donor = self.work / 'donor'
        old = donor / 'runtime-resources'
        donor.mkdir()
        shutil.copytree(view, old, symlinks=True, copy_function=lambda a, b: os.link(a, b, follow_symlinks=False))
        shutil.rmtree(old / resource_view.FOLDERS)
        for link in record['base_layer_links'] + record['symlinks']:
            if link.get('escape'):
                (old / link['relative']).unlink()
                (old / link['relative']).symlink_to(link['target'])
        (donor / 'donor.json').write_text('{"key": {}}')

        def compared(new, before):
            texts = [resource_view.whole_texts(view_cache._donor_links(top)) for top in (new, before / 'runtime-resources')]
            return view_cache._lineage(new, before, texts[1], texts[0], {}, resource_view.FOLDERS)

        self.assertNotEqual(view_cache._donor_links(view), view_cache._donor_links(old))
        self.assertEqual(compared(view, donor)['structure'], 0)
        moved = old / shared / 'fr.lproj'
        moved.unlink()
        moved.symlink_to('/Volumes/SystemRoot/elsewhere/fr.lproj')
        self.assertEqual(compared(view, donor)['structure_sample'], [shared + '/fr.lproj'])


if __name__ == '__main__':
    unittest.main()
