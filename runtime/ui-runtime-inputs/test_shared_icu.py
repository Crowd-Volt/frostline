"""Synthetic only: no Apple bytes, native launch, Landlock syscall or host mutation.

The inherited confinement call is mocked for successful shared installations.
These tests establish verifier behavior, never native write-denial qualification.
"""
import ast
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import types
import unittest
from unittest.mock import patch

import test_resource_view as fixtures

rv = fixtures.resource_view


NEEDS = Path(__file__).resolve().parents[1] / 'arm-workqueue/incremental_admission.py'
MISSING = ('needs runtime/arm-workqueue/incremental_admission.py (the launcher loads it): added in 868f9ba49 on '
           'tooling/r32-ship-incremental-admission, never merged into main')


class SharedICUTests(unittest.TestCase):
    setUp = fixtures.ResourceViewTests.setUp
    prefix = fixtures.ResourceViewTests.prefix
    install = fixtures.ResourceViewTests.install

    def shared(self, **overrides):
        prefix = self.prefix()
        options = dict(glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                       icu_directory=self.icu, icu_digest=self.icu_digest,
                       icu_shared=True, icu_shared_outputs=[prefix])
        options.update(overrides)
        with patch.object(rv, '_restrict_icu_writes', return_value=3) as enforce:
            result = rv.install(self.font, self.font_digest, prefix, self.base, **options)
        enforce.assert_called_once_with([str(p) for p in options['icu_shared_outputs']])
        return result

    def clone_icu(self):
        self.counter += 1
        result = self.work / ('icu-clone-' + str(self.counter))
        shutil.copytree(self.icu, result)
        return result

    def test_default_and_explicit_off_keep_independent_copy_receipts(self):
        with patch.object(rv, '_restrict_icu_writes', side_effect=AssertionError('guard called')):
            first = self.install(icu=True)
            prefix = self.prefix()
            second = rv.install(self.font, self.font_digest, prefix, self.base,
                glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=False)
        for result in (first, second):
            self.assertFalse({'icu_mode', 'icu_links', 'icu_shared_protection'} & result.keys())
            for item in result['icu_copies']:
                path = Path(item['destination'])
                self.assertEqual(path.read_bytes(), self.icu_bytes[item['relative']])
                self.assertEqual(path.stat().st_nlink, 1)
                self.assertFalse(os.path.samefile(path, item['source']))
                other = Path(second['view_root'] if result is first else first['view_root']) / item['relative']
                self.assertFalse(os.path.samefile(path, other))
            self.assertEqual(rv.after(result), result)

    def test_copy_noalias_hardlink_and_regular_file_guards_remain(self):
        for mutation in ('hardlink', 'source_link', 'symlink'):
            result = self.install(icu=True)
            node = Path(result['icu_copies'][0]['destination'])
            if mutation == 'hardlink':
                os.link(node, self.work / ('alias-' + str(self.counter)))
            else:
                node.unlink()
                source = Path(result['icu_copies'][0]['source'])
                if mutation == 'source_link':
                    os.link(source, node)
                else:
                    node.symlink_to(source)
            with self.assertRaises(AssertionError):
                rv.after(result)

    def test_shared_exact_links_inventory_and_repeated_after(self):
        before = {str(p): fixtures.snapshot(p) for p in (self.icu, self.base, self.font, self.glyph)}
        result = self.shared()
        self.assertEqual(result['icu_mode'], 'shared')
        self.assertNotIn('icu_copies', result)
        self.assertEqual(len(result['icu_links']), 2)
        self.assertEqual({p['relative'] for p in result['icu_links']}, set(self.icu_pins))
        for link in result['icu_links']:
            node = Path(link['destination'])
            self.assertTrue(node.is_symlink())
            self.assertEqual(os.readlink(node), rv.DARLING_HOST_ROOT + link['source'])
            self.assertEqual(link['namespace'], 'darling-host-escape')
            self.assertEqual(link['source_identity'], rv._identity(Path(link['source'])))
            self.assertEqual(link['sha256'], self.icu_pins[link['relative']]['sha256'])
            native = fixtures.guest_link_target(Path(result['view_root']).parent,
                '/runtime-resources/usr/share/icu', os.readlink(node))
            self.assertEqual(native, Path(link['source']))
            self.assertEqual(native.read_bytes(), self.icu_bytes[link['relative']])
        self.assertEqual(result['icu_shared_protection']['allowed_outputs'], [str(Path(result['view_root']).parent)])
        self.assertEqual(result['icu_shared_protection']['abi'], 3)
        self.assertEqual(rv.after(result), result)
        self.assertEqual(rv.after(result), result)
        self.assertEqual({str(p): fixtures.snapshot(p) for p in (self.icu, self.base, self.font, self.glyph)}, before)

    def test_shared_missing_pairs_namespace_and_output_arguments_fail_before_links(self):
        cases = [dict(icu_directory=self.icu), dict(icu_digest=self.icu_digest),
                 dict(icu_shared=True),
                 dict(icu_shared=True, icu_directory=self.icu, icu_digest=self.icu_digest),
                 dict(icu_shared_outputs=[self.work]),
                 dict(icu_shared='true')]
        for options in cases:
            prefix = self.prefix()
            with self.subTest(options=options), patch.object(rv, '_restrict_icu_writes') as enforce:
                with self.assertRaises(AssertionError):
                    rv.install(self.font, self.font_digest, prefix, self.base, **options)
                enforce.assert_not_called()
                self.assertFalse((prefix / 'runtime-resources').exists())
        prefix = self.prefix()
        with self.assertRaisesRegex(AssertionError, 'explicit confined output'):
            rv.install(self.font, self.font_digest, prefix, self.base,
                glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=True)
        self.assertFalse((prefix / 'runtime-resources').exists())

    def test_shared_rejects_writable_source_and_noncanonical_namespace(self):
        source = self.icu / 'icudt78l.dat'
        alias = self.work / 'aliased-input'
        alias.symlink_to(self.icu, target_is_directory=True)
        parent_alias = self.work / 'parent-alias'
        parent_alias.symlink_to(self.work, target_is_directory=True)
        cases = [dict(icu_directory=alias), dict(icu_directory=parent_alias / self.icu.name),
                 dict(icu_shared_outputs=[self.work]), dict(icu_shared_outputs=[self.icu])]
        for options in cases:
            with self.subTest(options=options), self.assertRaises(AssertionError):
                self.shared(**options)
        os.link(source, self.work / 'input-hardlink')
        with self.assertRaisesRegex(AssertionError, 'unaliased'):
            self.shared()

    def test_shared_authenticates_receipt_metadata_consumer_and_exact_inventory(self):
        for mutation in ('consumer', 'kind', 'provenance', 'mode', 'size', 'hash', 'duplicate', 'extra', 'missing'):
            source = self.clone_icu()
            value = json.loads((source / 'receipt.json').read_text())
            if mutation == 'consumer':
                value['consumer']['sha256'] = '0' * 64
            elif mutation == 'kind':
                value['kind'] = 'other'
            elif mutation == 'provenance':
                value['source_full_manifest_sha256'] = '0' * 64
            elif mutation in ('mode', 'size', 'hash'):
                key = 'sha256' if mutation == 'hash' else mutation
                value['entries'][0][key] = '0' * 64 if key == 'sha256' else value['entries'][0][key] + 1
            elif mutation == 'duplicate':
                value['entries'][1] = copy.deepcopy(value['entries'][0])
            elif mutation == 'extra':
                value['entries'].append(copy.deepcopy(value['entries'][0]))
            else:
                value['entries'].pop()
            new_pin = fixtures.receipt(source / 'receipt.json', value)
            with self.subTest(mutation=mutation), self.assertRaises(AssertionError):
                self.shared(icu_directory=source, icu_digest=new_pin)

    def test_guard_refuses_non_linux_pin_change_and_failure_before_links(self):
        # Actual pinned Python guard refuses before loading ctypes/syscalls.
        with patch.object(platform, 'system', return_value='SYNTHETIC'):
            with self.assertRaisesRegex(RuntimeError, 'measured Linux ARM lane'):
                rv._restrict_icu_writes([str(self.work)])
        for failure in ('pin', 'unsupported', 'abi'):
            prefix = self.prefix()
            options = dict(glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                           icu_directory=self.icu, icu_digest=self.icu_digest,
                           icu_shared=True, icu_shared_outputs=[prefix])
            if failure == 'pin':
                manager = patch.object(rv, 'ICU_WRITE_GUARD_SHA', '0' * 64)
            elif failure == 'unsupported':
                manager = patch.object(rv, '_restrict_icu_writes', side_effect=RuntimeError('unsupported'))
            else:
                manager = patch.object(rv, '_restrict_icu_writes', return_value=2)
            with self.subTest(failure=failure), manager:
                with self.assertRaises((AssertionError, RuntimeError)):
                    rv.install(self.font, self.font_digest, prefix, self.base, **options)
            self.assertFalse((prefix / 'runtime-resources').exists())

    def test_before_input_tamper_and_changes_during_confinement_are_refused(self):
        original = self.icu
        for mutation in ('bytes', 'receipt', 'extra', 'source_symlink', 'replacement_during_guard'):
            self.icu = self.clone_icu()
            source = self.icu / 'icudt78l.dat'
            prefix = self.prefix()
            if mutation == 'bytes':
                source.write_bytes(b'X' + source.read_bytes()[1:])
            elif mutation == 'receipt':
                (self.icu / 'receipt.json').write_bytes(b'{}')
            elif mutation == 'extra':
                fixtures.write(self.icu / 'extra', b'extra')
            elif mutation == 'source_symlink':
                source.rename(self.icu.with_name('moved-' + str(self.counter)))
                source.symlink_to(self.icu.with_name('moved-' + str(self.counter)))
            def confine(outputs):
                if mutation == 'replacement_during_guard':
                    moved = self.icu.with_name('replaced-' + str(self.counter))
                    source.rename(moved)
                    fixtures.write(source, moved.read_bytes())
                return 3
            with self.subTest(mutation=mutation), patch.object(rv, '_restrict_icu_writes', side_effect=confine):
                with self.assertRaises((AssertionError, OSError)):
                    rv.install(self.font, self.font_digest, prefix, self.base,
                        glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                        icu_directory=self.icu, icu_digest=self.icu_digest,
                        icu_shared=True, icu_shared_outputs=[prefix])
            self.assertFalse((prefix / 'runtime-resources').exists())
            self.icu = original

    def test_after_checks_source_bytes_identity_owner_mode_and_receipt(self):
        original = self.icu
        for mutation in ('bytes', 'mode', 'replacement', 'hardlink', 'receipt', 'owner', 'root'):
            self.icu = self.clone_icu()
            result = self.shared()
            source = self.icu / 'icudt78l.dat'
            if mutation == 'bytes':
                source.write_bytes(b'X' + source.read_bytes()[1:])
            elif mutation == 'mode':
                source.chmod(0o444)
            elif mutation in ('replacement', 'receipt', 'root'):
                source = self.icu / 'receipt.json' if mutation == 'receipt' else self.icu if mutation == 'root' else source
                moved = source.with_name(source.name + '-moved')
                source.rename(moved)
                if mutation == 'root':
                    shutil.copytree(moved, source)
                else:
                    fixtures.write(source, moved.read_bytes(), 0o600 if mutation == 'receipt' else 0o644)
            elif mutation == 'hardlink':
                os.link(source, self.work / ('hardlink-' + str(self.counter)))
            else:
                # Do not chown fixtures or host paths; synthesize one changed UID.
                original_lstat = Path.lstat
                def changed_owner(path, *args, **kwargs):
                    value = original_lstat(path, *args, **kwargs)
                    if path == source:
                        fields = list(value); fields[4] += 1
                        return os.stat_result(fields)
                    return value
                with patch.object(Path, 'lstat', changed_owner), self.assertRaises(AssertionError):
                    rv.after(result)
                self.icu = original
                continue
            with self.subTest(mutation=mutation), self.assertRaises((AssertionError, OSError)):
                rv.after(result)
            self.icu = original

    def test_after_checks_link_target_node_and_parent_identity(self):
        for mutation in ('native_absolute', 'equivalent_target', 'wrong_source', 'regular_copy',
                         'replacement_link', 'parent_symlink', 'parent_replacement', 'extra'):
            result = self.shared()
            node = Path(result['icu_links'][0]['destination'])
            source = result['icu_links'][0]['source']
            old = node.with_name(node.name + '-old')
            if mutation in ('native_absolute', 'equivalent_target', 'wrong_source'):
                target = source if mutation == 'native_absolute' else rv.DARLING_HOST_ROOT + '/./' + source.lstrip('/') if mutation == 'equivalent_target' else rv.DARLING_HOST_ROOT + result['icu_links'][1]['source']
                node.unlink(); node.symlink_to(target)
            elif mutation == 'regular_copy':
                node.unlink(); fixtures.write(node, Path(source).read_bytes(), 0o444)
            elif mutation == 'replacement_link':
                node.rename(old); node.symlink_to(os.readlink(old)); old.unlink()
            elif mutation in ('parent_symlink', 'parent_replacement'):
                parent = node.parent
                moved = parent.with_name('old-icu')
                parent.rename(moved)
                if mutation == 'parent_symlink':
                    parent.symlink_to(moved, target_is_directory=True)
                else:
                    parent.mkdir(mode=0o700)
                    for child in list(moved.iterdir()):
                        child.rename(parent / child.name)
                    moved.rmdir()
            else:
                fixtures.write(node.parent / 'extra', b'extra')
            with self.subTest(mutation=mutation), self.assertRaises((AssertionError, OSError)):
                rv.after(result)

    def test_after_requires_complete_link_bindings_and_confined_output_identity(self):
        for mutation in ('missing', 'duplicate', 'source', 'sha256', 'target', 'namespace', 'input_only',
                         'links_only', 'copy_mode', 'copies', 'glyph', 'abi', 'outputs', 'output_replacement'):
            result = self.shared()
            if mutation == 'missing':
                result['icu_links'].pop()
            elif mutation == 'duplicate':
                result['icu_links'][1] = copy.deepcopy(result['icu_links'][0])
            elif mutation in ('source', 'sha256', 'target', 'namespace'):
                result['icu_links'][0][mutation] = 'WRONG'
            elif mutation == 'input_only':
                del result['icu_links']
            elif mutation == 'links_only':
                del result['icu_input']
            elif mutation == 'copy_mode':
                del result['icu_mode']
            elif mutation == 'copies':
                result['icu_copies'] = []
            elif mutation == 'glyph':
                del result['glyph_input']
            elif mutation == 'abi':
                result['icu_shared_protection']['abi'] = 2
            elif mutation == 'outputs':
                result['icu_shared_protection']['allowed_outputs'] = [str(self.work)]
            else:
                output = Path(result['view_root']).parent
                moved = output.with_name(output.name + '-moved')
                output.rename(moved)
                output.mkdir(mode=0o700)
                for child in list(moved.iterdir()):
                    child.rename(output / child.name)
            with self.subTest(mutation=mutation), self.assertRaises((AssertionError, OSError, KeyError)):
                rv.after(result)

    @unittest.skipUnless(NEEDS.is_file(), MISSING)
    def test_cli_rejects_unpaired_and_unprotected_shared_requests_before_native(self):
        spec = importlib.util.spec_from_file_location('shared_icu_app_cli',
            Path(__file__).parent.parent / 'demoapp-launch/run.py')
        cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
        required = ['run.py', '--core-record', 'unused', '--core-sha256', 'unused',
                    '--app-directory', 'unused', '--runtime-composition', 'unused', '--runtime-receipt', 'unused']
        pairs = ['--font-input', str(self.font), '--font-receipt', self.font_digest,
                 '--icu-input', str(self.icu), '--icu-receipt', self.icu_digest,
                 '--glyph-input', str(self.glyph), '--glyph-receipt', self.glyph_digest]
        cases = [(['--icu-input', str(self.icu)], 'required together'),
                 (['--icu-receipt', self.icu_digest], 'required together'),
                 (['--icu-shared'], 'requires paired ICU'),
                 (pairs + ['--icu-shared'], 'requires paired ICU'),
                 (pairs + ['--icu-shared', '--software-display', '--dns-sd-build', 'unused'], 'required together')]
        for flags, message in cases:
            with self.subTest(flags=flags), patch.object(sys, 'argv', required + flags), \
                    patch.object(cli.platform, 'system', return_value='SYNTHETIC-NO-NATIVE'), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as stopped:
                    cli.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(message, errors.getvalue())

    def test_url_control_resource_block_off_copy_shared_and_invalid_configs(self):
        # Execute ONLY the actual Python resource-view integration block; never
        # enter main, compile a native fixture, launch a helper or use any core.
        tool = Path(__file__).parent.parent
        tree = ast.parse((tool / 'arm-url-components/run.py').read_text())
        block = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
                     and ast.unparse(node.test) == 'view is not None')
        code = compile(ast.Module(body=[block], type_ignores=[]), '<url-resource-block>', 'exec')
        pair = lambda directory, digest: dict(directory=str(directory), receipt_sha256=digest)
        base_view = dict(font=pair(self.font, self.font_digest), glyph=pair(self.glyph, self.glyph_digest))
        def require(ok, message):
            if not ok:
                raise ValueError(message)
        def run_block(view):
            prefix = self.prefix()
            state = dict(view=view, require=require,
                         A=types.SimpleNamespace(load=lambda name, path: rv),
                         tool=tool, sha=rv.sha, record={}, prefix=str(prefix),
                         runtime=dict(runtime_root=str(self.base)), run=prefix,
                         env={'DYLD_ROOT_PATH': 'original-loader-root'})
            with patch.object(rv, '_restrict_icu_writes', return_value=3) as enforce:
                exec(code, state)
            return state, enforce
        for mode in ('off', 'copy', 'shared'):
            view = copy.deepcopy(base_view)
            if mode != 'off':
                view['icu'] = pair(self.icu, self.icu_digest)
            if mode == 'shared':
                view['icu_shared'] = True
            state, enforce = run_block(view)
            result = state['record']['resource_view']
            self.assertEqual(state['env']['IPHONE_SIMULATOR_ROOT'], rv.DARLING_HOST_ROOT + result['view_root'])
            self.assertEqual(state['env']['DYLD_ROOT_PATH'], rv.DARLING_HOST_ROOT + result['dyld_root'])
            if mode == 'off':
                self.assertNotIn('icu_input', result)
                enforce.assert_not_called()
            elif mode == 'copy':
                self.assertIn('icu_copies', result)
                enforce.assert_not_called()
            else:
                self.assertEqual(result['icu_mode'], 'shared')
                enforce.assert_called_once_with([str(state['run'])])
                self.assertEqual(result['icu_shared_protection']['allowed_outputs'], [str(state['run'])])
        for view in (dict(base_view, icu_shared=True), dict(base_view, icu_shared='true'),
                     dict(base_view, unexpected=True),
                     dict(base_view, icu={'directory': str(self.icu)})):
            with self.subTest(view=view), self.assertRaises((ValueError, KeyError)):
                run_block(view)


if __name__ == '__main__':
    unittest.main()
