"""Nothing is skipped quietly: the tools the tests need come with the check or the check cannot run, and a skip whose reason
canon/ci/expected_skips.json does not list fails the check on a runner."""
import importlib.util
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f'{name}_under_tools_test', CI / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC, TOOLS = load('pr_check'), load('test_tools')


class Skips(unittest.TestCase):
    def report(self, skipped, enforce):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = PC.skip_report(skipped, enforce)
        return rc, out.getvalue()

    def test_a_listed_reason_is_counted_and_passes(self):
        rc, out = self.report({('s', 't.A.test_a'): 'needs root (the privileges are real)'}, True)
        self.assertEqual(rc, 0, out)
        self.assertIn('1 x needs root', out)

    def test_an_unlisted_reason_fails_on_a_runner_and_warns_elsewhere(self):
        skipped = {('s', 't.A.test_a'): 'no Go toolchain'}
        rc, out = self.report(skipped, True)
        self.assertEqual(rc, 1)
        self.assertIn('PR-CHECK tests FAIL skips: 1 tests', out)
        self.assertIn('s: t.A.test_a: no Go toolchain', out)
        rc, out = self.report(skipped, False)
        self.assertEqual(rc, 0)
        self.assertIn('PR-CHECK WARNING 1 tests', out)

    def test_one_more_test_behind_a_listed_reason_fails_on_a_runner(self):
        reason = 'needs root and the installer\'s account'
        allowed = next(r['max'] for r in json.loads(PC.EXPECTED_SKIPS.read_text())['skips'] if r['reason'] == reason)
        skipped = {('s', f't.A.test_{n}'): reason for n in range(allowed)}
        self.assertEqual(self.report(skipped, True)[0], 0)
        skipped[('s', 't.A.test_new')] = reason
        rc, out = self.report(skipped, True)
        self.assertEqual(rc, 1)
        self.assertIn('t.A.test_new', out)
        self.assertIn(f'more than the {allowed} the list allows', out)

    def test_every_listed_reason_says_why(self):
        rows = json.loads(PC.EXPECTED_SKIPS.read_text())['skips']
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(row['reason'] and row['why'] and row['max'] > 0, row)
        for tool in ('Go toolchain', 'node', 'goru', 'clang'):   # the check or the runner has these: skipping for them is never expected
            self.assertFalse([r for r in rows if tool in r['reason']], tool)

    def test_a_skip_is_recorded_with_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'test_one_skip.py').write_text(
                'import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        self.skipTest("no such tool")\n')
            env = dict(PC.os.environ, TMPDIR=tmp)
            _out, rc, rec = PC.units_process(['test_one_skip'], base=tmp, env=dict(env, FROSTLINE_PR_CHECK_BASE=tmp),
                                             result=Path(tmp) / 'r.json')
        self.assertEqual((rc, rec['skipped']), (0, [['test_one_skip.A.test_a', 'no such tool']]))


