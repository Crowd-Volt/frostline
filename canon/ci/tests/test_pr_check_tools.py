"""Nothing is skipped quietly: the tools the tests need come with the check or the check cannot run, and a skip whose reason
canon/ci/expected_skips.json does not list fails the check on a runner."""
import importlib.util
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]
REPO = CI.parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f'{name}_under_tools_test', CI / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC, TOOLS = load('pr_check'), load('test_tools')


def alive(pid):
    try:
        with open(f'/proc/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except (FileNotFoundError, ProcessLookupError):   # reaped before the open, or between the open and the read (ESRCH)
        return False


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

    def test_a_machine_that_blocks_namespaces_is_told_the_setting_and_nothing_is_changed(self):
        skipped = {('s', 't.A.test_a'): "no user namespace here: [Errno 13] Permission denied: '/proc/self/setgroups'",
                   ('s', 't.A.test_b'): 'unprivileged mount namespaces are unavailable', ('s', 't.A.test_c'): 'no Go toolchain'}
        with mock.patch.object(PC, 'namespaces_blocked', return_value=True), mock.patch.object(PC.subprocess, 'run') as run:
            rc, out = self.report(skipped, False)
            self.assertEqual(self.report(skipped, True)[0], 1)   # in a part of the check the setting is off: such a skip is a failure
        self.assertEqual(rc, 0)
        self.assertIn('PR-CHECK 2 of them need a user namespace', out)
        self.assertIn('sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0', out)
        self.assertIn('lowers a protection of this machine until its next restart', out)
        run.assert_not_called()
        with mock.patch.object(PC, 'namespaces_blocked', return_value=False):
            self.assertNotIn('sysctl', self.report(skipped, False)[1])
        with mock.patch.object(PC, 'namespaces_blocked', return_value=True):
            self.assertNotIn('sysctl', self.report({('s', 't.A.test_c'): 'no Go toolchain'}, False)[1])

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

    def provided(self, suites, files=None):
        class Gate:
            def cache_dir(self, env):
                return Path('/cache')

            def toolchain(self, cache):
                return Path('/go/bin')

            def host_name(self):
                return 'linux-arm64'

            def install(self, cache, name, url, digest, archive_root):
                built.append((name, url, digest, archive_root))
                return cache / name

            def install_nilaway(self, cache, host, env):
                built.append(('nilaway', cache, host, env['PATH'].split(os.pathsep)[0]))
                return Path('/cache/nilaway-x/nilaway')
        built = []
        with mock.patch.object(TOOLS, 'go_gate', return_value=Gate()), \
                mock.patch.object(TOOLS, 'node_bin', return_value=Path('/node/bin')), \
                mock.patch.object(TOOLS.shutil, 'which', return_value='/usr/bin/bwrap'), \
                mock.patch.object(TOOLS.platform, 'system', return_value='Linux'), \
                mock.patch.object(TOOLS, 'msl', side_effect=lambda cache, env: built.append(cache) or Path('/msl')), \
                mock.patch.object(TOOLS, 'indium_source', side_effect=lambda cache, env: built.append(('indium', cache)) or cache / 'indium.git'), \
                mock.patch.object(TOOLS, 'chrome_shell', side_effect=lambda cache, host: built.append(('chrome', cache, host)) or cache / 'chrome'), \
                mock.patch.object(TOOLS, 'canvaskit', side_effect=lambda cache, env: built.append(('canvaskit', cache)) or cache / 'ck'):
            return TOOLS.provide({'PATH': '/bin'}, suites, files), built

    def test_every_tool_is_one_that_a_test_of_the_suites_reads(self):
        """until 2026-12-23 every Python part built the Code Mode worker, 23 s, and only Go tests ask for it"""
        env, _built = self.provided(PC.SUITES)
        given = {name for name in env if name.startswith('FROSTLINE_')} - {TOOLS.PROVIDED}
        self.assertIn('FROSTLINE_TEST_NILAWAY', given)
        for suite in PC.SUITES:
            for path in PC.suite_tests_dir(suite).glob('*.py'):
                if path != Path(__file__).resolve():
                    text = path.read_text(errors='replace')
                    given = {name for name in given if name not in text}
        self.assertEqual(given, set(), 'built in every Python part, and read by no test there')

    def test_the_msl_tools_come_with_a_run_of_the_msl_suite_only(self):
        env, built = self.provided([TOOLS.CI_SUITE])
        self.assertNotIn(Path('/cache'), built)
        self.assertNotIn('FL_METAL_IRTIME', env)
        env, built = self.provided([TOOLS.CI_SUITE, TOOLS.MSL_SUITE])
        self.assertIn(Path('/cache'), built)
        self.assertEqual((env['FLMSL_PLUGIN'], env['FL_METAL_IRTIME'], env['FLMSL_DIAG_MERGER'], env['FL_METAL_RUNKERNEL']),
                         ('/msl/flmsl-plugin.so', '/msl/irtime', '/msl/merge-diagnostics', '/msl/runkernel'))
        self.assertEqual(env['VK_DRIVER_FILES'], str(TOOLS.LAVAPIPE))   # the CPU's driver, whatever else a box has

    def test_the_go_gates_nilaway_comes_with_a_run_of_the_canon_ci_suite_only(self):
        env, built = self.provided([TOOLS.MSL_SUITE])
        self.assertNotIn('FROSTLINE_TEST_NILAWAY', env)
        self.assertEqual(built, [Path('/cache')])
        env, built = self.provided([TOOLS.MSL_SUITE, TOOLS.CI_SUITE])
        self.assertEqual(env['FROSTLINE_TEST_NILAWAY'], '/cache/nilaway-x/nilaway')
        self.assertIn(('nilaway', Path('/cache'), 'linux-arm64', '/go/bin'), built)   # the gate's cache, its Go first on PATH

    def test_only_the_python_part_whose_test_asks_for_nilaway_builds_it(self):
        having = []
        for k in range(1, PC.PYTHON_PARTS + 1):
            files, _all = PC.deal_files(PC.part_suites('python', PC.SUITES), None, k, PC.PYTHON_PARTS)
            env, _built = self.provided(list(files), files)
            self.assertEqual('FROSTLINE_TEST_NILAWAY' in env, 'test_pr_check_go_gate' in files.get(TOOLS.CI_SUITE, []), k)
            having += [k] if 'FROSTLINE_TEST_NILAWAY' in env else []
        self.assertEqual(len(having), 1)
        for files, has in ((None, True), (['test_pr_check_go_gate'], True), ({TOOLS.CI_SUITE: None}, True), (['test_licence'], False),
                           (['test_pr_check_tools'], False)):   # (this file names it, and asks for none)
            env, _built = self.provided([TOOLS.CI_SUITE], files)
            self.assertEqual('FROSTLINE_TEST_NILAWAY' in env, has, files)

    def test_the_newest_go_comes_with_the_one_test_that_asks_for_it(self):
        name = f'go{TOOLS.NEWEST_GO}-linux-arm64'
        for files, has in ((None, True), (['test_go_tls_guard'], True), ({TOOLS.GUARD_SUITE: ['test_go_tls_guard']}, True), (['test_tls_guard'], False)):
            env, built = self.provided([TOOLS.GUARD_SUITE], files)
            self.assertEqual(env.get('FROSTLINE_TEST_NEWEST_GO'), f'/cache/{name}/bin' if has else None, files)
            self.assertEqual(built, [(name, f'https://go.dev/dl/{name.replace("-", ".", 1)}.tar.gz', TOOLS.NEWEST_GO_SUMS['linux-arm64'], 'go')] * has)
        self.assertNotIn('FROSTLINE_TEST_NEWEST_GO', self.provided([TOOLS.CI_SUITE])[0])
        self.assertEqual(set(TOOLS.NEWEST_GO_SUMS), set(TOOLS.go_gate().CHECKSUMS))   # every machine that the Go gate knows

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
        self.assertEqual((env['FROSTLINE_CHROME'], env['FROSTLINE_TEST_CANVASKIT']), ('/cache/chrome', '/cache/ck'))
        self.assertIn(('chrome', Path('/cache'), 'linux-arm64'), built)

    def test_the_review_suite_is_in_the_check_and_its_chrome_skip_is_not_allowed(self):
        self.assertIn(TOOLS.REVIEW_SUITE, PC.SUITES)
        reasons = [e['reason'] for e in json.loads(PC.EXPECTED_SKIPS.read_text())['skips']]
        self.assertFalse([r for r in reasons if 'Chrome' in r], 'a Chrome skip on a runner would let the CSP tests go unrun')

    def test_a_chrome_that_lacks_a_library_here_is_cannot_run_with_its_package(self):
        # check-runner (12-17) had no libXrandr.so.2 or libgbm.so.1: the tests failed, not the check's set-up
        out = ('\tlibnss3.so => /lib/aarch64-linux-gnu/libnss3.so (0x1)\n\tlibXrandr.so.2 => not found\n'
               '\tlibgbm.so.1 => not found\n\tlibodd.so.9 => not found\n')
        done = subprocess.CompletedProcess(['ldd'], 0, out, '')
        with mock.patch.object(TOOLS.subprocess, 'run', return_value=done):
            with self.assertRaisesRegex(TOOLS.Missing, r'libXrandr\.so\.2, libgbm\.so\.1, libodd\.so\.9 \(get them: '
                                                       r'sudo apt-get install -y --no-install-recommends libgbm1 libxrandr2\)'):
                TOOLS.chrome_libs(Path('/x/chrome-headless-shell'))
        done = subprocess.CompletedProcess(['ldd'], 0, '\tlibnss3.so => /lib/libnss3.so (0x1)\n', '')
        with mock.patch.object(TOOLS.subprocess, 'run', return_value=done):
            self.assertEqual(TOOLS.chrome_libs(Path('/x/c')), Path('/x/c'))

    def bare(self, suites, *, libraries=frozenset(), have=(), **which):
        """what a machine lacks that has only the commands HAVE and the shared libraries LIBRARIES"""
        with mock.patch.object(TOOLS.shutil, 'which', side_effect=lambda t, **_: f'/usr/bin/{t}' if t in have else None), \
                mock.patch.object(TOOLS.platform, 'system', return_value='Linux'), \
                mock.patch.object(TOOLS, 'LAVAPIPE', Path('/nonexistent/lvp_icd.json')), \
                mock.patch.object(TOOLS, 'system_libraries', return_value=libraries), \
                mock.patch.object(PC, 'test_tools', return_value=TOOLS), \
                mock.patch.object(PC.importlib.util, 'find_spec', return_value=None), \
                mock.patch.dict(os.environ, {TOOLS.PROVIDED: ''}):
            return PC.box_lacks(suites, **which)

    def test_everything_missing_is_named_in_one_line_with_one_command(self):
        """a clean Ubuntu (2026-12-23) was refused for uv, then bubblewrap, then two libraries of Chrome, then two more without a package"""
        said = self.bare(PC.SUITES, lint=True, go=True)
        self.assertNotIn('\n', said)
        command = re.search(r'sudo apt-get install -y --no-install-recommends ([^)]*)\)', said)[1].split()
        self.assertIn('adds Vulkan drivers to this machine', said)
        self.assertEqual(command, sorted({'zstd', 'python3-pil', 'python3-numpy', 'bubblewrap', 'build-essential',
                                          *TOOLS.CHROME_PACKAGES.values(), *TOOLS.MSL_PACKAGES.split()}))
        for name in ('cc', 'zstd', 'python module numpy', 'bwrap', 'libatk-1.0.so.0', f'clang++-{TOOLS.LLVM}', 'lvp_icd.json', 'uv (get it: '):
            self.assertIn(name, said)

    def test_a_run_asks_only_for_what_it_uses(self):
        self.assertEqual(self.bare((), lint=False, go=True, have=('cc',)), '')
        self.assertEqual(self.bare((), lint=True, go=False, have=('uv', 'uvx')), '')
        said = self.bare(['canon/stack/runner'], lint=False, go=False, have=('zstd',))
        self.assertIn('bubblewrap python3-numpy python3-pil)', said)
        self.assertNotIn('lib', said)
        self.assertNotIn('uv', said)
        some = self.bare([TOOLS.REVIEW_SUITE], lint=False, go=False, have=('zstd', 'bwrap'), libraries=set(TOOLS.CHROME_PACKAGES) - {'libgbm.so.1'})
        self.assertIn('libgbm.so.1 (get them: sudo apt-get install -y --no-install-recommends libgbm1 python3-numpy', some)
        self.assertNotIn('Vulkan', some)
        self.assertNotIn('libnss3', some)
        self.assertNotIn('libnss3', self.bare([TOOLS.REVIEW_SUITE], lint=False, go=False, libraries=None))   # no list to ask: Chrome is asked later

    def test_the_loaders_list_is_read(self):
        listed = ('2 libs found in cache `/etc/ld.so.cache\'\n\tlibnss3.so (libc6,AArch64) => /lib/aarch64-linux-gnu/libnss3.so\n'
                  '\tlibgbm.so.1 (libc6,AArch64) => /lib/aarch64-linux-gnu/libgbm.so.1\n')
        with mock.patch.object(TOOLS.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, listed, '')):
            self.assertEqual(TOOLS.system_libraries(), {'libnss3.so', 'libgbm.so.1'})
        with mock.patch.object(TOOLS.subprocess, 'run', side_effect=FileNotFoundError('ldconfig')):
            self.assertIsNone(TOOLS.system_libraries())

    def test_a_whole_check_says_what_is_missing_before_it_tries_anything(self):
        with mock.patch.object(PC, 'box_lacks', return_value='bwrap (get them: ...)') as asked, mock.patch.object(PC, 'fast_check') as fast, \
                mock.patch.object(PC, 'changed_paths', return_value=['canon/stack/tools/frostline_look.py']), \
                mock.patch.object(PC, 'merge_warnings', return_value=[]), mock.patch.object(PC, 'new_core_warnings', return_value=[]), \
                mock.patch.object(PC, 'build_route_refusal', return_value=None), mock.patch.object(PC, 'say') as say, \
                mock.patch.dict(os.environ):
            for name in [n for n in os.environ if n.startswith('FROSTLINE_PR_CHECK_')]:
                del os.environ[name]
            self.assertEqual(PC.main(['--local']), 2)
        fast.assert_not_called()
        asked.assert_called_once_with(PC.SUITES, lint=True, go=True)
        self.assertEqual(say.call_args.args[0], 'PR-CHECK CANNOT RUN: this machine lacks bwrap (get them: ...). Nothing was tested.')

    def test_the_workflow_installs_every_package_these_tables_name(self):
        """GitHub's list of packages is a second copy, written by hand: a name added here must be there too"""
        named = set(re.findall(r'[\w.+-]+', (REPO / '.github/workflows/pr-check.yml').read_text()))
        self.assertEqual({*TOOLS.CHROME_PACKAGES.values(), *TOOLS.MSL_PACKAGES.split(), *PC.HOST_TOOLS.values(), *PC.HOST_MODULES.values(),
                          'bubblewrap'} - named, set())

    def test_every_suite_given_a_tool_of_its_own_is_in_the_check(self):
        # pr_check runs these whole when test_tools.py changes (check_scope)
        self.assertIn(TOOLS.REVIEW_SUITE, TOOLS.TOOLED_SUITES)
        self.assertFalse(set(TOOLS.TOOLED_SUITES) - set(PC.SUITES))

    def test_canvaskit_is_built_once_per_pin_on_the_scratch_disk_and_only_the_pinned_bytes_are_kept(self):
        """the build runs fetch_canvaskit.py TMP --build TMP/skia with TMP on the scratch disk; its two files, checked, are
        what the suite gets, and two checks at once build it once (a lock in the cache)"""
        import threading
        kit = TOOLS.fetch_canvaskit()
        good = {'canvaskit.js': b'js', 'canvaskit.wasm': b'wasm'}
        pins = {n: hashlib.sha256(b).hexdigest() for n, b in good.items()}
        with tempfile.TemporaryDirectory() as d:
            cache, scratch, bin_dir = Path(d) / 'cache', Path(d) / 'scratch', Path(d) / 'bin'
            for folder in (cache, scratch, bin_dir):
                folder.mkdir()
            builder, count = bin_dir / 'fetch_canvaskit.py', Path(d) / 'builds'

            def build(files, rc=0):
                lines = ['import sys, pathlib, time', 'out = pathlib.Path(sys.argv[1]) / "canvaskit"', 'out.mkdir()',
                         f'assert pathlib.Path(sys.argv[1]).parent == pathlib.Path({str(scratch)!r}), sys.argv',
                         'assert sys.argv[2:] == ["--build", sys.argv[1] + "/skia"], sys.argv',
                         f'open({str(count)!r}, "a").write("b")', 'time.sleep(0.3)']
                lines += [f'(out / {n!r}).write_bytes({b!r})' for n, b in files.items()]
                builder.write_text('\n'.join(lines + [f'sys.exit({rc})']) + '\n')

            with mock.patch.dict(kit.FILES, pins, clear=True), mock.patch.object(TOOLS, 'fetch_canvaskit', return_value=kit), \
                    mock.patch.object(TOOLS, 'FETCH_CANVASKIT', builder), mock.patch.object(TOOLS, 'BUILD_SCRATCH', scratch), \
                    mock.patch.object(TOOLS, 'CANVASKIT_RELEASE', (Path(d) / 'no-release').as_uri()):
                build({**good, 'canvaskit.wasm': b'other'})
                with self.assertRaises(SystemExit):   # other bytes: nothing is kept
                    TOOLS.canvaskit(cache, dict(os.environ))
                build(good, rc=3)
                with self.assertRaisesRegex(TOOLS.Missing, 'CanvasKit build failed'):
                    TOOLS.canvaskit(cache, dict(os.environ))
                self.assertEqual([p.name for p in cache.iterdir()], ['.canvaskit.lock'])
                count.unlink()
                build(good)
                got = []
                both = [threading.Thread(target=lambda: got.append(TOOLS.canvaskit(cache, dict(os.environ)))) for _ in range(2)]
                for t in both:
                    t.start()
                for t in both:
                    t.join(30)
                self.assertEqual(count.read_text(), 'b')   # the second check waited and found it made
                self.assertEqual(len(set(got)), 1)
                got = got[0]
                self.assertEqual({p.name: p.read_bytes() for p in got.iterdir()}, good)
                self.assertEqual(stat.S_IMODE(got.stat().st_mode), 0o755)
                self.assertEqual(sorted(p.name for p in cache.iterdir()), ['.canvaskit.lock', got.name])
                self.assertEqual(list(scratch.iterdir()), [])   # the build tree went with its folder
                builder.unlink()   # a later run builds nothing
                self.assertEqual(TOOLS.canvaskit(cache, dict(os.environ)), got)
                (got / 'canvaskit.js').write_bytes(b'swapped')
                with self.assertRaises(SystemExit):   # a cached folder holding other bytes is refused
                    TOOLS.canvaskit(cache, dict(os.environ))

    def test_a_release_that_has_the_pinned_canvaskit_saves_the_build_and_one_with_other_bytes_does_not(self):
        kit = TOOLS.fetch_canvaskit()
        good = {'canvaskit.js': b'js', 'canvaskit.wasm': b'wasm'}
        pins = {n: hashlib.sha256(b).hexdigest() for n, b in good.items()}
        with tempfile.TemporaryDirectory() as d:
            cache, scratch, builder = self.fake_canvaskit(d, 'sys.exit("built")')
            release = Path(d) / 'release'
            release.mkdir()
            with mock.patch.dict(kit.FILES, pins, clear=True), mock.patch.object(TOOLS, 'fetch_canvaskit', return_value=kit), \
                    mock.patch.object(TOOLS, 'FETCH_CANVASKIT', builder), mock.patch.object(TOOLS, 'BUILD_SCRATCH', scratch), \
                    mock.patch.object(TOOLS, 'CANVASKIT_RELEASE', release.as_uri()), redirect_stdout(io.StringIO()):
                for files in ({}, {'canvaskit.js': b'js'}, {**good, 'canvaskit.wasm': b'other'}):
                    for name, data in files.items():
                        (release / name).write_bytes(data)
                    with self.assertRaisesRegex(TOOLS.Missing, 'CanvasKit build failed'):   # it went on to build
                        TOOLS.canvaskit(cache, dict(os.environ))
                    self.assertEqual([p.name for p in cache.iterdir()], ['.canvaskit.lock'])
                (release / 'canvaskit.wasm').write_bytes(b'wasm')
                got = TOOLS.canvaskit(cache, dict(os.environ))
            self.assertEqual({p.name: p.read_bytes() for p in got.iterdir()}, good)
            self.assertEqual(stat.S_IMODE(got.stat().st_mode), 0o755)
            self.assertEqual(sorted(p.name for p in cache.iterdir()), ['.canvaskit.lock', got.name])

    def fake_canvaskit(self, d, body):
        """a cache, a scratch folder and a fake fetch_canvaskit.py whose build runs BODY (python lines)"""
        cache, scratch, bin_dir = Path(d) / 'cache', Path(d) / 'scratch', Path(d) / 'bin'
        for folder in (cache, scratch, bin_dir):
            folder.mkdir()
        builder = bin_dir / 'fetch_canvaskit.py'
        builder.write_text('import os, pathlib, subprocess, sys, time\n' + body + '\n')
        return cache, scratch, builder

    def test_a_killed_check_leaves_no_canvaskit_build_running_and_the_next_one_builds(self):
        # SEC-3368 F2: the build's child kept running after its holder was killed, beside the next check's build
        import signal, sys, textwrap, time
        with tempfile.TemporaryDirectory() as d:
            pid = Path(d) / 'sleeper'
            cache, scratch, builder = self.fake_canvaskit(d, f'p = subprocess.Popen(["sleep", "300"])\nopen({str(pid)!r}, "w").write(str(p.pid))\np.wait()')
            holder = subprocess.Popen([sys.executable, '-B', '-c', textwrap.dedent(f"""\
                import importlib.util, os, sys
                from pathlib import Path
                spec = importlib.util.spec_from_file_location('tools', {str(CI / 'test_tools.py')!r})
                tools = importlib.util.module_from_spec(spec); spec.loader.exec_module(tools)
                kit = tools.fetch_canvaskit()   # the real module, before FETCH_CANVASKIT names the fake build
                tools.fetch_canvaskit = lambda: kit
                tools.FETCH_CANVASKIT, tools.BUILD_SCRATCH = Path({str(builder)!r}), Path({str(scratch)!r})
                tools.CANVASKIT_RELEASE = 'file:///no-release'
                tools.canvaskit(Path({str(cache)!r}), dict(os.environ))
                """)], stdout=subprocess.DEVNULL)
            try:
                end = time.monotonic() + 20
                while not (pid.exists() and pid.read_text()) and time.monotonic() < end:
                    time.sleep(0.05)
                sleeper = int(pid.read_text())
                self.assertTrue(alive(sleeper))
                [tree] = list(scratch.iterdir())
                self.assertEqual(tree.name.split('-')[2], str(holder.pid))
                os.kill(holder.pid, signal.SIGKILL)   # the holder's own pid, as we started it
                holder.wait()
                end = time.monotonic() + 10
                while alive(sleeper) and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertFalse(alive(sleeper))
            finally:
                if holder.poll() is None:
                    os.kill(holder.pid, signal.SIGKILL)
                    holder.wait()
            self.assertTrue(tree.exists())   # what it left: the next build removes it, and builds
            kit = TOOLS.fetch_canvaskit()
            good = {'canvaskit.js': b'js', 'canvaskit.wasm': b'wasm'}
            builder.write_text('import pathlib, sys\nout = pathlib.Path(sys.argv[1]) / "canvaskit"\nout.mkdir()\n' +
                               ''.join(f'(out / {n!r}).write_bytes({b!r})\n' for n, b in good.items()))
            with mock.patch.dict(kit.FILES, {n: hashlib.sha256(b).hexdigest() for n, b in good.items()}, clear=True), \
                    mock.patch.object(TOOLS, 'fetch_canvaskit', return_value=kit), \
                    mock.patch.object(TOOLS, 'CANVASKIT_RELEASE', 'file:///no-release'), \
                    mock.patch.object(TOOLS, 'FETCH_CANVASKIT', builder), mock.patch.object(TOOLS, 'BUILD_SCRATCH', scratch):
                got = TOOLS.canvaskit(cache, dict(os.environ))
            self.assertEqual({p.name: p.read_bytes() for p in got.iterdir()}, good)
            self.assertEqual(list(scratch.iterdir()), [])

    def test_a_canvaskit_build_past_its_deadline_is_stopped_whole(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            pid = Path(d) / 'sleeper'
            cache, scratch, builder = self.fake_canvaskit(d, f'p = subprocess.Popen(["sleep", "300"])\nopen({str(pid)!r}, "w").write(str(p.pid))\np.wait()')
            kit = TOOLS.fetch_canvaskit()
            for seconds in (1, 4, 16, 64):   # until the build got as far as its sleeper: a busy machine takes its time to start it
                with mock.patch.object(TOOLS, 'fetch_canvaskit', return_value=kit), mock.patch.object(TOOLS, 'FETCH_CANVASKIT', builder), \
                        mock.patch.object(TOOLS, 'BUILD_SCRATCH', scratch), mock.patch.object(TOOLS, 'CANVASKIT_BUILD_SECONDS', seconds), \
                        mock.patch.object(TOOLS, 'CANVASKIT_RELEASE', 'file:///no-release'):
                    with self.assertRaisesRegex(TOOLS.Missing, 'deadline'):
                        TOOLS.canvaskit(cache, dict(os.environ))
                if pid.exists() and pid.read_text():
                    break
            sleeper = int(pid.read_text())
            end = time.monotonic() + 10
            while alive(sleeper) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertFalse(alive(sleeper))
            self.assertEqual(list(scratch.iterdir()), [])

    def test_a_check_waits_for_anothers_canvaskit_build_saying_so_and_not_forever(self):
        # SEC-3368 F3: the wait had no deadline and printed nothing. FU5: the wait runs in a child with a timeout of its own,
        # so a wait that never ends fails here instead of hanging the suite
        import fcntl, signal, sys, textwrap
        with tempfile.TemporaryDirectory() as d:
            cache, scratch, builder = self.fake_canvaskit(d, 'sys.exit("the fake build ran: nothing held the lock")')
            fd = os.open(cache / '.canvaskit.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                os.pwrite(fd, b'pid 4242 (since 10:00:00)', 0)
                waiter = subprocess.Popen([sys.executable, '-B', '-c', textwrap.dedent(f"""\
                    import importlib.util, os
                    from pathlib import Path
                    spec = importlib.util.spec_from_file_location('tools', {str(CI / 'test_tools.py')!r})
                    tools = importlib.util.module_from_spec(spec); spec.loader.exec_module(tools)
                    kit = tools.fetch_canvaskit()
                    tools.fetch_canvaskit = lambda: kit
                    tools.FETCH_CANVASKIT, tools.BUILD_SCRATCH = Path({str(builder)!r}), Path({str(scratch)!r})
                    tools.CANVASKIT_LOCK_SECONDS, tools.CANVASKIT_LOCK_SAY = 0.3, 0.1
                    try:
                        tools.canvaskit(Path({str(cache)!r}), dict(os.environ))
                        print('RESULT none')
                    except tools.Missing as e:
                        print('RESULT missing', e)
                    """)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                try:
                    out, _ = waiter.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    os.kill(waiter.pid, signal.SIGKILL)   # the waiter's own pid, as we started it
                    waiter.communicate()
                    self.fail('a check waiting for the CanvasKit lock did not stop at its deadline')
            finally:
                os.close(fd)
            self.assertRegex(out, r'RESULT missing .*pid 4242.*has held the CanvasKit build')
            self.assertIn('waiting for the CanvasKit build that pid 4242 (since 10:00:00) holds', out)
            self.assertGreaterEqual(out.count('waiting'), 2)

    def test_a_build_tree_of_a_running_check_or_of_another_user_stays(self):
        # SEC-3368 FU3: left_behind removes only this user's trees whose check is gone
        import sys
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d)
            gone = subprocess.Popen([sys.executable, '-c', ''])
            gone.wait()
            trees = {name: parent / f'frostline-canvaskit-{pid}-x' for name, pid in
                     (('gone', gone.pid), ('running', os.getpid()), ('pid 1', 1))}
            for tree in trees.values():
                tree.mkdir()
                (tree / 'skia').mkdir()
            with redirect_stdout(io.StringIO()), mock.patch.object(TOOLS.os, 'getuid', return_value=os.getuid() + 1):
                TOOLS.left_behind(parent)   # every tree is another user's
            self.assertEqual(sorted(p.name for p in parent.iterdir()), sorted(t.name for t in trees.values()))
            with redirect_stdout(io.StringIO()):
                TOOLS.left_behind(parent)   # this user's: only the one whose check is gone goes
            self.assertEqual(sorted(p.name for p in parent.iterdir()), sorted(trees[n].name for n in ('running', 'pid 1')))

    @unittest.skipIf(PC.PUBLIC_ONLY, PC.PUBLIC_TREE_SKIP + ': the check runners\' disk set-up (runner_scratch.py)')
    def test_the_canvaskit_build_tree_goes_where_the_runners_bind_tmp(self):
        spec = importlib.util.spec_from_file_location('runner_scratch_under_tools_test', CI / 'runner_scratch.py')
        scratch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scratch)
        self.assertIn(('tmp', Path('/tmp'), False), scratch.binds(Path.home()))
        self.assertEqual(TOOLS.BUILD_SCRATCH, scratch.SCRATCH / 'tmp')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(TOOLS, 'BUILD_SCRATCH', Path(d) / 'none'):
            self.assertEqual(TOOLS.build_parent(Path(d)), Path(d))   # no scratch disk: beside the cache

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
                self.assertRaisesRegex(TOOLS.Missing, r'clang\+\+-19.*spirv-val.*apt-get install -y --no-install-recommends clang-19 llvm-19-dev'):
            TOOLS.msl(Path(cache), {})

    def test_the_msl_suite_is_in_the_check(self):
        self.assertIn(TOOLS.MSL_SUITE, PC.SUITES)
        self.assertEqual(PC.OWN_PART['msl'], TOOLS.MSL_SUITE)   # the one part that builds its tools

    def test_a_tree_step_that_fails_is_the_tree_not_the_box(self):
        with self.assertRaisesRegex(TOOLS.Broken, 'irtime failed'):
            TOOLS._run(['false'], what='irtime', tree=True)
        with self.assertRaisesRegex(TOOLS.Missing, 'git fetch of Indium failed'):
            TOOLS._run(['false'], what='git fetch of Indium')

    def test_the_msl_tools_key_covers_their_recipe(self):
        src = Path(TOOLS.__file__).read_text()   # a recipe-only change (flags, link lines, git apply) must rebuild the tools
        self.assertIn("Path(__file__).read_bytes()", src.split('def msl(', 1)[1].split('target = cache', 1)[0])


if __name__ == '__main__':
    unittest.main()
