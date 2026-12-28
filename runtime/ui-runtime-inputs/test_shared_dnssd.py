"""Owned synthetic DNS output and launch-policy tests; no native/daemon/syscalls.

Successful resource installation mocks Landlock. Policy assertions below check
the exact arguments, not actual kernel write denial (future owner qualification).
"""
import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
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
    """The launch's DNS-SD daemon argv and the app child's writable roots, evaluated from run.py's own statements. The shared
    ICU mode (--icu-shared, a preallocated daemon output) left run.py with its option: nothing passed it."""

    def setUp(self):
        fixtures.ResourceViewTests.setUp(self)
        self.workspace = load('dns_candidate_workspace', 'arm-cpu-query/workspace.py')
        manager = patch.object(self.workspace, 'output_root', return_value=self.work)
        manager.start(); self.addCleanup(manager.stop)
        self.run = self.work / 'launch/r/20261101T000000Z-cafe'
        self.run.mkdir(parents=True, mode=0o700)
        self.tmp = self.work / 'tmp'; self.tmp.mkdir(mode=0o700)
        self.namespace = self.work / 'dn-01234567'; self.namespace.mkdir(mode=0o700)
        self.prefix = self.namespace / 'p'; self.prefix.mkdir(mode=0o700)
        self.helper_path = TOOL / 'arm-dnssd/serve.py'
        self.helper_sha = rv.sha(self.helper_path)
        self.out = self.work / 'arm-dnssd/runs' / self.run.name
        tree = self.tree = ast.parse((TOOL / 'app-runner/run.py').read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.main = main
        start = [n for n in ast.walk(main) if isinstance(n, ast.Assign) and 'dns_sd_start(' in ast.unparse(n)]
        self.assertEqual(len(start), 1, 'run.py starts the daemon once')
        self.startup_code = compile(ast.Module(body=start, type_ignores=[]), '<daemon-start-only>', 'exec')
        self.functions = compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('dns_output_check', 'dns_sd_start')
                                                  or isinstance(n, ast.Assign) and ast.unparse(n).startswith('DNS_SD_')],
                                            type_ignores=[]), '<daemon-functions>', 'exec')

    def options(self):
        return types.SimpleNamespace(dns_sd_serve=self.helper_path,
            dns_sd_serve_sha256=self.helper_sha, dns_sd_build=self.work / 'synthetic-build.json',
            dns_sd_sha256='synthetic-build-pin', seconds=90)

    def argv(self):
        for old in self.run.glob('dns-sd.*'):   # each start has a run folder of its own; this one is used again
            old.unlink()
        started = []
        # what main() has is not what a function of the module has: the functions see the module's names alone
        module = dict(Path=Path, os=os, stat=stat, json=json, min=min, TimePage=types.SimpleNamespace(launch_helper=lambda pid: None),
                      subprocess=types.SimpleNamespace(DEVNULL=None, Popen=lambda argv, **_: started.append(argv) or types.SimpleNamespace(pid=0)))
        exec(self.functions, module)
        record = {'dns_sd': {}}
        exec(self.startup_code, dict(module, args=self.options(), run=self.run, record=record, workspace=self.workspace))
        self.assertEqual(started, [record['dns_sd']['argv']])
        return started[0]

    def test_daemon_argv_takes_the_output_the_host_made(self):
        # each device keeps its own run folders: launch.py (prepare_run) makes the daemon's output before the device's tree starts,
        # and serve.py's preallocated mode takes it as it is (its guard beside it, the identity it compares)
        with self.assertRaisesRegex(RuntimeError, 'launch.py makes it'):
            self.argv()
        self.out.mkdir(parents=True)
        os.chmod(self.out, 0o700)
        argv = self.argv()
        self.assertEqual(Path(argv[argv.index('--out')+1]), self.out)
        self.assertEqual(Path(argv[argv.index('--source-guard')+1]), TOOL / 'arm-cpu-query/source_guard.py')
        self.assertEqual(argv[argv.index('--seconds')+1], '710')
        serve = load('dns_serve_preallocated', 'arm-dnssd/serve.py')
        with patch.object(serve, 'ROOT', self.work):
            identity = json.loads(argv[argv.index('--preallocated-out-identity')+1])
            self.assertEqual(identity, serve.preallocated_out_identity(self.out))
            serve.check_preallocated_out(self.out, identity)
        self.assertEqual(Path(argv[argv.index('--source-guard')+1]),
                         Path(serve.__file__).resolve().parent.parent / 'arm-cpu-query/source_guard.py')
        (self.out / 'stdout.log').write_text('')
        with self.assertRaisesRegex(RuntimeError, 'not empty'):
            self.argv()

    def test_app_child_writable_roots_exclude_the_daemon_output(self):
        # Evaluate the exact existing app-child argv assignment, without Popen.
        assignment = next(n for n in ast.walk(self.main) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'argv' for t in n.targets)
            and 'source_guard.py' not in ast.unparse(n)
            and "'--allow-output'" in ast.unparse(n))
        child_state = dict(APP_LIMITS=[], os=os, guest_guard=TOOL / 'arm-cpu-query/source_guard.py', overlay_mode=False, msl_requests=None,
            run=self.run, workspace=self.workspace, dns_namespace=self.namespace, raw=['synthetic-mldr'], xct=None,
            args=types.SimpleNamespace(child_env=[], device_data=None), indium_cache_grant=lambda device_data, child_env: [])   # SEC-H2: no R/tmp root
        code = compile(ast.Module(body=[assignment], type_ignores=[]), '<app-argv-only>', 'exec')
        # `test --same-path-rw` adds exactly the folders its XCTest config names to this launch's grants.
        writable = dict(child_state, xct={'writable': ['/state/device-io/test-1/same-0']})
        exec(code, writable)
        self.assertEqual([writable['argv'][i+1] for i, word in enumerate(writable['argv']) if word == '--allow-output'],
            [str(self.run), '/state/device-io/test-1/same-0', str(self.namespace / 'p'), str(self.namespace / 'native')])
        exec(code, child_state)
        argv = child_state['argv']
        child_roots = [argv[i+1] for i, word in enumerate(argv) if word == '--allow-output']
        # the prefix and the native recorder's take folder, never the folder holding them
        self.assertEqual(child_roots, list(map(str, (self.run, self.namespace / 'p', self.namespace / 'native'))))
        self.assertNotIn(str(self.namespace), child_roots)
        self.assertNotIn(str(self.tmp), child_roots)   # SEC-H2: the core and the tools stage in R/tmp
        self.assertNotIn(str(self.out), child_roots)
        allows = lambda p, roots: any(Path(p).is_relative_to(Path(root)) for root in roots)
        self.assertFalse(allows(self.out / 'ready.json', child_roots))

    def test_the_native_take_folder_is_made_in_the_write_root_before_launch(self) -> None:
        # Evaluate run.py's own statement: <write root>/native, mode 0o770, made after the prefix and before the app's argv.
        made = [n for n in ast.walk(self.main) if isinstance(n, ast.Expr) and '.mkdir(' in ast.unparse(n)
                and "'native'" in ast.unparse(n)]
        self.assertEqual(len(made), 1, 'run.py makes the native take folder once')
        assigns = [n for n in ast.walk(self.main) if isinstance(n, ast.Assign)]
        prefix_at = [n.lineno for n in assigns if 'make_prefix(' in ast.unparse(n)]
        argv_at = [n.lineno for n in assigns if any(isinstance(t, ast.Name) and t.id == 'argv' for t in n.targets)
                   and "'--allow-output'" in ast.unparse(n) and 'source_guard.py' not in ast.unparse(n)]
        self.assertTrue(prefix_at and argv_at and max(prefix_at) < made[0].lineno < min(argv_at))
        code = compile(ast.Module(body=made, type_ignores=[]), '<native-mkdir-only>', 'exec')
        old = os.umask(0)
        try:
            for root, namespace in ((self.namespace, self.namespace), (self.run, None)):
                exec(code, dict(Path=Path, dns_namespace=namespace, run=self.run))
                st = os.stat(root / 'native', follow_symlinks=False)
                self.assertEqual((stat.S_ISDIR(st.st_mode), stat.S_IMODE(st.st_mode)), (True, 0o770))
        finally:
            os.umask(old)

    def test_default_icu_copy_does_not_confine(self):
        with patch.object(rv, '_restrict_icu_writes', side_effect=AssertionError('copy must not confine')):
            result = rv.install(self.font, self.font_digest, self.prefix, self.base,
                icu_directory=self.icu, icu_digest=self.icu_digest, icu_shared=False)
        self.assertNotIn('icu_mode', result)
        for item in result['icu_copies']:
            self.assertFalse(os.path.samefile(item['source'], item['destination']))
            self.assertEqual(Path(item['destination']).stat().st_nlink, 1)


if __name__ == '__main__':
    unittest.main()
