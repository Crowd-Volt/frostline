"""Owned synthetic DNS output and launch-policy tests; no native/daemon/syscalls.

Successful resource installation mocks Landlock. Policy assertions below check
the exact arguments, not actual kernel write denial (future owner qualification).
"""
import ast
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import types
import unittest
from unittest.mock import patch

import test_resource_view as fixtures

rv = fixtures.resource_view
TOOL = Path(__file__).parent.parent


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, TOOL / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SharedDNSSDTests(unittest.TestCase):
    def setUp(self):
        fixtures.ResourceViewTests.setUp(self)
        self.cli = load('dns_candidate_cli', 'demoapp-launch/run.py')
        self.workspace = load('dns_candidate_workspace', 'arm-cpu-query/workspace.py')
        self.serve = load('dns_candidate_serve', 'arm-dnssd/serve.py')
        # Only filesystem namespaces are synthetic; SHA pins still authenticate
        # the real proposed source files. No main function is ever entered.
        self.serve.ROOT = self.work
        for manager in (patch.object(self.workspace, 'output_root', return_value=self.work),
                        patch.object(self.cli, 'load', return_value=self.serve)):
            manager.start(); self.addCleanup(manager.stop)
        self.run = self.work / 'demoapp-launch/r/20261101T000000Z-cafe'
        self.run.mkdir(parents=True, mode=0o700)
        self.tmp = self.work / 'tmp'; self.tmp.mkdir(mode=0o700)
        self.namespace = self.work / 'dn-01234567'; self.namespace.mkdir(mode=0o700)
        self.prefix = self.namespace / 'p'; self.prefix.mkdir(mode=0o700)
        self.helper_path = TOOL / 'arm-dnssd/serve.py'
        self.helper_sha = rv.sha(self.helper_path)
        # This contract test pins the checkout's helper, which can advance separately from the launch pin.
        manager = patch.object(self.cli, 'SHARED_DNS_SERVE_SHA', self.helper_sha)
        manager.start(); self.addCleanup(manager.stop)
        self.out = self.work / 'arm-dnssd/runs' / self.run.name
        tree = ast.parse((TOOL / 'demoapp-launch/run.py').read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.main = main
        body = next(n.body for n in ast.walk(main) if isinstance(n, ast.Try)
                    and any(isinstance(x, ast.Assign) and 'shared_outputs' in ast.unparse(x) for x in n.body))
        index = next(i for i, n in enumerate(body) if isinstance(n, ast.Assign)
                     and ast.unparse(n.targets[0]) == '(shared_outputs, shared_dns)')
        self.prepare_code = compile(ast.Module(body=body[index:index+2], type_ignores=[]), '<parent-dns-preparation>', 'exec')
        startup = next(n for n in ast.walk(main) if isinstance(n, ast.If)
                       and any(isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'daemon_argv' for t in x.targets) for x in n.body))
        self.startup_code = compile(ast.Module(body=startup.body[:4], type_ignores=[]), '<daemon-argv-only>', 'exec')

    def options(self, shared):
        return types.SimpleNamespace(icu_shared=shared, dns_sd_serve=self.helper_path,
            dns_sd_serve_sha256=self.helper_sha, dns_sd_build=self.work / 'synthetic-build.json',
            dns_sd_sha256='synthetic-build-pin', seconds=90)

    def parent_plan(self, shared=True):
        state = dict(args=self.options(shared), run=self.run, dns_namespace=self.namespace,
            record={'dns_sd': {}}, workspace=self.workspace, Path=Path, INFRA=TOOL,
            prepare_shared_dns_output=self.cli.prepare_shared_dns_output)
        exec(self.prepare_code, state)
        return state

    def argv(self, state):
        state.update(workspace=self.workspace, os=os, json=json, min=min,
                     INFRA=TOOL, check_shared_dns_output=self.cli.check_shared_dns_output)
        exec(self.startup_code, state)
        return state['daemon_argv']

    def test_parent_exact_daemon_leaf_precedes_confinement_and_app_excludes_it(self):
        state = self.parent_plan()
        self.assertEqual(state['shared_outputs'], [self.run, self.tmp, self.namespace, self.out])
        self.assertTrue(self.out.is_dir())
        self.assertFalse(list(self.out.iterdir()))
        identity = state['shared_dns']['identity']
        self.assertEqual(identity, self.serve.preallocated_out_identity(self.out))
        observed = []
        def confine(paths):
            self.assertEqual(paths, list(map(str, state['shared_outputs'])))
            self.assertEqual(self.serve.preallocated_out_identity(self.out), identity)
            self.assertFalse(list(self.out.iterdir()))
            observed.extend(paths)
            return 3
        with patch.object(rv, '_restrict_icu_writes', side_effect=confine):
            result = rv.install(self.font, self.font_digest, self.prefix, self.base,
                glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=True,
                icu_shared_outputs=state['shared_outputs'])
        self.assertEqual(result['icu_shared_protection']['allowed_outputs'], observed)
        # Evaluate the exact existing app-child argv assignment, without Popen.
        assignment = next(n for n in ast.walk(self.main) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'argv' for t in n.targets)
            and 'source_guard.py' not in ast.unparse(n)
            and "'--allow-output'" in ast.unparse(n))
        child_state = dict(APP_LIMITS=[], os=os, guest_guard=TOOL / 'arm-cpu-query/source_guard.py', overlay_mode=False, msl_requests=None,
            run=self.run, workspace=self.workspace, dns_namespace=self.namespace, raw=['synthetic-mldr'], xct=None)
        code = compile(ast.Module(body=[assignment], type_ignores=[]), '<app-argv-only>', 'exec')
        # `test --same-path-rw` adds exactly the folders its XCTest config names to this launch's grants.
        writable = dict(child_state, xct={'writable': ['/state/device-io/test-1/same-0']})
        exec(code, writable)
        self.assertEqual([writable['argv'][i+1] for i, word in enumerate(writable['argv']) if word == '--allow-output'],
            [str(self.run), str(self.tmp), '/state/device-io/test-1/same-0', str(self.namespace)])
        exec(code, child_state)
        argv = child_state['argv']
        child_roots = [argv[i+1] for i, word in enumerate(argv) if word == '--allow-output']
        self.assertEqual(child_roots, list(map(str, (self.run, self.tmp, self.namespace))))
        self.assertNotIn(str(self.out), child_roots)
        self.assertNotIn(str(self.work), observed)
        self.assertNotIn(str(self.out.parent), observed)
        # Model the recorded path-beneath grants. This is not a kernel probe.
        allows = lambda p, roots: any(Path(p).is_relative_to(Path(root)) for root in roots)
        self.assertTrue(allows(self.out / 'ready.json', observed))
        self.assertFalse(allows(self.out / 'ready.json', child_roots))
        self.assertFalse(allows(self.out.parent / 'unrelated/result.json', observed))
        for item in result['icu_input']['files']:
            self.assertFalse(allows(item['source'], observed))
            self.assertFalse(allows(item['source'], child_roots))
        # The actual shared verifier rejects an attempted input write grant,
        # before any enforcement call or shared-link installation.
        bad_prefix = self.namespace / 'bad-p'; bad_prefix.mkdir(mode=0o700)
        with patch.object(rv, '_restrict_icu_writes') as enforce, self.assertRaisesRegex(AssertionError, 'overlaps a writable root'):
            rv.install(self.font, self.font_digest, bad_prefix, self.base,
                glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=True,
                icu_shared_outputs=state['shared_outputs'] + [self.icu])
        enforce.assert_not_called()

    def test_updated_helper_argv_binds_identity_and_default_copy_stays_legacy(self):
        state = self.parent_plan()
        argv = self.argv(state)
        self.assertEqual(Path(argv[argv.index('--out')+1]), self.out)
        self.assertEqual(json.loads(argv[argv.index('--preallocated-out-identity')+1]), state['shared_dns']['identity'])
        self.assertEqual(Path(argv[argv.index('--source-guard')+1]), TOOL / 'arm-cpu-query/source_guard.py')
        # Remove only the synthetic fresh leaf; default mode allocates nothing.
        self.out.rmdir()
        state = self.parent_plan(shared=False)
        self.assertIsNone(state['shared_outputs']); self.assertIsNone(state['shared_dns'])
        self.assertNotIn('preallocated_output', state['record']['dns_sd'])
        self.assertFalse(self.out.exists())
        argv = self.argv(state)
        self.assertNotIn('--preallocated-out-identity', argv)
        with patch.object(rv, '_restrict_icu_writes', side_effect=AssertionError('copy must not confine')):
            result = rv.install(self.font, self.font_digest, self.prefix, self.base,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=False)
        self.assertNotIn('icu_mode', result)
        for item in result['icu_copies']:
            self.assertFalse(os.path.samefile(item['source'], item['destination']))
            self.assertEqual(Path(item['destination']).stat().st_nlink, 1)

    def test_unrelated_namespace_existing_leaf_and_old_helper_refuse(self):
        unrelated = self.work / 'unrelated'; unrelated.mkdir(mode=0o700)
        cases = [(self.run, unrelated, self.helper_path, self.helper_sha),
                 (self.run, self.namespace, self.helper_path.with_name('old-serve.py'), self.helper_sha),
                 (self.run, self.namespace, self.helper_path, '0' * 64)]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(AssertionError):
                self.cli.prepare_shared_dns_output(*args, TOOL, self.workspace)
            self.assertFalse(self.out.exists())
        with patch.object(self.cli, 'SHARED_DNS_GUARD_SHA', '0' * 64), self.assertRaisesRegex(AssertionError, 'guard differs'):
            self.cli.prepare_shared_dns_output(self.run, self.namespace, self.helper_path, self.helper_sha, TOOL, self.workspace)
        self.assertFalse(self.out.exists())
        self.out.mkdir(parents=True, mode=0o700)
        with self.assertRaisesRegex(AssertionError, 'fresh'):
            self.parent_plan()

    def test_preallocation_rejects_parent_symlink_leaf_replacement_and_extra_inventory(self):
        state = self.parent_plan(); binding = state['shared_dns']
        # An unrelated sibling cannot replace this run's exact output binding.
        sibling = self.out.with_name('another-run'); sibling.mkdir(mode=0o700)
        forged = dict(path=str(sibling), identity=self.serve.preallocated_out_identity(sibling))
        with self.assertRaisesRegex(AssertionError, 'binding differs'):
            self.cli.check_shared_dns_output(self.run, forged, self.helper_path, self.helper_sha, TOOL, self.workspace)
        fixtures.write(self.out / 'extra', b'synthetic', 0o600)
        with self.assertRaisesRegex(AssertionError, 'not empty'):
            self.argv(state)
        (self.out / 'extra').unlink()
        moved = self.out.with_name('moved'); self.out.rename(moved)
        self.out.mkdir(mode=0o700)
        with self.assertRaisesRegex(AssertionError, 'identity changed'):
            self.cli.check_shared_dns_output(self.run, binding, self.helper_path, self.helper_sha, TOOL, self.workspace)
        self.out.rmdir(); moved.rename(self.out)
        # Equal inode leaf behind a changed symlink ancestor is also refused.
        parent = self.out.parent; moved_parent = parent.with_name('moved-runs')
        parent.rename(moved_parent); parent.symlink_to(moved_parent, target_is_directory=True)
        with self.assertRaises(AssertionError):
            self.cli.check_shared_dns_output(self.run, binding, self.helper_path, self.helper_sha, TOOL, self.workspace)

    def test_after_output_inventory_identity_and_source_revalidation(self):
        state = self.parent_plan(); binding = state['shared_dns']
        for name in ('stdout.log', 'stderr.log', 'ready.json', 'result.json'):
            fixtures.write(self.out / name, b'synthetic', 0o600)
        self.cli.check_shared_dns_output(self.run, binding, self.helper_path, self.helper_sha, TOOL, self.workspace, finished=True)
        fixtures.write(self.out / 'extra', b'synthetic', 0o600)
        with self.assertRaisesRegex(AssertionError, 'inventory changed'):
            self.cli.check_shared_dns_output(self.run, binding, self.helper_path, self.helper_sha, TOOL, self.workspace, finished=True)
        (self.out / 'extra').unlink()
        node = self.out / 'stdout.log'; node.unlink(); node.symlink_to(self.icu / 'icudt78l.dat')
        with self.assertRaisesRegex(AssertionError, 'file type'):
            self.cli.check_shared_dns_output(self.run, binding, self.helper_path, self.helper_sha, TOOL, self.workspace, finished=True)
        node.unlink(); fixtures.write(node, b'synthetic', 0o600)
        with patch.object(rv, '_restrict_icu_writes', return_value=3):
            result = rv.install(self.font, self.font_digest, self.prefix, self.base,
                glyph_directory=self.glyph, glyph_digest=self.glyph_digest,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=True,
                icu_shared_outputs=state['shared_outputs'])
        fixtures.write(self.icu / 'icudt78l.dat', b'tampered synthetic')
        with self.assertRaises(AssertionError):
            rv.after(result)


if __name__ == '__main__':
    unittest.main()
