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
        self.run = self.work / 'demoapp-launch/r/20261101T000000Z-cafe'
        self.run.mkdir(parents=True, mode=0o700)
        self.tmp = self.work / 'tmp'; self.tmp.mkdir(mode=0o700)
        self.namespace = self.work / 'dn-01234567'; self.namespace.mkdir(mode=0o700)
        self.prefix = self.namespace / 'p'; self.prefix.mkdir(mode=0o700)
        self.helper_path = TOOL / 'arm-dnssd/serve.py'
        self.helper_sha = rv.sha(self.helper_path)
        self.out = self.work / 'arm-dnssd/runs' / self.run.name
        tree = ast.parse((TOOL / 'demoapp-launch/run.py').read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.main = main
        startup = next(n for n in ast.walk(main) if isinstance(n, ast.If)
                       and any(isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'daemon_argv' for t in x.targets) for x in n.body))
        upto = next(i for i, x in enumerate(startup.body) if isinstance(x, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == 'daemon_argv' for t in x.targets))
        self.startup_code = compile(ast.Module(body=startup.body[:upto + 1], type_ignores=[]), '<daemon-argv-only>', 'exec')

    def options(self):
        return types.SimpleNamespace(dns_sd_serve=self.helper_path,
            dns_sd_serve_sha256=self.helper_sha, dns_sd_build=self.work / 'synthetic-build.json',
            dns_sd_sha256='synthetic-build-pin', seconds=90)

    def argv(self):
        state = dict(args=self.options(), run=self.run, dns_namespace=self.namespace, record={'dns_sd': {}},
                     workspace=self.workspace, Path=Path, os=os, json=json, min=min, INFRA=TOOL)
        exec(self.startup_code, state)
        return state['daemon_argv']

    def test_daemon_argv_writes_its_own_fresh_output(self):
        argv = self.argv()
        self.assertEqual(Path(argv[argv.index('--out')+1]), self.out)
        self.assertEqual(Path(argv[argv.index('--source-guard')+1]), TOOL / 'arm-cpu-query/source_guard.py')
        self.assertEqual(argv[argv.index('--seconds')+1], '110')
        self.assertNotIn('--preallocated-out-identity', argv)
        self.assertFalse(self.out.exists())

    def test_app_child_writable_roots_exclude_the_daemon_output(self):
        # Evaluate the exact existing app-child argv assignment, without Popen.
        assignment = next(n for n in ast.walk(self.main) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'argv' for t in n.targets)
            and 'source_guard.py' not in ast.unparse(n)
            and "'--allow-output'" in ast.unparse(n))
        child_state = dict(APP_LIMITS=[], os=os, guest_guard=TOOL / 'arm-cpu-query/source_guard.py', overlay_mode=False, msl_requests=None,
            run=self.run, workspace=self.workspace, dns_namespace=self.namespace, raw=['synthetic-mldr'], xct=None,
            args=types.SimpleNamespace(child_env=[]), indium_cache_grant=lambda out_root, child_env: [])   # SEC-H2: no R/tmp root
        code = compile(ast.Module(body=[assignment], type_ignores=[]), '<app-argv-only>', 'exec')
        # `test --same-path-rw` adds exactly the folders its XCTest config names to this launch's grants.
        writable = dict(child_state, xct={'writable': ['/state/device-io/test-1/same-0']})
        exec(code, writable)
        self.assertEqual([writable['argv'][i+1] for i, word in enumerate(writable['argv']) if word == '--allow-output'],
            [str(self.run), '/state/device-io/test-1/same-0', str(self.namespace)])
        exec(code, child_state)
        argv = child_state['argv']
        child_roots = [argv[i+1] for i, word in enumerate(argv) if word == '--allow-output']
        self.assertEqual(child_roots, list(map(str, (self.run, self.namespace))))
        self.assertNotIn(str(self.tmp), child_roots)   # SEC-H2: the core and the tools stage in R/tmp
        self.assertNotIn(str(self.out), child_roots)
        allows = lambda p, roots: any(Path(p).is_relative_to(Path(root)) for root in roots)
        self.assertFalse(allows(self.out / 'ready.json', child_roots))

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