class Tools(unittest.TestCase):
    def test_a_tool_that_cannot_be_had_stops_the_check_by_name(self):
        class Gate:
            def cache_dir(self, env):
                return Path('/nowhere')

            def toolchain(self, cache):
                raise OSError('no network')
        with mock.patch.object(TOOLS, 'go_gate', return_value=Gate()), self.assertRaisesRegex(TOOLS.Missing, 'tool Go: no network'):
            TOOLS.provide({})

    def test_a_nested_check_inherits_the_tools(self):
        env = {TOOLS.PROVIDED: '1', 'PATH': '/x'}
        with mock.patch.object(TOOLS, 'go_gate', side_effect=AssertionError('fetched again')):
            self.assertIs(TOOLS.provide(env), env)

    def provided(self, suites):
        class Gate:
            def cache_dir(self, env):
                return Path('/cache')

            def toolchain(self, cache):
                return Path('/go/bin')

            def host_name(self):
                return 'linux-arm64'

            def install_nilaway(self, cache, host, env):
                built.append(('nilaway', cache, host, env['PATH'].split(os.pathsep)[0]))
                return Path('/cache/nilaway-x/nilaway')
        built = []
        with mock.patch.object(TOOLS, 'go_gate', return_value=Gate()), \
                mock.patch.object(TOOLS, 'node_bin', return_value=Path('/node/bin')), \
                mock.patch.object(TOOLS, 'worker', return_value=Path('/goru')), \
                mock.patch.object(TOOLS.shutil, 'which', return_value='/usr/bin/bwrap'), \
                mock.patch.object(TOOLS.platform, 'system', return_value='Linux'), \
                mock.patch.object(TOOLS, 'msl', side_effect=lambda cache, env: built.append(cache) or Path('/msl')), \
                mock.patch.object(TOOLS, 'indium_source', side_effect=lambda cache, env: built.append(('indium', cache)) or cache / 'indium.git'), \
                mock.patch.object(TOOLS, 'chrome_shell', side_effect=lambda cache, host: built.append(('chrome', cache, host)) or cache / 'chrome'), \
                mock.patch.object(TOOLS, 'canvaskit', side_effect=lambda gate, cache: built.append(('canvaskit', cache)) or cache / 'ck/bin'):
            return TOOLS.provide({'PATH': '/bin'}, suites), built

    def test_the_msl_tools_come_with_a_run_of_the_msl_suite_only(self):
        env, built = self.provided([TOOLS.CI_SUITE])
        self.assertNotIn(Path('/cache'), built)
        self.assertNotIn('FL_METAL_IRTIME', env)
        env, built = self.provided([TOOLS.CI_SUITE, TOOLS.MSL_SUITE])
        self.assertIn(Path('/cache'), built)
        self.assertEqual((env['FLMSL_PLUGIN'], env['FL_METAL_IRTIME'], env['FL_METAL_MSLRUN'], env['FLMSL_DIAG_MERGER']),
                         ('/msl/flmsl-plugin.so', '/msl/irtime', '/msl/mslrun', '/msl/merge-diagnostics'))
        self.assertEqual(env['VK_ICD_FILENAMES'], str(TOOLS.LAVAPIPE))

    def test_the_go_gates_nilaway_comes_with_a_run_of_the_canon_ci_suite_only(self):
        env, built = self.provided([TOOLS.MSL_SUITE])
        self.assertNotIn('FROSTLINE_TEST_NILAWAY', env)
        self.assertEqual(built, [Path('/cache')])
        env, built = self.provided([TOOLS.MSL_SUITE, TOOLS.CI_SUITE])
        self.assertEqual(env['FROSTLINE_TEST_NILAWAY'], '/cache/nilaway-x/nilaway')
        self.assertIn(('nilaway', Path('/cache'), 'linux-arm64', '/go/bin'), built)   # the gate's cache, its Go first on PATH

    def test_upstream_indium_comes_with_a_run_of_the_stack_tools_suite_only(self):
        """canon/stack/kit/ours_sources.py's check (in canon/stack/tools) applies the Indium patch series to it"""
        env, built = self.provided([TOOLS.CI_SUITE, TOOLS.MSL_SUITE])
        self.assertNotIn('FROSTLINE_TEST_INDIUM_GIT', env)
        self.assertNotIn(('indium', Path('/cache')), built)
        env, built = self.provided([TOOLS.STACK_SUITE])
        self.assertEqual(env['FROSTLINE_TEST_INDIUM_GIT'], '/cache/indium.git')
        self.assertEqual(built, [('indium', Path('/cache'))])

    def test_chrome_and_the_pinned_canvaskit_come_with_a_run_of_the_review_suite_only(self):
        """review/tests/test_live.py's CanvasKit-under-the-CSP tests run on the runners, never skip there"""
        env, built = self.provided([TOOLS.CI_SUITE])
        self.assertNotIn('FROSTLINE_CHROME', env)
        self.assertNotIn('FROSTLINE_TEST_CANVASKIT', env)
        self.assertFalse([b for b in built if isinstance(b, tuple) and b[0] in ('chrome', 'canvaskit')])
        env, built = self.provided([TOOLS.REVIEW_SUITE])
        self.assertEqual((env['FROSTLINE_CHROME'], env['FROSTLINE_TEST_CANVASKIT']), ('/cache/chrome', '/cache/ck/bin'))
        self.assertIn(('chrome', Path('/cache'), 'linux-arm64'), built)

    def test_the_review_suite_is_in_the_check_and_its_chrome_skip_is_not_allowed(self):
        self.assertIn(TOOLS.REVIEW_SUITE, PC.SUITES)
        reasons = [e['reason'] for e in json.loads(PC.EXPECTED_SKIPS.read_text())['skips']]
        self.assertFalse([r for r in reasons if 'Chrome' in r], 'a Chrome skip on a runner would let the CSP tests go unrun')

    def test_the_chrome_shell_is_checked_unpacked_whole_and_runnable(self):
        import zipfile
        for host in TOOLS.CHROME_SHELL_SUMS:
            self.assertIn(host, TOOLS.CHROME_SHELL_DIRS)
        root = 'chrome-headless-shell-' + TOOLS.CHROME_SHELL_DIRS['linux-arm64']

        def archive(link=False):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as z:
                exe = zipfile.ZipInfo(root + '/chrome-headless-shell')
                exe.external_attr = (0o100755 if not link else 0o120777) << 16
                z.writestr(exe, '#!/bin/sh\necho shell\n' if not link else '/etc/passwd')
                z.writestr(root + '/resources.pak', 'data')
            return buf.getvalue()

        def serve(body):
            return mock.patch.object(TOOLS.urllib.request, 'urlopen', return_value=io.BytesIO(body))
        good = archive()
        with tempfile.TemporaryDirectory() as cache, serve(good), \
                mock.patch.dict(TOOLS.CHROME_SHELL_SUMS, {'linux-arm64': hashlib.sha256(good).hexdigest()}):
            binary = TOOLS.chrome_shell(Path(cache), 'linux-arm64')
            self.assertEqual(subprocess.run([str(binary)], capture_output=True, text=True).stdout, 'shell\n')
            self.assertEqual(oct((binary.parent / 'resources.pak').stat().st_mode & 0o777), '0o644')
            with mock.patch.object(TOOLS.urllib.request, 'urlopen', side_effect=AssertionError('fetched again')):
                self.assertEqual(TOOLS.chrome_shell(Path(cache), 'linux-arm64'), binary)
        with tempfile.TemporaryDirectory() as cache, serve(good):
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                TOOLS.chrome_shell(Path(cache), 'linux-arm64')
            self.assertEqual(os.listdir(cache), [])
        bad = archive(link=True)
        with tempfile.TemporaryDirectory() as cache, serve(bad), \
                mock.patch.dict(TOOLS.CHROME_SHELL_SUMS, {'linux-arm64': hashlib.sha256(bad).hexdigest()}):
            with self.assertRaisesRegex(ValueError, 'a link in the archive'):
                TOOLS.chrome_shell(Path(cache), 'linux-arm64')

    def test_a_box_without_llvm_19_cannot_run_the_msl_suite_and_is_told_what_to_install(self):
        with tempfile.TemporaryDirectory() as cache, mock.patch.object(TOOLS.shutil, 'which', return_value=None), \
                self.assertRaisesRegex(TOOLS.Missing, r'clang\+\+-19.*spirv-val.*apt-get install -y clang-19 llvm-19-dev'):
            TOOLS.msl(Path(cache), {})

    def test_the_msl_suite_is_in_the_check(self):
        if (TOOLS.REPO / 'canon/valtools/labctl').is_dir():   # the private tree; an export's suites.json has only `public`
            self.assertIn(TOOLS.MSL_SUITE, PC.SUITES)

    def test_a_tree_step_that_fails_is_the_tree_not_the_box(self):
        with self.assertRaisesRegex(TOOLS.Broken, 'mslrun failed'):
            TOOLS._run(['false'], what='mslrun', tree=True)
        with self.assertRaisesRegex(TOOLS.Missing, 'git fetch of Indium failed'):
            TOOLS._run(['false'], what='git fetch of Indium')

    def test_the_msl_tools_key_covers_their_recipe(self):
        src = Path(TOOLS.__file__).read_text()   # a recipe-only change (flags, link lines, git apply) must rebuild the tools
        self.assertIn("Path(__file__).read_bytes()", src.split('def msl(', 1)[1].split('target = cache', 1)[0])


if __name__ == '__main__':
    unittest.main()
