"""The Go gate inside canon/ci/pr_check.py and canon/go/tools/check.py (2026-11-26, pr-check-speed r4).

What must hold: the gate runs for every Go change and every release; go-pins runs whenever an input of a pinned binary
changed, on a release and when git cannot say what changed; the gate overlaps the Python suites with memory to spare, and its
lanes each other only with memory and CPUs to spare (else go-pins alone runs beside the others); a failing step in one lane fails the gate and no further step starts; nothing the gate
started outlives the check; and only a documentation change that nothing in a suite reads leaves that suite out."""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]
GATE = CI.parent / 'go/tools/check.py'
# What check.py reads from its environment: a test names the ones it sets and clears the rest
GATE_KNOBS = ('FROSTLINE_GO_LINT_MODULES', 'FROSTLINE_GO_TEST_P', 'FROSTLINE_GO_PINS', 'FROSTLINE_GORU_TESTS', 'FROSTLINE_GO_GATE_PARALLEL',
              'FROSTLINE_KIT_RELEASE', 'FROSTLINE_FUZZ_EXECS', 'FROSTLINE_GO_RACE_DIRS', 'FROSTLINE_GO_RACE_WHY')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC = load('pr_check_go_gate_under_test', Path(os.environ.get('FL_PR_CHECK_SRC') or CI / 'pr_check.py'))


def listed(*modules):
    """The MODULES (check.py names) that canon/ci/suites.json lists in go_lint_modules, space-separated: all four in the private
    tree, the two workers in the public one, whose suites.json has no private section. One beside canon/ is named from canon/
    (../review/statediff)."""
    return ' '.join(m for m in modules if os.path.normpath(f'canon/{m}') + '/' in PC.GO_LINT_MODULES)


class Tree(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='gogate-')
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        (self.repo / 'canon/go/tools').mkdir(parents=True)

    def plan(self, paths, env=None, lint=True, tests=True):
        with mock.patch.object(PC, 'REPO', self.repo), mock.patch.object(PC, 'changed_paths', return_value=paths):
            return PC.go_plan(env or {}, do_lint=lint, do_tests=tests)


class Plan(Tree):
    def test_a_change_to_anything_a_pinned_binary_is_built_from_builds_the_pins(self):
        for path in ('canon/go/domain/model/rect.go', 'canon/go/go.mod', 'canon/go/vendor/modules.txt',
                     'canon/go/cmd/frostline/linux-arm64.sha256', 'canon/stack/tools/resident-worker/main.go',
                     'canon/stack/tools/goru-worker/go.sum', 'canon/stack/kit/go-pins.sh'):
            argv, env = self.plan([path])
            self.assertEqual(argv[-2:], [str(self.repo / 'canon/go/tools/check.py'), 'all'], path)
            self.assertEqual(env['FROSTLINE_GO_PINS'], '1', path)

    def test_a_gate_input_that_no_binary_holds_runs_the_gate_without_the_pins(self):
        for path in ('canon/ci/pr_check.py',) + PC.GO_CODE_MODE_INPUTS + PC.GO_ORACLE_INPUTS:
            _argv, env = self.plan([path])
            self.assertEqual(env['FROSTLINE_GO_PINS'], '0', path)

    def race(self, files):
        """go_race_dirs for a diff of FILES {path: text, or None for a removed file}."""
        for path, text in files.items():
            if text is None:
                (self.repo / path).unlink(missing_ok=True)
            else:
                (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / path).write_text(text)
        _argv, env = self.plan(list(files))
        return env['FROSTLINE_GO_RACE_DIRS'], env['FROSTLINE_GO_RACE_WHY']

    def test_a_change_of_plain_go_source_races_its_packages_and_their_importers(self):
        go = 'package x\n'
        self.assertEqual(self.race({'canon/go/cli/serve/a.go': go, 'canon/go/cli/serve/a_test.go': go,
                                    'canon/go/domain/model/m_test.go': go, 'canon/go/main.go': go, 'canon/docs/X.md': 'x'}),
                         ('. cli/serve domain/model:tests', 'changed+importers'))
        # a file outside canon/go other than Markdown: the packages whose tests read outside canon/go or start python3 come too
        self.assertEqual(self.race({'canon/go/cli/serve/a.go': go, 'canon/stack/tools/frostline.py': 'x'})[0], 'cli/serve outside')
        # a system or an architecture in a //go:build line is the race run's own build
        self.assertEqual(self.race({'canon/go/a/b_linux.go': '//go:build linux && (arm64 || amd64) && !cgo\n\npackage b\n'})[0], 'a')

    def test_anything_else_under_canon_go_or_another_gate_input_races_every_package_and_says_why(self):
        go = 'package x\n'
        cases = {'canon/go/go.mod': 'is not Go source', 'canon/go/go.sum': 'is not Go source',
                 'canon/go/a/testdata/x.json': 'is not Go source', 'canon/go/a/testdata/gen.go': 'is not Go source',
                 'canon/go/a/embed.txt': 'is not Go source', 'canon/go/vendor/x/y.go': 'is not Go source',
                 'canon/go/tools/check.py': 'is not Go source', 'canon/go/service/servicetest/h.go': 'test helper package',
                 'canon/go/ports/fake/f.go': 'test helper package', 'canon/go/test/budget/b.go': 'test helper package',
                 'canon/ci/pr_check.py': 'an input of the whole Go gate', PC.GO_ORACLE_INPUTS[0]: 'an input of the whole Go gate'}
        for path, why in cases.items():
            with self.subTest(path=path):
                dirs, said = self.race({path: go, 'canon/go/cli/serve/a.go': go})
                self.assertEqual(dirs, '')
                self.assertIn(path, said)
                self.assertIn(why, said)
        for text, why in (('//go:build rootruling\n\npackage a\n', 'builds only with tag rootruling'),
                          ('//go:build linux && integration\n\npackage a\n', 'builds only with tag integration'),
                          ('// Code generated by schemagen. DO NOT EDIT.\n\npackage a\n', 'is generated'),
                          (None, 'was removed')):
            with self.subTest(text=text):
                self.assertEqual(self.race({'canon/go/a/x.go': text}), ('', f'canon/go/a/x.go {why}'))
        self.assertEqual(PC.go_race_dirs(['canon/stack/tools/x.py']), ('', 'no Go package changed'))
        _argv, env = self.plan(['canon/go/a/x.go'], {'FROSTLINE_KIT_RELEASE': '1'})
        self.assertEqual(env['FROSTLINE_GO_RACE_DIRS'], '')

    def test_a_release_runs_the_gate_and_the_pins_whatever_changed(self):
        for paths in ([], ['canon/docs/X.md']):
            argv, env = self.plan(paths, {'FROSTLINE_KIT_RELEASE': '4.38', 'FROSTLINE_GO_PINS': '0'})
            self.assertEqual((argv[-1], env['FROSTLINE_GO_PINS']), ('all', '1'), paths)

    def test_a_check_with_fixed_workers_holds_the_go_race_run_to_them_too(self):
        _argv, env = self.plan(['canon/go/domain/x.go'], {'FROSTLINE_PR_CHECK_WORKERS': '3'})
        self.assertEqual(env['FROSTLINE_GO_TEST_P'], '3')
        _argv, env = self.plan(['canon/go/domain/x.go'], {'FROSTLINE_PR_CHECK_WORKERS': '3', 'FROSTLINE_GO_TEST_P': '5'})
        self.assertEqual(env['FROSTLINE_GO_TEST_P'], '5')   # the gate's own knob wins

    def test_by_default_the_go_race_run_shares_the_cpus_with_the_checks_on_the_box(self) -> None:
        # go's default (-p and -parallel = CPUs under -race) starved the gate's timing tests on a shared runner: nobody sets anything
        for cpus, checks, want in ((8, 1, '4'), (8, 2, '4'), (8, 3, '2'), (8, 4, '2'), (8, 6, '2'), (16, 1, '8'), (16, 3, '5'),
                                   (2, 1, '2'), (1, 1, '2')):
            for asked in ({}, {'FROSTLINE_PR_CHECK_WORKERS': '0'}, {'FROSTLINE_GO_TEST_P': 'x'}):
                with mock.patch.object(PC, 'cpu_count', return_value=cpus), mock.patch.object(PC, 'active_checks', return_value=checks):
                    _argv, env = self.plan(['canon/go/domain/x.go'], asked)
                self.assertEqual(env['FROSTLINE_GO_TEST_P'], want, (cpus, checks, asked))

    def test_a_race_part_with_a_machine_to_itself_runs_three_packages_at_a_time(self) -> None:
        for cpus, checks, want in ((4, 1, '3'), (8, 1, '4'), (2, 1, '2'), (4, 2, '2'), (8, 3, '2')):
            with mock.patch.object(PC, 'cpu_count', return_value=cpus), mock.patch.object(PC, 'active_checks', return_value=checks), \
                    mock.patch.object(PC, 'changed_paths', return_value=None):
                for part, n in (('go-race-1', want), ('go-rest', str(max(2, min(cpus // 2, cpus // checks))))):
                    _argv, env = PC.go_plan({}, do_lint=False, do_tests=True, part=part)
                    self.assertEqual(env['FROSTLINE_GO_TEST_P'], n, (cpus, checks, part))
                _argv, env = PC.go_plan({'FROSTLINE_GO_TEST_P': '5'}, do_lint=False, do_tests=True, part='go-race-1')
                self.assertEqual(env['FROSTLINE_GO_TEST_P'], '5')

    def test_an_unknown_diff_runs_the_gate_and_the_pins(self):
        _argv, env = self.plan(None, {'FROSTLINE_GO_PINS': '0'})
        self.assertEqual(env['FROSTLINE_GO_PINS'], '1')

    def test_a_caller_cannot_switch_the_pins_off_for_a_go_change(self):
        _argv, env = self.plan(['canon/go/domain/x.go'], {'FROSTLINE_GO_PINS': '0'})
        self.assertEqual(env['FROSTLINE_GO_PINS'], '1')

    def test_the_jails_go_suite_runs_for_the_worker_the_broker_and_the_run_front_and_for_a_release(self):
        for path in ('canon/stack/tools/goru-worker/goru_containment_test.go', 'canon/stack/tools/goru-worker/main.go',
                     'canon/stack/tools/prelude.js', 'canon/go/codemode/run/broker_linux.go', 'canon/go/cli/coderun/coderun_linux.go',
                     'canon/stack/tools/frostline_flow_script.py', 'canon/stack/tools/tests/flow_script_worker.py'):
            argv, env = self.plan([path])
            self.assertEqual((argv[-1], env['FROSTLINE_GORU_TESTS']), ('all', '1'), path)
        for path in ('canon/go/domain/x.go', 'canon/stack/tools/verbs.json', 'canon/ci/pr_check.py'):
            argv, env = self.plan([path])
            self.assertEqual(env['FROSTLINE_GORU_TESTS'], '0', path)
        for path in ('canon/stack/tools/frostline_runtimes.py', 'canon/stack/tools/tests/frostline_run_x.py',
                     'canon/stack/tools/frostline_client.py', 'canon/stack/tools/frostline_client_main.py'):
            self.assertIsNone(self.plan([path]), path)
        self.assertEqual(self.plan(['canon/docs/X.md'], {'FROSTLINE_KIT_RELEASE': '4.38'})[1]['FROSTLINE_GORU_TESTS'], '1')
        self.assertEqual(self.plan(None)[1]['FROSTLINE_GORU_TESTS'], '1')

    def test_a_change_to_a_module_the_gate_only_lints_lints_the_modules_alone(self):
        for path in ('canon/valtools/labctl/app.go', 'canon/valtools/abtool/go.mod'):
            if not path.startswith(PC.GO_LINT_ONLY):   # a tree that does not list the module (the public one): no Go change
                self.assertIsNone(self.plan([path]), path)
                continue
            argv, env = self.plan([path])
            self.assertEqual((argv[-1], env['FROSTLINE_GO_PINS'], env['FROSTLINE_GORU_TESTS']), ('modules', '0', '0'), path)
            self.assertIsNone(self.plan([path], lint=False), path)   # their tests run in the Python suites
        self.assertEqual(self.plan(['canon/valtools/labctl/app.go', 'canon/go/x.go'])[0][-1], 'all')
        self.assertEqual(self.plan(['canon/valtools/labctl/app.go', 'canon/go/x.go'], lint=False)[0][-1], 'tests')

    def test_the_modules_beside_canon_go_are_linted_only_when_their_own_inputs_changed(self):
        resident, goru, labctl, abtool = 'stack/tools/resident-worker', 'stack/tools/goru-worker', 'valtools/labctl', 'valtools/abtool'
        prune, review, edge = 'valtools/janitor/prune', '../review/statediff', '../review/edge'
        labctl, abtool, prune, review, edge, both = (listed(labctl), listed(abtool), listed(prune), listed(review), listed(edge),
                                                     listed(labctl, abtool, prune, review, edge))
        for paths, env, linted in (
                (['canon/go/domain/x.go'], {}, ''),                    # canon/go alone: no network, none of the four
                (['canon/ci/pr_check.py'], {}, ''),
                (['canon/stack/tools/verbs.json'], {}, ''),
                (['canon/stack/tools/resident-worker/main.go'], {}, resident),
                (['canon/stack/tools/goru-worker/main.go'], {}, goru),
                (['canon/go/codemode/run/broker_linux.go'], {}, goru),   # the goru lane runs, so goru-worker is linted
                (['canon/valtools/labctl/app.go'], {}, labctl),
                (['canon/valtools/abtool/go.mod', 'canon/go/x.go'], {}, abtool),
                (['canon/valtools/janitor/prune/run.go'], {}, prune),
                (['review/statediff/diff.go'], {}, review),             # a module beside canon/
                (['review/edge/main.go'], {}, edge),
                (['canon/go/.golangci.yml'], {}, f'{resident} {both}'.strip()),
                (['canon/go/tools/check.py'], {}, f'{resident} {both}'.strip()),
                (['canon/go/tools/go.sum'], {}, f'{resident} {both}'.strip()),   # a new nilaway checks them again
                (['canon/ci/suites.json'], {}, f'{resident} {both}'.strip()),   # it lists them: one it adds is linted at once
                (['canon/docs/X.md'], {'FROSTLINE_KIT_RELEASE': '4.38'}, f'{resident} {goru} {both}'.strip()),
                (None, {'FROSTLINE_GO_LINT_MODULES': ''}, f'{resident} {goru} {both}'.strip())):
            plan = self.plan(paths, env)
            if plan is None:   # only a module the tree does not list changed: no gate at all
                self.assertEqual(linted, '', paths)
                continue
            self.assertEqual(plan[1]['FROSTLINE_GO_LINT_MODULES'], linted, paths)

    def test_no_go_change_no_gate(self):
        for paths in ([], ['canon/docs/X.md'], ['canon/stack/tools/frostline.py']):
            self.assertIsNone(self.plan(paths), paths)

    def test_the_mode_follows_what_the_check_was_asked_for(self):
        self.assertEqual(self.plan(['canon/go/x.go'], tests=False)[0][-1], 'lint')
        self.assertEqual(self.plan(['canon/go/x.go'], lint=False)[0][-1], 'tests')

    def test_a_file_moved_out_of_the_go_tree_is_a_go_change(self):
        def git(*args):
            subprocess.run(['git'] + list(args), cwd=self.repo, check=True, capture_output=True,
                           env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1'))
        git('init', '-q', '-b', 'main')
        (self.repo / 'canon/go/a.go').write_text('package a\n' * 20)
        git('add', '-A'), git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base')
        git('checkout', '-q', '-b', 'work'), git('mv', 'canon/go/a.go', 'moved.txt')
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'move')
        with mock.patch.object(PC, 'REPO', self.repo):
            self.assertEqual(PC.changed_paths(), ['canon/go/a.go', 'moved.txt'])


    def test_a_commit_already_on_main_is_checked_against_the_main_it_landed_on(self):
        # the check-pool after a merge: HEAD is main's tip, so its merge base is itself and no Go gate ran (#2514)
        def git(*args):
            return subprocess.run(['git'] + list(args), cwd=self.repo, check=True, capture_output=True, text=True,
                                  env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')).stdout.strip()
        commit = ('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm')
        git('init', '-q', '-b', 'main')
        (self.repo / 'canon/docs').mkdir(parents=True)
        (self.repo / 'canon/docs/X.md').write_text('x\n')
        git('add', '-A'), git(*commit, 'base')
        landed_on = git('rev-parse', 'HEAD')
        (self.repo / 'canon/go/scrub.go').write_text('package redact\n')
        git('add', '-A'), git(*commit, 'squash merge')
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_CLI_QUALITY_BASE'}   # a release line's base is not this test's
        with mock.patch.object(PC, 'REPO', self.repo), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(PC.merge_base(), landed_on)
            self.assertEqual(PC.changed_paths(), ['canon/go/scrub.go'])
            self.assertIsNotNone(PC.go_plan({}, do_lint=True, do_tests=True))
            # a branch off main is checked against main as before, and a base the caller names is kept
            git('checkout', '-q', '-b', 'work')
            (self.repo / 'canon/docs/Y.md').write_text('y\n')
            git('add', '-A'), git(*commit, 'work')
            self.assertEqual(PC.changed_paths(), ['canon/docs/Y.md'])
            self.assertIsNone(PC.go_plan({}, do_lint=True, do_tests=True))
            git('checkout', '-q', 'main')
            self.assertEqual(PC.merge_base('main'), git('rev-parse', 'HEAD'))

    def test_main_moving_under_a_waiting_check_does_not_change_its_change(self):
        # 12-14 #2944: the runner's origin/main is every client's to force-push. One from a stale fetch moved it back while the
        # check waited, and main's own commits were measured as the change's (113 paths where its first run had 11)
        def git(*args):
            return subprocess.run(['git'] + list(args), cwd=self.repo, check=True, capture_output=True, text=True,
                                  env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')).stdout.strip()
        commit = ('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm')
        def change(path, message):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(message + '\n')
            git('add', '-A'), git(*commit, message)
            return git('rev-parse', 'HEAD')
        git('init', '-q', '-b', 'main')
        old = change('canon/docs/A.md', 'old main')
        sent = change('canon/darling/base_replay.py', 'the main the check was sent against')
        git('checkout', '-q', '-b', 'work')
        change('canon/docs/Mine.md', 'the change')
        git('checkout', '-q', 'main')
        newer = change('canon/docs/B.md', 'main moved on')
        git('checkout', '-q', 'work')
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_CLI_QUALITY_BASE'}
        with mock.patch.object(PC, 'REPO', self.repo), mock.patch.dict(os.environ, env, clear=True):
            git('update-ref', 'refs/remotes/origin/main', old)          # a stale client pushed it back
            self.assertEqual(PC.changed_paths(), ['canon/darling/base_replay.py', 'canon/docs/Mine.md'])   # the escape
            with mock.patch.object(PC, 'MAIN_PIN', sent):
                for moved in (old, newer):
                    git('update-ref', 'refs/remotes/origin/main', moved)
                    self.assertEqual(PC.merge_base(), sent, moved)
                    self.assertEqual(PC.changed_paths(), ['canon/docs/Mine.md'], moved)
                    self.assertEqual(PC.pinned({'X': '1'}), {'X': '1', PC.MAIN_PIN_ENV: sent})
            with mock.patch.object(PC, 'MAIN_PIN', '0' * 40):         # a sha the runner does not have: origin/main as before
                git('update-ref', 'refs/remotes/origin/main', sent)
                self.assertEqual(PC.changed_paths(), ['canon/docs/Mine.md'])
            # no pin (a check run here): the ratchets get the merge base this check resolved, never a base of their own
            self.assertEqual(PC.pinned({'X': '1'}), {'X': '1', PC.MAIN_PIN_ENV: sent})


class Room(Tree):
    def budget(self, argv=(), env=None, free_gib=29, paths=('canon/go/x.go',)):
        (self.repo / 'canon/go/tools/check.py').write_text('')
        real = Path.read_text

        def read_text(path, *a, **k):
            return 'MemAvailable: %d kB\n' % (free_gib << 20) if str(path) == '/proc/meminfo' else real(path, *a, **k)
        with mock.patch.object(PC, 'REPO', self.repo), mock.patch.object(PC, 'changed_paths', return_value=list(paths)), \
                mock.patch.object(Path, 'read_text', read_text):
            return PC.budget_default(list(argv), {'FROSTLINE_PR_CHECK_ON_RUNNER': '1'} if env is None else env)

    def test_a_full_check_with_a_gate_to_run_gets_the_gate_budget_and_on_a_free_runner_the_larger_one(self):
        self.assertEqual(self.budget(), PC.OVERLAP_MEM_MAX)
        self.assertEqual(self.budget(argv=['--profile', 'p.json']), PC.OVERLAP_MEM_MAX)
        self.assertEqual(self.budget(env={}), PC.GATE_MEM_MAX)                  # not a runner: the gate still has to fit
        self.assertEqual(self.budget(free_gib=13), PC.GATE_MEM_MAX)
        self.assertEqual(self.budget(paths=['canon/docs/X.md']), PC.MEM_MAX)    # no gate, nothing to overlap
        for argv in (['--tests'], ['--lint'], ['--suite', 's'], ['--suite=s'], ['--changed'], ['--affected']):
            self.assertEqual(self.budget(argv=argv), PC.MEM_MAX, argv)

    def test_a_part_that_runs_suites_has_a_machine_of_its_own_to_use(self):
        for argv in (['--part', 'python-1'], ['--part=msl'], ['--local', '--part', f'python-{PC.PYTHON_PARTS}']):
            self.assertEqual(self.budget(argv=argv), PC.PART_MEM_MAX, argv)
        self.assertEqual(self.budget(argv=['--part', 'lint']), PC.MEM_MAX)
        self.assertEqual(self.budget(argv=['--part', 'go-race-1']), PC.OVERLAP_MEM_MAX)
        self.assertEqual(PC.scratch_default(PC.PART_MEM_MAX), PC.SCRATCH_MAX)   # nothing it writes grew
        # nilaway takes 5.3 GB and runs in go-rest: the cap of the other Go parts would leave it none to spare
        self.assertEqual(self.budget(argv=['--part', 'go-rest']), PC.REST_MEM_MAX)
        self.assertEqual(self.budget(argv=['--part', 'go-rest'], paths=['README.md']), PC.MEM_MAX)   # it has nothing to run
        self.assertGreater(PC.size_arg(PC.REST_MEM_MAX), 1.5 * 5.3e9)
        self.assertEqual(PC.scratch_default(PC.REST_MEM_MAX), PC.OVERLAP_SCRATCH_MAX)
        self.assertGreater(PC.size_arg(PC.PART_MEM_MAX), PC.size_arg(PC.MEM_MAX))

    def test_the_side_modules_lint_alone_keeps_the_ordinary_budget(self):
        self.assertEqual(self.budget(paths=('canon/valtools/labctl/app.go',)), PC.MEM_MAX)
        self.assertEqual(self.budget(paths=('canon/valtools/labctl/app.go', 'canon/go/x.go')), PC.OVERLAP_MEM_MAX)

    def test_the_gate_overlaps_whenever_the_budget_has_room_however_many_checks_share_the_cpus(self):
        self.assertTrue(PC.overlap_room(PC.OVERLAP_NEEDS))
        self.assertFalse(PC.overlap_room(PC.OVERLAP_NEEDS - 1))
        self.assertFalse(PC.overlap_room(None))

    def test_the_scratch_cap_grows_only_with_a_gate_budget(self):
        self.assertEqual(PC.scratch_default(PC.OVERLAP_MEM_MAX), PC.OVERLAP_SCRATCH_MAX)
        self.assertEqual(PC.scratch_default(PC.GATE_MEM_MAX), PC.OVERLAP_SCRATCH_MAX)
        self.assertEqual(PC.scratch_default(PC.MEM_MAX), PC.SCRATCH_MAX)

    def test_the_ordinary_budget_is_too_small_to_overlap(self):
        self.assertLess(PC.size_arg(PC.MEM_MAX), PC.OVERLAP_NEEDS)
        self.assertLess(PC.size_arg(PC.GATE_MEM_MAX), PC.OVERLAP_NEEDS)
        self.assertGreater(PC.size_arg(PC.OVERLAP_MEM_MAX), PC.OVERLAP_NEEDS)

    def test_the_pool_takes_a_smaller_share_while_the_gate_runs_beside_it(self):
        with mock.patch.object(PC, 'cpu_count', return_value=8), mock.patch.object(PC, 'active_checks', return_value=1), \
                mock.patch.object(PC, 'fixed_workers', return_value=None), \
                mock.patch.object(PC, 'MAX_WORKERS', 8), mock.patch.object(PC, 'WORKERS_PER_CPU', 1.0):   # a runner sets its own
            alone = PC.worker_allowance()
            PC.GO_BESIDE.set()
            self.addCleanup(PC.GO_BESIDE.clear)
            self.assertEqual((alone, PC.worker_allowance()), (8, 6))


class Beside(unittest.TestCase):
    def start(self, code):
        out = io.StringIO()
        patch = mock.patch.object(PC, 'say', side_effect=lambda line: out.write(line + '\n'))
        patch.start()
        self.addCleanup(patch.stop)
        beside = PC.GoBeside([sys.executable, '-c', code], dict(os.environ))
        self.addCleanup(beside.stop)
        return beside, out

    def test_the_gates_lines_and_verdict_come_through_and_a_failure_fails_the_check(self):
        for code, rc, word in (('print("Go gate: one")', 0, 'PASS'), ('import sys; print("Go gate: one"); sys.exit(1)', 1, 'FAIL')):
            beside, out = self.start(code)
            self.assertEqual(beside.wait(), rc)
            self.assertRegex(out.getvalue(), r'Go gate: one\nPR-CHECK Go %s \d+s\n' % word)
            self.assertFalse(PC.GO_BESIDE.is_set())

    def test_it_is_asked_to_run_its_lanes_one_after_the_other(self):
        # at once, nilaway and the race tests are 6.5 GiB together: a check was killed under 7G with no verdict (2026-12-03)
        beside, out = self.start('import os; print(os.environ["FROSTLINE_GO_GATE_PARALLEL"])')
        self.assertEqual(beside.wait(), 0)
        self.assertEqual(out.getvalue().splitlines()[0], '0')
        done = subprocess.CompletedProcess(['gate'], 0)
        with mock.patch.object(PC, 'go_plan', return_value=(['gate'], {})), \
                mock.patch.object(PC.subprocess, 'run', return_value=done) as ran, contextlib.redirect_stdout(io.StringIO()):
            PC.go_check({}, do_lint=True, do_tests=True)
        self.assertEqual(ran.call_args.kwargs['env']['FROSTLINE_GO_GATE_PARALLEL'], '0', 'in turn with the suites too')

    def test_stop_ends_the_gate_and_what_it_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark = Path(tmp) / 'child'
            beside, _out = self.start(
                'import subprocess, sys, time, pathlib\n'
                'c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
                f'pathlib.Path({str(mark)!r}).write_text(str(c.pid))\ntime.sleep(60)')
            deadline = time.monotonic() + 20
            while not (mark.exists() and mark.read_text()) and time.monotonic() < deadline:
                time.sleep(0.02)
            pid = int(mark.read_text())
            beside.stop()
            self.assertIsNotNone(beside.p.poll())

            def running():
                try:
                    return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] not in ('Z', 'X')   # X: being reaped
                except OSError:
                    return False
            while running() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(running())


@unittest.skipUnless(GATE.is_file(), 'the Go tree is not in this export')
class Gate(unittest.TestCase):
    def setUp(self):
        self.G = load('frostline_go_check_under_test', GATE)
        scratch = tempfile.TemporaryDirectory(prefix='gogate-')
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def quiet(self, call):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            call()
        return out.getvalue()

    def step(self, code):
        return lambda: self.G.run(sys.executable, '-c', code, env=dict(os.environ))

    def test_lanes_at_once_both_run_and_each_steps_output_stays_in_one_block(self):
        self.G.ROOT = self.tmp
        # each lane's step prints, waits for the other to have started, and prints again: only lanes that overlap can pass
        both = ('import pathlib, time, sys\nme, other = sys.argv[1:]\nprint(me, 1, flush=True)\npathlib.Path(me).touch()\n'
                'end = time.monotonic() + 30\n'
                'while not pathlib.Path(other).exists():\n    assert time.monotonic() < end\n    time.sleep(0.01)\nprint(me, 2)')

        def lane(me, other):
            return lambda: self.G.run(sys.executable, '-c', both, me, other, env=dict(os.environ))
        out = self.quiet(lambda: self.G.run_lanes([lane('a', 'b'), lane('b', 'a')], True))
        self.assertIn('a 1\na 2\n', out)
        self.assertIn('b 1\nb 2\n', out)

    def test_a_lane_beside_runs_while_the_others_run_in_turn(self):
        self.G.ROOT = self.tmp
        # the beside lane waits until the SECOND lane has started: it passes only if it is still running then
        wait = ('import pathlib, time, sys\nend = time.monotonic() + 30\n'
                'while not pathlib.Path(sys.argv[1]).exists():\n    assert time.monotonic() < end\n    time.sleep(0.01)\nprint("pins saw", sys.argv[1])')
        mark = 'import pathlib, sys\npathlib.Path(sys.argv[1]).touch()\nprint("lane", sys.argv[1])'
        order = []

        def lane(name):
            def body():
                order.append(name)
                self.G.run(sys.executable, '-c', mark, str(self.tmp / name), env=dict(os.environ))
            return body

        def pins():
            self.G.run(sys.executable, '-c', wait, str(self.tmp / 'second'), env=dict(os.environ))
        out = self.quiet(lambda: self.G.run_lanes([lane('first'), lane('second')], False, beside=pins))
        self.assertEqual(order, ['first', 'second'])
        self.assertIn('pins saw', out)
        self.assertFalse(self.G.run.buffered)

    def test_a_failing_lane_beside_fails_the_gate_and_the_lanes_in_turn_stop(self):
        self.G.ROOT = self.tmp
        ran = threading.Event()

        def first():
            self.assertTrue(self.G.run.failed.wait(30))   # the lane beside has failed before the next step
            self.step('pass')()

        def second():
            ran.set()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(subprocess.CalledProcessError) as caught:
            self.G.run_lanes([first, second], False, beside=self.step('import sys; print("pins boom"); sys.exit(4)'))
        self.assertEqual(caught.exception.returncode, 4)
        self.assertFalse(ran.is_set())
        self.assertIn('pins boom', out.getvalue())

    def test_a_failing_step_fails_the_gate_and_no_further_step_starts(self):
        for parallel in (False, True):
            self.G = load('frostline_go_check_under_test', GATE)
            self.G.ROOT = self.tmp
            ran = threading.Event()

            def failing():
                self.step('import sys; print("boom"); sys.exit(3)')()

            def other():
                self.assertTrue(self.G.run.failed.wait(30) if parallel else True)
                self.step('pass')()
                ran.set()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(subprocess.CalledProcessError) as caught:
                self.G.run_lanes([failing, other], parallel)
            self.assertEqual(caught.exception.returncode, 3, parallel)
            self.assertFalse(ran.is_set(), parallel)
            self.assertIn('Go gate: FAIL', out.getvalue())
            if parallel:
                self.assertIn('boom', out.getvalue())

    def test_go_test_takes_n_packages_and_by_default_half_the_cpus_and_sixteen_tests_at_most_in_all(self) -> None:
        self.assertEqual(self.G.test_processes({'FROSTLINE_GO_TEST_P': '3'}), ['-p=3', '-parallel=3'])
        for cpus, p, parallel in ((8, 4, 4), (16, 8, 2), (3, 2, 2), (1, 2, 2), (64, 32, 2)):
            with mock.patch.object(self.G, 'cpus', return_value=cpus):
                for asked in ({}, {'FROSTLINE_GO_TEST_P': ''}, {'FROSTLINE_GO_TEST_P': '0'}, {'FROSTLINE_GO_TEST_P': '-1'}):
                    self.assertEqual(self.G.test_processes(asked), [f'-p={p}', f'-parallel={parallel}'], (cpus, asked))
        for n in range(1, 40):
            flags = self.G.test_processes({'FROSTLINE_GO_TEST_P': str(n)})
            p, parallel = (int(f.split('=')[1]) for f in flags)
            self.assertEqual(p, n)
            self.assertTrue(2 <= parallel <= max(2, n), flags)
            self.assertTrue(p * parallel <= max(self.G.TESTS_AT_ONCE, 2 * p), flags)

    def test_what_the_environment_asks_decides_and_otherwise_memory_and_cpus_do(self):
        with mock.patch.object(self.G, 'cpus', return_value=8):
            for room, want in ((self.G.PARALLEL_NEEDS, True), (self.G.PARALLEL_NEEDS - 1, False), (3 << 30, False), (None, False)):
                with mock.patch.object(self.G, 'memory_headroom', return_value=room):
                    self.assertEqual(self.G.lanes_at_once({}), want, room)
                    self.assertTrue(self.G.lanes_at_once({'FROSTLINE_GO_GATE_PARALLEL': '1'}))
                    self.assertFalse(self.G.lanes_at_once({'FROSTLINE_GO_GATE_PARALLEL': '0'}))
        with mock.patch.object(self.G, 'cpus', return_value=2), mock.patch.object(self.G, 'memory_headroom', return_value=64 << 30):
            self.assertFalse(self.G.lanes_at_once({}))

    def all_pass(self, args, **skipped):
        """What `go test -json ARGS` says when each test ARGS name with -run passes, but SKIPPED ({name: its words})"""
        asked = dict(zip(args, args[1:])).get('-run', '')[2:-2].split('|')
        lines = []
        for package, names in self.G.worker_tests().items():
            for name in (n for n in names if n in asked):
                row = {'Package': package, 'Test': name}
                if name in skipped:
                    lines.append({**row, 'Action': 'output', 'Output': f'    a_test.go:7: {skipped[name]}\n'})
                lines.append({**row, 'Action': 'skip' if name in skipped else 'pass'})
        return [json.dumps(line) for line in lines]

    def gate(self, env, mode='all', room=64 << 30):
        """The commands `check.py MODE` runs, with every tool a stand-in and ROOM bytes of memory to take."""
        ran = []

        def run(*args, env, capture=False, cwd=None, tee=False, events=None):
            ran.append(' '.join(map(str, args)) + (f' @{cwd}' if cwd else ''))
            if events:
                return events(self.all_pass(args))
            if ('golangci-lint' in ran[-1] or 'nilaway' in ran[-1]) and '-modfile=' in env.get('GOFLAGS', ''):
                ran[-1] += ' GOFLAGS=' + env['GOFLAGS']
            return self.built_worker(args) if 'goru-worker/build.sh' in ran[-1] else ''
        stand_in = mock.MagicMock(side_effect=run)
        with mock.patch.object(self.G, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(self.G, 'install_nilaway', return_value=Path('/cache/nilaway')), \
                mock.patch.object(self.G, 'goru_source', return_value=Path('/cache/goru-source-x')), \
                mock.patch.object(self.G, 'memory_headroom', return_value=room), \
                mock.patch.object(self.G, 'fuzz_targets', return_value=[('frostline/p', 'FuzzOne')]), \
                mock.patch.object(self.G, 'run', stand_in), \
                mock.patch.dict(os.environ, dict(env, XDG_CACHE_HOME=str(self.tmp)), clear=False):
            for knob in GATE_KNOBS:   # the caller's (a release line, a quieter check) are not the test's; patch.dict puts them back
                if knob not in env:
                    os.environ.pop(knob, None)
            self.quiet(lambda: self.G.check(mode))
        self.gate_said = ''.join(str(c.args[0]) for c in stand_in.say.call_args_list)
        return ran

    def test_lanes_one_after_the_other_run_lint_then_the_race_run_with_go_pins_beside_both(self):
        calls, real = [], self.G.run_lanes

        def spy(lanes, parallel, beside=None):
            calls.append(([lane.__name__ for lane in lanes], parallel, beside and beside.__name__))
            return real(lanes, parallel, beside=beside)
        with mock.patch.object(self.G, 'run_lanes', side_effect=spy):
            ran = self.gate({'FROSTLINE_GO_GATE_PARALLEL': '0', 'FROSTLINE_GO_PINS': '1'})
        self.assertEqual(calls[0], (['lint_lane', 'test_lane'], False, 'side_lane'))
        race = next(i for i, r in enumerate(ran) if r.startswith('go test -race'))
        self.assertLess(max(i for i, r in enumerate(ran) if 'golangci-lint run ./...' in r or 'nilaway' in r), race)
        self.assertTrue(any('go-pins.sh' in r for r in ran))
        with mock.patch.object(self.G, 'run_lanes', side_effect=spy):
            calls.clear()
            self.gate({'FROSTLINE_GO_GATE_PARALLEL': '1'})
        self.assertEqual(calls[0], (['lint_lane', 'side_lane', 'test_lane'], True, None))

    def test_the_lint_lane_lints_only_the_modules_pr_check_names_and_builds_goru_only_for_goru_worker(self):
        for named, linted in (('', ()), ('valtools/labctl', ('valtools/labctl',)), ('stack/tools/goru-worker', ('stack/tools/goru-worker',)),
                              ('stack/tools/goru-worker valtools/abtool', ('stack/tools/goru-worker', 'valtools/abtool'))):
            if not set(linted) <= set(self.G.LINT_MODULES):   # names a module this tree does not list (the public tree)
                continue
            ran = self.gate({'FROSTLINE_GORU_TESTS': '0', 'FROSTLINE_GO_LINT_MODULES': named}, 'lint')
            self.assertEqual(any('goru-source' in r for r in ran), 'goru' in named, named)   # goru's source needs the network
            for module in self.G.LINT_MODULES:
                folder = self.G.ROOT.parent / module
                self.assertEqual(any(r.endswith(f'@{folder}') or f'@{folder} ' in r for r in ran), module in linted, (named, module))
            self.assertTrue(any(r.endswith('golangci-lint run ./...') for r in ran), named)   # canon/go itself always
        with self.assertRaisesRegex(ValueError, 'valtools/nope'):
            self.gate({'FROSTLINE_GO_LINT_MODULES': 'valtools/nope'}, 'lint')

    def test_a_new_goru_source_removes_all_but_the_newest_older_one(self):
        cache = self.tmp / 'cache'
        for age, name in enumerate(('goru-source-old3', 'goru-source-old2', 'goru-source-old1')):
            (cache / name).mkdir(parents=True)
            (cache / name / 'go.mod').write_text('module goru\n')
            os.utime(cache / name, (1000 + age, 1000 + age))
        (cache / '.goru-source-busy').mkdir()   # another check's build in progress

        def build(*args, env):
            Path(env['FROSTLINE_GORU_SOURCE']).mkdir(parents=True)
            (Path(env['FROSTLINE_GORU_SOURCE']) / 'go.mod').write_text('module goru\n')
        with mock.patch.object(self.G, 'run', side_effect=build):
            made = self.G.goru_source(cache, {})
        self.assertEqual(sorted(p.name for p in cache.iterdir()), sorted([made.name, 'goru-source-old1', '.goru-source-busy']))
        os.utime(cache / 'goru-source-old1', (500, 500))
        with mock.patch.object(self.G, 'run', side_effect=AssertionError('rebuilt')):
            self.assertEqual(self.G.goru_source(cache, {}), made)    # a hit builds and removes nothing
        self.assertTrue((cache / 'goru-source-old1').is_dir())

    def test_the_lint_lane_lints_each_go_module_beside_canon_go_in_its_folder_with_the_one_config(self):
        config = self.G.ROOT / '.golangci.yml'
        for mode, canon_go, nilaway in (('lint', True, True), ('all', True, True), ('golangci', True, False), ('modules', False, False)):
            ran = self.gate({'FROSTLINE_GORU_TESTS': '0'}, mode)
            for module in self.G.LINT_MODULES:
                folder = self.G.ROOT.parent / module
                lines = [r for r in ran if (r.endswith(f'@{folder}') or f'@{folder} ' in r) and not r.startswith('go ')]   # (the fuzz step's go commands)
                self.assertEqual(len(lines), 2, (mode, module, ran))
                self.assertIn(f'golangci-lint run -c {config} ', lines[0])   # nilaway after the lint
                path = self.G.module_path(folder)
                self.assertIn(f'/cache/nilaway -include-pkgs={path} -include-errors-in-files=/ ./... @{folder}', lines[1])
            goru = [r for r in ran if '/goru-worker' in r and ('golangci-lint' in r or 'nilaway' in r)]
            self.assertIn('--modules-download-mode=mod', goru[0])
            self.assertTrue(all('-modfile=' in r and '-trimpath' in r for r in goru), goru)   # nilaway resolves goru as the lint does
            self.assertTrue(any(r.startswith('go mod edit -replace=github.com/caffeineduck/goru=/cache/goru-source-x ') for r in ran))
            self.assertEqual(any(r.endswith('golangci-lint run ./...') for r in ran), canon_go, mode)   # canon/go itself
            self.assertEqual(any(r.endswith(f'-include-pkgs=frostline -include-errors-in-files=/ ./... @{self.G.ROOT}') for r in ran),
                             nilaway, mode)
            self.assertEqual(any('go test' in r or 'go vet' in r for r in ran), mode == 'all', mode)

    def test_nilaway_scopes_each_module_to_the_path_its_go_mod_declares(self):
        self.assertEqual(self.G.module_path(self.G.ROOT), 'frostline')
        for text, path in (('module abtool\n', 'abtool'), ('// x\nmodule "frostline/valtools/abtool" // single package\n\ngo 1.25\n',
                                                          'frostline/valtools/abtool')):
            (self.tmp / 'go.mod').write_text(text)
            self.assertEqual(self.G.module_path(self.tmp), path)
            self.assertEqual(self.G.nilaway_args('nilaway', self.tmp)[1], f'-include-pkgs={path}')
        (self.tmp / 'go.mod').write_text('go 1.25\n')
        with self.assertRaisesRegex(ValueError, 'declares no module'):
            self.G.module_path(self.tmp)

    def test_suites_json_lists_the_modules_and_a_listed_module_that_is_missing_fails_the_gate(self):
        suites = self.tmp / 'suites.json'
        workers = ['stack/tools/resident-worker', 'stack/tools/goru-worker']
        suites.write_text('{"public": {"go_lint_modules": %s}}' % str(workers).replace("'", '"'))
        self.assertEqual(self.G.listed_lint_modules(suites), tuple(workers))   # the export's suites.json: the public section alone
        suites.write_text('{"public": {"go_lint_modules": []}, "private": {"go_lint_modules": ["valtools/labctl", "valtools/gone"]}}')
        with self.assertRaisesRegex(SystemExit, 'valtools/gone'):
            self.G.listed_lint_modules(suites)
        self.assertEqual(self.G.LINT_MODULES, self.G.listed_lint_modules())

    def test_every_go_module_in_the_tree_is_linted(self):
        repo = self.G.ROOT.parents[1]
        listed = subprocess.run(['git', 'ls-files', '--', '*go.mod'], cwd=repo, capture_output=True, text=True)
        if listed.returncode:
            self.skipTest('not a git checkout: ' + listed.stderr.strip())
        modules = {str(Path(p).parent) for p in listed.stdout.split() if '/vendor/' not in p}
        # canon/go/tools holds the pinned tools (nilaway), built and not linted
        self.assertEqual(modules - {'canon/go', 'canon/go/tools'}, {os.path.normpath('canon/' + m) for m in self.G.LINT_MODULES})

    goru_output = '--- SKIP: TestContainHelper (0.00s)\n--- PASS: TestRVGORUNoCodeFromString (0.3s)\nPASS\n'

    def test_the_jails_suite_runs_natively_with_a_short_tmpdir_and_never_skips(self):
        ran = []

        def run(*args, env, capture=False, tee=False, events=None):
            if 'build.sh' in str(args[1]) and 'goru' in str(args[1]):
                ran.append((args, env, capture))
                return self.built_worker(args)
            return events(self.all_pass(args)) if events else ''
        with mock.patch.object(self.G, 'run', mock.MagicMock(side_effect=run)), \
                mock.patch.dict(os.environ, {'TMPDIR': '/' + 'x' * 80}):
            self.goru_lane({'FROSTLINE_GORU_TESTS': '1'})
        self.assertEqual(len(ran), 1)
        args, env, capture = ran[0]
        self.assertTrue(str(args[1]).endswith('goru-worker/build.sh'))
        self.assertTrue(capture and env['FROSTLINE_GORU_TEST'] == '1' and 'GOARCH' not in env)
        self.assertLess(len(env['TMPDIR']), 40)

    def goru_lane(self, env):
        """Run the lane's body the way check() does, with a stand-in for every tool."""
        lane = []
        with mock.patch.object(self.G, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(self.G, 'install_nilaway', return_value=Path('/cache/nilaway')), \
                mock.patch.object(self.G, 'run_lanes', side_effect=lambda lanes, parallel, beside=None: lane.extend(lanes + [beside] * bool(beside))), \
                mock.patch.object(self.G, 'fuzz'), \
                mock.patch.dict(os.environ, dict(env, XDG_CACHE_HOME=str(self.tmp)), clear=False):
            self.quiet(lambda: self.G.check('tests'))
            for body in lane:
                body()
        return lane

    def built_worker(self, args):
        """build.sh's stand-in: the worker is where it was asked for"""
        Path(args[2]).write_bytes(b'worker')
        return self.goru_output

    def worker_step(self, env, answer=None, listed='', manager=True):
        """The jail lane alone -> (build.sh's environment or None, the step of the real worker's tests as (args, env) or None, what was said).
        ANSWER: what its `go test -json` says, else every test passes. MANAGER: this user has a systemd of their own, or what asking for it raises.
        self.steps: 'manager', 'build' and 'tests', in the order they came; self.asked: the environment of the question."""
        seen, self.steps, self.asked = {}, [], None

        def run(*args, env, capture=False, tee=False, events=None):
            if args[:2] == ('go', 'list'):
                return listed
            if args[0] == 'systemd-run':
                self.steps.append('manager')
                self.asked = env
                if manager is not True:
                    raise manager
            if 'goru-worker/build.sh' in str(args[1]):
                self.steps.append('build')
                seen['build'] = env
                return self.built_worker(args)
            if events:
                self.steps.append('tests')
                worker = Path(env['FROSTLINE_TEST_GORU'])
                seen['tests'] = list(map(str, args)), env, worker.read_bytes(), Path(f'{worker}.sha256').read_text().split()
                seen['text'] = events(answer(args) if answer else self.all_pass(args))
            return seen.get('text', '')
        stand_in = mock.MagicMock(side_effect=run)
        with mock.patch.object(self.G, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(self.G, 'run', stand_in), mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.tmp)}, clear=False):
            for knob in GATE_KNOBS:
                os.environ.pop(knob, None)
            os.environ.update(env)
            try:
                self.quiet(lambda: self.G.check('jail'))
            finally:
                self.said = ''.join(str(c.args[0]) for c in stand_in.say.call_args_list) + seen.get('text', '')
        return seen.get('build'), seen.get('tests')

    def test_the_real_workers_tests_run_in_the_jail_lane_with_the_worker_it_built(self):
        """until 2026-12-23 they skipped in every check: nothing gave them a worker, and nothing said so"""
        build, (args, env, worker, pin) = self.worker_step({'FROSTLINE_GORU_TESTS': '1'})
        tests = self.G.worker_tests()
        self.assertEqual(build['FROSTLINE_GORU_TEST'], '1')
        self.assertEqual((worker, pin), (b'worker', [hashlib.sha256(b'worker').hexdigest()]))
        self.assertEqual(build['FROSTLINE_GORU_TEST_BINARY'], env['FROSTLINE_TEST_GORU_PROBE'])
        self.assertIn('-race', args)
        self.assertIn('-count=1', env['GOFLAGS'].split())
        self.assertEqual({a for a in args if a.startswith('./')}, {'./' + p.removeprefix('frostline/') for p in tests})
        self.assertEqual(set(args[args.index('-run') + 1][2:-2].split('|')), {name for names in tests.values() for name in names})
        self.assertIn('skips: 0 of ', self.said)

    def test_a_change_that_reaches_a_package_of_theirs_runs_them_without_the_jails_suite(self):
        # (cmd/frostline as it is: a test of its reads the Go tree, so the race run takes the package for every Go change)
        reads = 'hidden_commands_test.go'
        self.assertRegex((self.G.ROOT / 'cmd/frostline' / reads).read_text(), self.G.TREE_READER)
        listed = ''.join(f'{self.G.ROOT / p}\tfrostline/{p}\t{imports}\t{reads}\n' for p, imports in (
            ('wire', ''), ('codemode/run', 'frostline/wire'), ('cli/coderun', ''), ('cmd/frostline', ''), ('other', '')))
        off = {'FROSTLINE_GORU_TESTS': '0'}
        build, (args, _env, _worker, _pin) = self.worker_step({**off, 'FROSTLINE_GO_RACE_DIRS': 'wire'}, listed=listed)
        self.assertEqual((build['FROSTLINE_GORU_TEST'], [a for a in args if a.startswith('./')]), ('0', ['./codemode/run']))
        self.assertEqual(self.worker_step({**off, 'FROSTLINE_GO_RACE_DIRS': 'other'}, listed=listed), (None, None))
        self.assertIn("the real worker's tests not run", self.said)
        for more in ({}, {'FROSTLINE_GO_RACE_DIRS': 'other moved'}):   # every package: a release, or an input of the whole gate changed; a folder that is no package
            _, (args, _env, _worker, _pin) = self.worker_step({**off, **more}, listed=listed)
            self.assertEqual(len([a for a in args if a.startswith('./')]), len(self.G.worker_tests()), more)

    def test_a_machine_without_a_systemd_user_manager_is_told_so_before_anything_is_built(self):
        for why in (subprocess.CalledProcessError(1, 'systemd-run'), FileNotFoundError(2, 'No such file or directory', 'systemd-run')):
            with self.assertRaisesRegex(ValueError, 'need a systemd user manager, .* enable-linger'):
                self.worker_step({'FROSTLINE_GORU_TESTS': '1'}, manager=why)
            self.assertEqual(self.steps, ['manager'], why)
        self.worker_step({'FROSTLINE_GORU_TESTS': '1'})
        self.assertEqual(self.steps, ['manager', 'build', 'tests'])

    def test_the_question_for_a_user_manager_has_the_workers_own_default(self):
        """a bare cron job has no XDG_RUNTIME_DIR, and the worker starts there all the same (userBus in codemode/run/worker_linux.go)"""
        with mock.patch.dict(os.environ):
            os.environ.pop('XDG_RUNTIME_DIR', None)
            self.worker_step({'FROSTLINE_GORU_TESTS': '1'})
            self.assertEqual(self.asked['XDG_RUNTIME_DIR'], f'/run/user/{os.getuid()}')
        self.worker_step({'FROSTLINE_GORU_TESTS': '1', 'XDG_RUNTIME_DIR': '/run/mine'})
        self.assertEqual(self.asked['XDG_RUNTIME_DIR'], '/run/mine')

    def test_one_of_them_that_skips_or_does_not_run_is_red_there(self):
        one = 'TestGoruContainedWorker'
        for words in ('requires a built frostline-goru worker (FROSTLINE_TEST_GORU)', 'Code Mode is disabled on this host'):
            with self.assertRaisesRegex(ValueError, f'must all run here: frostline/codemode/run.{one}: {re.escape(words)}$'):
                self.worker_step({'FROSTLINE_GORU_TESTS': '1'}, lambda args, words=words: self.all_pass(args, **{one: words}))
        with self.assertRaisesRegex(ValueError, f'{one}: it did not run$'):
            self.worker_step({'FROSTLINE_GORU_TESTS': '1'}, lambda args: [line for line in self.all_pass(args) if f'"{one}"' not in line])
        part = {'Package': 'frostline/codemode/run', 'Test': f'{one}/a_part'}
        for words, red in (('requires a pinned frostline-goru worker: no such file', True), ("spends the worker's whole CPU limit", False)):
            rows = [json.dumps({**part, 'Action': 'output', 'Output': f'    a_test.go:9: {words}\n'}), json.dumps({**part, 'Action': 'skip'})]
            with self.assertRaisesRegex(ValueError, 'a_part: requires a pinned') if red else contextlib.nullcontext():
                self.worker_step({'FROSTLINE_GORU_TESTS': '1'}, lambda args, rows=rows: rows + self.all_pass(args))
            self.assertIn(f'skips: 1 of {1 + sum(map(len, self.G.worker_tests().values()))} tests of the real worker did not run: 1 x {words}', self.said)

    def test_the_workers_tests_are_found_through_the_helpers_of_their_package(self):
        self.assertEqual(sum(len(names) for names in self.G.worker_tests().values()), 60)
        folder = self.tmp / 'go/a/b'
        folder.mkdir(parents=True)
        (folder / 'one_test.go').write_text('package b\n\nfunc short() int { return 1 }\n\nfunc TestReads(t *testing.T) {\n\tos.Getenv("FROSTLINE_TEST_GORU")\n}\n\n'
                                            '// FROSTLINE_TEST_GORU is only named here.\nfunc TestNot(t *testing.T) { short() }\n')
        (folder / 'two_test.go').write_text('package b\n\nfunc (h *held) find(t *testing.T) string {\n\treturn os.Getenv("FROSTLINE_TEST_GORU_PROBE")\n}\n\n'
                                            'func mid(t *testing.T) { h.find(t) }\n\nfunc TestThrough(t *testing.T) {\n\tmid(t)\n}\n')
        (folder.parent / 'c_test.go').write_text('package a\n\nfunc TestElsewhere(t *testing.T) { mid(t) }\n')
        self.assertEqual(self.G.worker_tests(self.tmp / 'go'), {'frostline/a/b': ['TestReads', 'TestThrough']})

    def race(self, rows, listing=''):
        """The race run alone, over one package: what it prints when `go test -json` says ROWS and `go list` says LISTING."""
        said = []

        def run(*args, env, capture=False, cwd=None, tee=False, events=None):
            said.append(events(rows) if events else '')
            return said[-1] or listing
        with mock.patch.object(self.G, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(self.G, 'typescript_compiler', return_value=Path('/cache/tsc')), \
                mock.patch.object(self.G, 'race_shards', return_value=[['frostline/codemode/run']]), \
                mock.patch.object(self.G, 'run', mock.MagicMock(side_effect=run)), \
                mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.tmp), 'FROSTLINE_GO_RACE_SHARD': '1/1'}, clear=False):
            for knob in GATE_KNOBS:
                os.environ.pop(knob, None)
            self.quiet(lambda: self.G.check('race'))
        return ''.join(said)

    def test_the_race_run_says_what_skipped_and_is_red_for_a_worker_test_the_jail_lane_does_not_know(self):
        def answer(name, words):
            row = {'Package': 'frostline/codemode/run', 'Test': name}
            return [json.dumps({**row, 'Action': 'output', 'Output': f'    a_test.go:7: {words}\n'}), json.dumps({**row, 'Action': 'skip'}),
                    json.dumps({'Package': 'frostline/codemode/run', 'Action': 'output', 'Output': 'ok  \tfrostline/codemode/run\t1.0s\n'}),
                    json.dumps({'Package': 'frostline/codemode/run', 'Action': 'pass'})]

        race = self.race
        missing = 'requires a built frostline-goru worker (FROSTLINE_TEST_GORU)'
        said = race(answer('TestGoruContainedWorker', missing))   # the jail lane runs that one
        self.assertIn(f'ok  \tfrostline/codemode/run\t1.0s\nGo gate: skips: 1 of 1 tests of the race run did not run: 1 x {missing}\n', said)
        race(answer('TestGoruContainedWorker/a_part', missing))   # and all of its parts
        self.assertIn('did not run: 1 x no room in …, … of …', race(answer('TestNew', 'no room in /tmp/x, 3 of 12')))
        with self.assertRaisesRegex(ValueError, 'frostline/codemode/run.TestNew skipped for want of the Code Mode worker'):
            race(answer('TestNew', missing))

    def test_a_go_test_step_prints_what_go_test_alone_prints(self):
        def row(action, test=None, output=None, package='frostline/a'):
            return json.dumps({'Action': action, 'Package': package} | ({'Test': test} if test else {}) | ({'Output': output} if output else {})) + '\n'
        good = [row('start'), row('run', 'TestA'), row('output', 'TestA', '=== RUN   TestA\n'), row('output', 'TestA', '    a_test.go:1: words\n'),
                row('output', 'TestA', '--- PASS: TestA (0.00s)\n'), row('pass', 'TestA'), row('output', output='PASS\n'),
                row('output', output='ok  \tfrostline/a\t0.1s\n'), row('pass')]
        self.assertEqual(self.G.read_events(good), ('ok  \tfrostline/a\t0.1s\n', {}, {('frostline/a', 'TestA')}))
        none = '?   \tfrostline/b\t[no test files]\n'
        self.assertEqual(self.G.read_events([row('output', output=none, package='frostline/b'), row('skip', package='frostline/b')]), (none, {}, set()))
        # a race report is booked to a test that passed; the package failed, so it shows
        bad = [row('output', 'TestA', '=== RUN   TestA\n'), row('output', 'TestA', 'WARNING: DATA RACE\n'), row('output', 'TestA', '--- PASS: TestA (0.00s)\n'),
               row('pass', 'TestA'), row('output', 'TestB', '--- FAIL: TestB (0.00s)\n'), row('fail', 'TestB'), row('output', output='FAIL\tfrostline/a\t0.1s\n'), row('fail')]
        self.assertEqual(self.G.read_events(bad)[0], 'WARNING: DATA RACE\n--- FAIL: TestB (0.00s)\nFAIL\tfrostline/a\t0.1s\n')
        # what does not build, words that are no event, and a test that never ended
        self.assertEqual(self.G.read_events(['go: no such tool\n', json.dumps({'ImportPath': 'a', 'Action': 'build-output', 'Output': 'a.go:1: x\n'}),
                                             row('output', 'TestC', 'panic: words\n')]), ('go: no such tool\na.go:1: x\npanic: words\n', {}, set()))
        # the step itself: -json is asked for, the line printed is the one a person runs
        fake = self.tmp / 'go'
        fake.write_text('#!/bin/sh\nfor row in "$@"; do echo "{\\"Action\\":\\"output\\",\\"Package\\":\\"p\\",\\"Output\\":\\"$row \\"}"; done\n')
        fake.chmod(0o755)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            text = self.G.Steps()(str(fake), 'test', './a', env=dict(os.environ), tee=True, events=lambda lines: self.G.read_events(lines)[0])
        self.assertEqual(text, 'test -json ./a ')
        self.assertTrue(out.getvalue().startswith(f'Go gate: {fake} test ./a\n'), out.getvalue())
        fake.write_text(fake.read_text() + 'exit 1\n')
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
            self.G.Steps()(str(fake), 'test', './a', env=dict(os.environ), tee=True, events=lambda lines: self.G.read_events(lines)[0])

    def test_a_skipped_test_or_a_missing_corpus_fails_the_jails_suite(self):
        for output, want in (('--- SKIP: TestLandlockAloneDeniesFilesTCPAndPtrace (0.00s)\n--- PASS: TestRVGORUX (1s)\n',
                              'skipped TestLandlockAloneDeniesFilesTCPAndPtrace'),
                             ('--- PASS: TestSomethingElse (1s)\n', 'hostile-script corpus')):
            with mock.patch.object(self.G, 'run', mock.MagicMock(return_value=output)), \
                    self.assertRaisesRegex(ValueError, want):
                self.goru_lane({'FROSTLINE_GORU_TESTS': '1'})

    def test_an_explicit_0_leaves_the_jails_suite_out_and_nothing_else_does(self):
        for value, runs in (('0', False), ('1', True), ('', True)):
            self.assertEqual(self.worker_step({'FROSTLINE_GORU_TESTS': value})[0]['FROSTLINE_GORU_TEST'], '1' if runs else '0', value)
            self.assertEqual('goru suite not run' in self.said, not runs, value)

    def test_the_no_race_tests_run_beside_lint_only_where_the_memory_holds_both(self):
        # 12-15 lab-check2: under a 3.0 GB MemoryMax, nilaway and the no-race `go test -p=8` at once were OOM-killed (2 of 2).
        # With less than PARALLEL_NEEDS they run in the test lane, after lint and before vet and the race run; go-pins stays beside.
        ran = self.gate({'FROSTLINE_GO_GATE_PARALLEL': '0', 'FROSTLINE_GO_PINS': '1'}, room=self.G.PARALLEL_NEEDS - 1)
        at = [next(i for i, r in enumerate(ran) if want(r)) for want in (
            lambda r: 'nilaway' in r, lambda r: r.startswith('go test -shuffle=on'), lambda r: r.startswith('go vet'),
            lambda r: r.startswith('go test -race'))]
        self.assertEqual(at, sorted(at), ran)
        self.assertTrue(any('go-pins.sh' in r for r in ran))
        self.assertIn('go-pins (4.5 GiB of memory holds no tests beside lint) beside lint', self.gate_said)
        for room in (self.G.PARALLEL_NEEDS, None):   # enough, or a box that cannot say: beside lint, as before
            ran = self.gate({'FROSTLINE_GO_GATE_PARALLEL': '0', 'FROSTLINE_GO_PINS': '1'}, room=room)
            self.assertEqual(sum(r.startswith('go test -shuffle=on') for r in ran), 1, room)
            self.assertIn('go-pins and the no-race tests beside lint', self.gate_said, room)

    def test_the_jails_suite_needs_a_folder_with_a_short_path(self):
        with mock.patch.dict(os.environ, {'TMPDIR': '/' + 'x' * 80}), mock.patch.object(os, 'access', return_value=False), \
                self.assertRaisesRegex(ValueError, 'short path'):
            self.G.short_tmpdir()

    def test_every_step_of_the_gate_runs_with_the_lanes_at_once_or_not(self):
        for parallel in ('0', '1'):
            ran = '\n'.join(self.gate({'FROSTLINE_GO_GATE_PARALLEL': parallel}))
            for want in ('golangci-lint run ./...', 'nilaway -include-pkgs=frostline -include-errors-in-files=/ ./...', 'go-pins.sh', 'go vet ./...',
                         'go test -race -shuffle=on ' + ' '.join(self.G.test_processes({})) + ' -skip ' + self.G.norace_pattern(self.G.NORACE_TESTS)
                         + ' ./...', 'go test -run=^$ -fuzz=^FuzzOne$ -fuzztime=50000x -parallel=2 frostline/p'):
                self.assertIn(want, ran, (parallel, want))

    def test_a_change_runs_the_norace_set_without_the_detector_and_a_release_runs_it_there_and_everything_under_it(self):
        pattern = self.G.norace_pattern(self.G.NORACE_TESTS)
        packages = ' '.join(sorted({'./' + p for p, _ in self.G.NORACE_TESTS.values()}))
        change = self.gate({}, 'tests')
        self.assertIn(f'go test -shuffle=on {" ".join(self.G.test_processes({}))} -run {pattern} {packages}', change)
        # the no-race run is the side lane's, after go-pins (beside the race run, not after it: its tests take one CPU each)
        self.assertLess(next(i for i, r in enumerate(change) if 'go-pins.sh' in r),
                        next(i for i, r in enumerate(change) if r.startswith('go test -shuffle=on')))
        # a release (and the post-merge check) runs the set without the detector too: there the parity floor scrubs all its lines,
        # and under it only the first few thousand (12-15: all of them took 263 to 600 s on a loaded lab, past go test's 10 minutes)
        for release in ('1', 'alpha-4.38.35'):
            ran = self.gate({'FROSTLINE_KIT_RELEASE': release}, 'tests')
            self.assertIn('go test -race -shuffle=on ' + ' '.join(self.G.test_processes({})) + ' ./...', ran)
            self.assertIn(f'go test -shuffle=on {" ".join(self.G.test_processes({}))} -run {pattern} {packages}', ran)
            self.assertFalse([r for r in ran if ' -skip ' in r], ran)

    def race_run(self, listed, output, env=None):
        """The race run's command and what the cache holds after it, with `go list` answering `listed` (import paths, one a line;
        each package's folder is under the gate's ROOT) and the race run `output`."""
        ran = []
        listed = ''.join(f'{self.G.ROOT / p.removeprefix("frostline/")}\t{p}\t\t\n' for p in listed.split())

        def run(*args, env, capture=False, cwd=None, tee=False, events=None):
            ran.append((list(map(str, args)), tee))
            if args[:2] == ('go', 'list'):
                return listed
            if events and args[:3] != ('go', 'test', '-race'):
                return events(self.all_pass(args))
            return output if args[:3] == ('go', 'test', '-race') else self.built_worker(args) if 'goru-worker/build.sh' in str(args[1:2]) else ''
        stand_in = mock.MagicMock(side_effect=run)
        with mock.patch.object(self.G, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(self.G, 'install_nilaway', return_value=Path('/cache/nilaway')), \
                mock.patch.object(self.G, 'goru_source', return_value=Path('/cache/goru-source-x')), \
                mock.patch.object(self.G, 'run', stand_in), mock.patch.object(self.G, 'fuzz'), \
                mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.tmp), 'FROSTLINE_GO_GATE_PARALLEL': '0'}, clear=False):
            for knob in GATE_KNOBS:
                if knob != 'FROSTLINE_GO_GATE_PARALLEL':
                    os.environ.pop(knob, None)
            os.environ.update(env or {})
            self.quiet(lambda: self.G.check('tests'))
        self.said = ''.join(str(c.args[0]) for c in stand_in.say.call_args_list)
        race = next((args, tee) for args, tee in ran if args[:3] == ['go', 'test', '-race'])
        cache = self.tmp / 'frostline-go-gate/race-seconds.json'
        return race, ran, (cache.read_text() if cache.exists() else None)

    def test_the_race_run_starts_the_packages_that_took_longest_last_time_first(self):
        out = ('ok  \tfrostline/a\t2.0s\n?   \tfrostline/empty\t[no test files]\n'
               'ok  \tfrostline/cmd/core\t90.5s\nFAIL\tfrostline/b\t10.0s\n')
        # first run on a box: no times yet, so ./... in go's own order; the run's own lines are kept
        (args, tee), ran, kept = self.race_run('', out)
        self.assertEqual(args[-1], './...')
        self.assertTrue(tee)
        self.assertEqual(json.loads(kept), {'frostline/a': 2.0, 'frostline/cmd/core': 90.5, 'frostline/b': 10.0})
        # next run: longest first, a package never timed (new, or without tests) before all of them; times move to the mean
        listed = 'frostline/a\nfrostline/b\nfrostline/cmd/core\nfrostline/empty\nfrostline/new\n'
        (args, _), _, kept = self.race_run(listed, 'ok  \tfrostline/a\t4.0s\n')
        self.assertEqual(args[-5:], ['frostline/empty', 'frostline/new', 'frostline/cmd/core', 'frostline/b', 'frostline/a'])
        self.assertEqual(json.loads(kept)['frostline/a'], 3.0)
        self.assertEqual(json.loads(kept)['frostline/cmd/core'], 90.5)

    def test_a_change_races_the_packages_it_names_and_says_which_and_why(self):
        listed = 'frostline/a frostline/b frostline/c'
        (args, _), _, _ = self.race_run(listed, '', {'FROSTLINE_GO_RACE_DIRS': 'b:tests', 'FROSTLINE_GO_RACE_WHY': 'changed+importers'})
        self.assertEqual(args[-1], 'frostline/b')
        self.assertIn('Go gate: race: 1/3 packages (changed+importers: b:tests): frostline/b', self.said)
        for env, why in (({}, 'no selection'), ({'FROSTLINE_GO_RACE_WHY': 'canon/go/go.mod is not Go source of a package'},
                                                 'canon/go/go.mod is not Go source of a package'),
                         ({'FROSTLINE_GO_RACE_DIRS': 'gone'}, 'a named folder is no package')):
            with self.subTest(env=env):
                (args, _), _, _ = self.race_run(listed, '', env)
                self.assertEqual(args[-1], './...')
                self.assertIn(f'Go gate: race: full, 3 packages ({why})', self.said)

    def test_a_race_run_that_prints_no_times_or_an_unreadable_cache_changes_nothing(self):
        cache = self.tmp / 'frostline-go-gate'
        cache.mkdir()
        (cache / 'race-seconds.json').write_text('{not json')
        (args, _), ran, _kept = self.race_run('frostline/a\n', '')
        self.assertEqual(args[-1], './...')
        self.assertEqual((cache / 'race-seconds.json').read_text(), '{not json')
        self.assertEqual(sorted(p.name for p in cache.iterdir() if 'race-seconds' in p.name), ['race-seconds.json'])

    def fake_lint(self):
        lint = self.tmp / 'bin' / 'golangci-lint'
        lint.parent.mkdir(exist_ok=True)
        lint.write_text('#!/bin/sh\necho "lint ran with: $*"\n')
        lint.chmod(0o755)
        lock = self.tmp / 'lockdir'
        lock.mkdir(exist_ok=True)
        return lint, dict(os.environ, TMPDIR=str(lock)), lock / 'golangci-lint.lock'

    def test_a_lint_step_waits_for_another_runs_golangci_lock_then_lints(self):
        # golangci-lint alone exits 3 at once when another run holds $TMPDIR/golangci-lint.lock (12-14)
        self.G.ROOT = self.tmp
        lint, env, path = self.fake_lint()
        other = open(path, 'a')
        fcntl.flock(other, fcntl.LOCK_EX)
        threading.Timer(1.5, other.close).start()      # the other run ends
        out = io.StringIO()
        with mock.patch.object(self.G, 'LOCK_POLL_S', 0.1), contextlib.redirect_stdout(out):
            got = self.G.Steps(buffered=True)(lint, 'run', './...', env=env)
        self.assertEqual(got, 'lint ran with: run --allow-parallel-runners ./...\n')
        self.assertIn(f'Go gate: another golangci-lint run on this box holds {path}; waiting for it (0 s of at most 1200 s)', out.getvalue())
        with open(path, 'a') as again:                  # released when the step ended
            fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_lint_step_gives_up_after_its_bound_and_says_why(self):
        self.G.ROOT = self.tmp
        lint, env, path = self.fake_lint()
        other = open(path, 'a')
        self.addCleanup(other.close)
        fcntl.flock(other, fcntl.LOCK_EX)
        steps, out = self.G.Steps(), io.StringIO()
        with mock.patch.object(self.G, 'LOCK_POLL_S', 0.1), mock.patch.object(self.G, 'GOLANGCI_LOCK_WAIT_S', 1), \
                contextlib.redirect_stdout(out), self.assertRaises(subprocess.CalledProcessError) as raised:
            steps(lint, 'run', './...', env=env)
        self.assertEqual(raised.exception.returncode, 3)
        self.assertRegex(out.getvalue(), rf'Go gate: FAIL \d+s: {re.escape(str(lint))} run \./\.\.\.: another golangci-lint run on this '
                                         rf'box held {re.escape(str(path))} for 1 s; run the check again when it is done')
        self.assertNotIn('lint ran', out.getvalue())
        self.assertTrue(steps.failed.is_set())

    def test_a_teed_step_prints_its_output_in_one_block_and_returns_it(self):
        self.G.ROOT = self.tmp
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = self.G.run(sys.executable, '-c', 'print("ok  \\tfrostline/a\\t1.0s")', env=dict(os.environ), tee=True)
        self.assertEqual(got, 'ok  \tfrostline/a\t1.0s\n')
        self.assertIn('ok  \tfrostline/a\t1.0s\nGo gate: done', out.getvalue())

    def test_a_norace_test_must_check_its_goroutines_first_and_not_be_parallel(self):
        name, (package, _why) = next(iter(self.G.NORACE_TESTS.items()))
        folder = self.tmp / 'go' / package
        folder.mkdir(parents=True)
        for body, ok in (('\tdomaintest.NoneStarted(t)\n\tx()\n', True), ('\tx()\n', False),
                         ('\tx()\n\tdomaintest.NoneStarted(t)\n', False), ('\tdomaintest.NoneStarted(t)\n\tt.Parallel()\n', False)):
            (folder / 'a_test.go').write_text(f'package p\n\nfunc {name}(t *testing.T) {{\n{body}}}\n\nfunc TestOther(t *testing.T) {{\n\tt.Parallel()\n}}\n')
            with mock.patch.dict(self.G.NORACE_TESTS, {name: (package, 'why')}, clear=True):
                if ok:
                    self.assertEqual(list(self.G.norace_tests({}, self.tmp / 'go')), [name])
                    self.assertEqual(list(self.G.norace_tests({'FROSTLINE_KIT_RELEASE': 'alpha-4.38.35'}, self.tmp / 'go')), [name])
                else:
                    with self.assertRaisesRegex(ValueError, 'NoneStarted'):
                        self.G.norace_tests({}, self.tmp / 'go')
        (folder / 'a_test.go').write_text('package p\n')
        with mock.patch.dict(self.G.NORACE_TESTS, {name: (package, 'why')}, clear=True), self.assertRaisesRegex(ValueError, 'not one test'):
            self.G.norace_tests({}, self.tmp / 'go')
        # the same name in a second package: the race run would skip it there too, and nothing would run it
        (folder / 'a_test.go').write_text(f'package p\n\nfunc {name}(t *testing.T) {{\n\tdomaintest.NoneStarted(t)\n}}\n')
        other = self.tmp / 'go' / 'other'
        other.mkdir()
        (other / 'b_test.go').write_text(f'package other\n\nfunc {name}(t *testing.T) {{\n}}\n')
        with mock.patch.dict(self.G.NORACE_TESTS, {name: (package, 'why')}, clear=True), \
                self.assertRaisesRegex(ValueError, 'more than one package'):
            self.G.norace_tests({}, self.tmp / 'go')

    def test_ruling_files_are_compiled_by_vet_in_every_package_that_holds_one_and_never_run(self):
        for packages in (['./adapters/x', './cli/y'], []):
            with mock.patch.object(self.G, 'ruling_packages', return_value=packages):
                ran = self.gate({}, 'tests')
            vets = [r for r in ran if r.startswith('go vet -tags rootruling')]
            self.assertEqual(vets, ['go vet -tags rootruling ' + ' '.join(packages)] if packages else [], ran)
            self.assertFalse([r for r in ran if 'rootruling' in r and ' test ' in r], ran)

    def test_a_new_ruling_file_is_found_by_its_build_line_and_a_vendored_or_untagged_one_is_not(self):
        with tempfile.TemporaryDirectory(prefix='rulings-') as tmp:
            root = Path(tmp)
            for name, head in (('a/x_test.go', '//go:build linux && rootruling\n\npackage a\n'),
                               ('b/y_test.go', '//go:build linux\n\npackage b\n// rootruling is a word here\n'),
                               ('vendor/z/z_test.go', '//go:build rootruling\n\npackage z\n'),
                               ('c/d/w_test.go', '// the rootruling tests\n//go:build rootruling\n\npackage d\n')):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(head)
            with mock.patch.object(self.G, 'ROOT', root):
                self.assertEqual(self.G.ruling_packages(), ['./a', './c/d'])

    def test_a_release_builds_the_pins_with_an_empty_second_cache_and_every_other_check_with_a_kept_one(self):
        cache = Path('/c/frostline-go-gate')
        for release, kept in (('', True), ('1', True), ('alpha-4.38.38', False)):
            with self.subTest(release=release):
                env = self.G.pins_env({'FROSTLINE_KIT_RELEASE': release, 'FROSTLINE_GO_PINS_CACHE': '/elsewhere', 'X': 'y'}, cache)
                self.assertEqual(env.get('FROSTLINE_GO_PINS_CACHE'), str(cache / 'pins-gocache') if kept else None)
                self.assertEqual(env['X'], 'y')
        seen = []
        real = self.G.pins_env
        with mock.patch.object(self.G, 'pins_env', side_effect=lambda env, cache: seen.append(cache) or real(env, cache)):
            ran = self.gate({'FROSTLINE_GO_PINS': '1'}, 'tests')
        self.assertTrue(any('go-pins.sh' in r for r in ran))
        self.assertEqual(seen, [self.tmp / 'frostline-go-gate'])

    def test_only_an_explicit_0_leaves_the_pins_out(self):
        for value, runs in (('0', False), ('1', True), ('', True)):
            ran = self.gate({'FROSTLINE_GO_PINS': value}, 'tests')
            self.assertEqual(any('go-pins.sh' in r for r in ran), runs, value)

    def fuzz(self, listed, host='linux-arm64', **how):
        """-> (the folders fuzz() lists, the targets it fuzzes as (folder, package, name, the rest)). LISTED(folder): the test files go names
        there; None as a folder is canon/go."""
        asked, ran = [], []

        def run(*args, env, capture=False, cwd=None):
            if capture:
                asked.append(cwd)
                return ''.join(f'{f.parent}\t{f.parent.name}\t\t{f.name}\n' for f in listed(cwd or self.G.ROOT))
            ran.append((cwd, args[-1], args[3], args[4:-1]))
            return ''
        with mock.patch.object(self.G, 'run', mock.MagicMock(side_effect=run)), mock.patch.object(self.G, 'host_name', return_value=host):
            self.quiet(lambda: self.G.fuzz({}, 1234, **how))
        return asked, ran

    def test_every_fuzz_target_of_every_module_runs_its_full_count_one_at_a_time_or_several(self):
        root, beside = self.tmp / 'canon/go', self.tmp / 'canon/beside'
        for folder, names in ((root / 'p0', 'A'), (root / 'p1', 'BC'), (beside, 'D'), (self.tmp / 'canon/none', '')):
            folder.mkdir(parents=True)
            (folder / 'a_test.go').write_text('package p\n' + ''.join(f'\nfunc Fuzz{n}(f *testing.F) {{\n}}\n' for n in names))
        how = ('-fuzztime=1234x', '-parallel=2')
        with mock.patch.object(self.G, 'ROOT', root), mock.patch.object(self.G, 'LINT_MODULES', ('none', 'beside')):
            for at_once in (1, 2, 8):
                asked, ran = self.fuzz(lambda folder: sorted(folder.rglob('*_test.go')), at_once=at_once)
                self.assertEqual(asked, [beside, None])   # a module without a target is not asked: goru-worker's needs modules it has no vendor/ for
                self.assertEqual(sorted(ran, key=lambda r: r[2]), [(None, 'p0', '-fuzz=^FuzzA$', how), (None, 'p1', '-fuzz=^FuzzB$', how),
                                                                   (None, 'p1', '-fuzz=^FuzzC$', how), (beside, 'beside', '-fuzz=^FuzzD$', how)], at_once)
            self.assertEqual(self.fuzz(lambda folder: sorted(folder.rglob('*_test.go')), 'darwin-arm64')[0], [None])   # the resident worker compiles on Linux only
            for silent in (root, beside):
                with self.assertRaisesRegex(ValueError, f'^no fuzz target found in {re.escape(str(silent))}: '):
                    self.fuzz(lambda folder, silent=silent: [] if folder == silent else sorted(folder.rglob('*_test.go')))

    def test_every_fuzz_target_in_the_tree_is_fuzzed(self):
        """the resident worker's, in a module of its own, never was until 2026-12-23: the step listed canon/go alone"""
        repo = self.G.ROOT.parents[1]
        files = subprocess.run(['git', 'ls-files', '--', '*_test.go'], cwd=repo, capture_output=True, text=True)
        if files.returncode:
            self.skipTest('not a git checkout: ' + files.stderr.strip())
        tests = [repo / p for p in files.stdout.splitlines() if '/vendor/' not in p and (repo / p).is_file()]
        written = {(f.parent, name) for f in tests for name in re.findall(r'^[ \t]*func\s+(Fuzz(?![a-z])\w*)\s*\(', f.read_text(), re.M)}
        self.assertIn((repo / 'canon/stack/tools/resident-worker', 'FuzzRidLogInterleavings'), written)
        module = {folder: next(p for p in (folder, *folder.parents) if (p / 'go.mod').is_file()) for folder in {f.parent for f in tests}}
        _, ran = self.fuzz(lambda folder: [f for f in tests if module[f.parent] == folder])
        names = [name.removeprefix('-fuzz=^').removesuffix('$') for _, _, name, _ in ran]
        self.assertEqual(sorted(names), sorted(name for _, name in written))

    def test_the_fuzz_targets_are_read_from_the_source_and_the_race_run_is_red_for_one_that_is_not_seen(self):
        """until 2026-12-23 `go test -list` built all 139 test binaries for these names, 32 to 34 s"""
        (self.tmp / 'a_test.go').write_text('package a\n\nfunc FuzzA(f *testing.F) {\n}\n\nfunc Fuzz(f *testing.F) {\n}\n\n// func FuzzNo(f *testing.F) {\nfunc fuzzHelp(f *testing.F) {\n}\n\n'
                                            'func Fuzzy(f *testing.F) {\n}\n\nfunc Fuzz_b(\n\tf *testing.F) {\n}\n')
        (self.tmp / 'b_test.go').write_text('package a_test\n\nimport tt "testing"\n\nfunc FuzzB(ff *tt.F) {\n}\n')
        listing = f'{self.tmp}\tfrostline/a\tos\ta_test.go b_test.go\n{self.tmp}/none\tfrostline/none\t\t \n'
        self.assertEqual(self.G.fuzz_targets(listing), [('frostline/a', 'FuzzA'), ('frostline/a', 'Fuzz'), ('frostline/a', 'FuzzB')])
        rows = [json.dumps({'Action': 'pass', 'Package': 'frostline/a', 'Test': name}) for name in ('TestA', 'FuzzA', 'FuzzA/seed#0', 'Fuzz', 'FuzzB')]
        self.race(rows, listing)
        with self.assertRaisesRegex(ValueError, r'^frostline/a\.Fuzz_b: a fuzz target that the fuzz step does not see'):
            self.race([*rows, json.dumps({'Action': 'pass', 'Package': 'frostline/a', 'Test': 'Fuzz_b'})], listing)

    def test_only_a_named_release_fuzzes_at_the_release_count_and_the_targets_share_the_race_runs_cpus(self):
        for env, mode, want in (({}, 'all', 'pr'), ({'FROSTLINE_KIT_RELEASE': '1'}, 'all', 'pr'),
                                ({'FROSTLINE_KIT_RELEASE': 'alpha-4.38.35'}, 'all', 'release'),
                                ({'FROSTLINE_KIT_RELEASE': '1'}, 'fuzz', 'nightly'), ({}, 'fuzz', 'nightly')):
            self.assertEqual(self.G.fuzz_budget(env, mode), want, (env, mode))
        for p, want in (('1', 1), ('2', 1), ('5', 2), ('8', 4)):
            self.assertEqual(self.G.fuzz_at_once({'FROSTLINE_GO_TEST_P': p}), want, p)

    def test_the_fast_lint_takes_each_package_of_this_module_alone_and_a_module_beside_it_whole(self):
        ran, modules = [], []
        paths = ['canon/go/a/b/x_test.go', 'canon/go/a/b/y.go', 'canon/go/c/z.go', 'canon/go/c/testdata/case.go', 'canon/go/vendor/v/v.go',
                 'canon/stack/tools/resident-worker/main.go', 'canon/stack/tools/goru-worker/w_test.go', 'canon/go/README.md']
        with mock.patch.object(self.G, 'run', side_effect=lambda *a, **k: ran.append(a)), \
                mock.patch.object(self.G, 'lint_modules', side_effect=lambda lint, cache, host, env: modules.append(env['FROSTLINE_GO_LINT_MODULES'])):
            self.G.lint_packages(paths, Path('/lint'), Path('/cache'), 'linux-arm64', {})
        self.assertEqual(ran, [(Path('/lint'), 'run', './a/b', './c')])
        self.assertEqual(modules, ['stack/tools/goru-worker stack/tools/resident-worker'])
        ran.clear(), modules.clear()
        with mock.patch.object(self.G, 'run', side_effect=lambda *a, **k: ran.append(a)), mock.patch.object(self.G, 'lint_modules'):
            self.G.lint_packages(['canon/docs/x.md'], Path('/lint'), Path('/cache'), 'linux-arm64', {})
        self.assertEqual(ran, [])

    def test_nilaway_is_built_once_for_one_module_graph_and_again_when_it_changes(self):
        root, cache = self.tmp / 'go', self.tmp / 'cache'
        (root / 'tools').mkdir(parents=True), cache.mkdir()
        (root / 'tools/go.mod').write_text('module t\n'), (root / 'tools/go.sum').write_text('a h1:1\n')
        builds = []

        def run(*args, env, capture=False, tee=False):
            builds.append(env['GOFLAGS'])
            Path(env['GOBIN']).mkdir()
            (Path(env['GOBIN']) / 'nilaway').write_text('binary %d' % len(builds))
        with mock.patch.object(self.G, 'ROOT', root), mock.patch.object(self.G, 'run', mock.MagicMock(side_effect=run)):
            first = self.G.install_nilaway(cache, 'linux-arm64', {})
            self.assertEqual(self.G.install_nilaway(cache, 'linux-arm64', {}), first)
            self.assertEqual((builds, first.read_text()), (['-mod=readonly'], 'binary 1'))
            (root / 'tools/go.sum').write_text('a h1:2\n')
            second = self.G.install_nilaway(cache, 'linux-arm64', {})
            self.assertNotEqual(second, first)
            self.assertNotEqual(self.G.install_nilaway(cache, 'linux-amd64', {}), second)
        self.assertEqual(len(builds), 3)
        self.assertEqual(sorted(p.name.startswith('nilaway-') for p in cache.iterdir()), [True] * 3)   # no partial builds left


@unittest.skipUnless(GATE.is_file(), 'the Go tree is not in this export')
class RaceSelection(unittest.TestCase):
    """check.race_packages over a small module: the reverse of `go list -deps` at any depth, tests' imports included."""

    def setUp(self):
        self.G = load('frostline_go_check_race_selection', GATE)
        scratch = tempfile.TemporaryDirectory(prefix='race-select-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        # m/a <- m/b (non-test) <- m/c (only from its tests); m/d reads the tree; m/e starts python3; m/f stands alone
        self.packages = {'a': ('', {}), 'b': ('m/a', {}), 'c': ('', {'c_test.go': 'import "m/b"'}),
                         'd': ('', {'d_test.go': 'import "go/parser"'}), 'e': ('', {'e_test.go': 'exec.Command("python3")'}),
                         'f': ('', {'f_test.go': 'filepath.Join("..", "..", "stack")'}), 'g': ('', {})}
        lines = []
        for name, (imports, tests) in self.packages.items():
            (self.root / name).mkdir()
            for file, text in tests.items():
                (self.root / name / file).write_text(text)
            test_imports = 'm/b' if name == 'c' else ''
            lines.append(f'{self.root / name}\tm/{name}\t{imports} {test_imports}\t{" ".join(tests)}')
        self.listing = '\n'.join(lines) + '\n'

    def chosen(self, named):
        return self.G.race_packages(named, self.listing, root=self.root)

    def test_importers_at_any_depth_and_the_tree_readers(self):
        self.assertEqual(self.chosen('a'), ['m/a', 'm/b', 'm/c', 'm/d'])
        self.assertEqual(self.chosen('b'), ['m/b', 'm/c', 'm/d'])
        self.assertEqual(self.chosen('g'), ['m/d', 'm/g'])

    def test_a_change_to_tests_alone_takes_no_importers(self):
        self.assertEqual(self.chosen('a:tests'), ['m/a', 'm/d'])

    def test_outside_adds_the_packages_whose_tests_read_outside_or_start_python(self):
        self.assertEqual(self.chosen('g outside'), ['m/d', 'm/e', 'm/f', 'm/g'])

    def test_no_selection_or_a_folder_that_is_no_package_means_all(self):
        self.assertIsNone(self.chosen(''))
        self.assertIsNone(self.chosen('a gone'))


class OneBuildForAllCheckouts(unittest.TestCase):
    """The same commit in two folders is compiled once. Without -trimpath Go puts the folder into the key of every package (MEASURED 2026-12-23: the
    second folder cost 123 CPU s and 492 MB, with it 1 s and 1 MB), and a machine with 80 worktrees kept 5 GB more an hour."""

    def test_the_gates_environment_gives_two_folders_one_build(self):
        gate = load('frostline_go_check_one_build', GATE)
        kept = []
        with tempfile.TemporaryDirectory(prefix='one-build-') as scratch:
            env = dict(gate.go_env(gate.toolchain(gate.cache_dir(os.environ))), GOCACHE=f'{scratch}/cache')
            for name in ('one', 'two'):
                folder = Path(scratch, name)
                (folder / 'low').mkdir(parents=True)
                (folder / 'go.mod').write_text('module frostline\n\ngo 1.25\n')
                (folder / 'low/low.go').write_text('package low\n\nfunc Low() int { return 1 }\n')
                (folder / 'top.go').write_text('package top\n\nimport "frostline/low"\n\nfunc Top() int { return low.Low() }\n')
                done = subprocess.run(['go', 'list', '-export', '-f', '{{.Export}}', './...'], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=300)
                self.assertEqual(done.returncode, 0, done.stderr)
                kept.append(done.stdout.split())
                for file in kept[-1]:
                    self.assertNotIn(str(folder).encode(), Path(file).read_bytes())
        self.assertEqual((len(kept[0]), kept[0]), (2, kept[1]))

    def test_no_test_is_answered_from_gos_cache(self):
        """with one build for all folders the test program is the same in each, so Go would say `ok (cached)` for a tree or a jail nobody tried"""
        gate = load('frostline_go_check_no_cached_answer', GATE)
        self.assertLess({'-trimpath', '-count=1'}, set(gate.go_env(Path('/go/bin'))['GOFLAGS'].split()))
        script = (CI.parent / 'stack/tools/goru-worker/build.sh').read_text()
        runs = [line.split() for line in script.splitlines() if re.search(r'\bgo test\b', line) and not line.lstrip().startswith('#')]
        self.assertEqual(len(runs), 2)
        for line in runs:
            self.assertIn('-trimpath', line)
            self.assertTrue('-count=1' in line or '-c' in line, line)


class Planted(unittest.TestCase):
    """nilaway itself (the gate's own build, from canon/ci/test_tools.py) over a module with each checked module's path, a nil
    dereference planted in its root package and one in a package below: the step fails and names both. A slash after the path
    (`-include-pkgs=frostline/valtools/abtool/`) checked no package of a single-package module and the plant passed (2026-12-08)."""
    PLANT = 'package {name}\n\n// Planted reads through a nil pointer.\nfunc Planted() int {{\n\tvar p *int\n\treturn *p\n}}\n'

    def nilaway(self, args, tree):
        env = dict(os.environ, GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOFLAGS='-mod=mod', CGO_ENABLED='0',
                   GOMEMLIMIT='1800MiB')
        return subprocess.run(args, cwd=tree, env=env, capture_output=True, text=True, errors='replace', timeout=600)

    def test_a_nil_dereference_planted_in_each_checked_module_fails_its_step(self):
        gate = load('frostline_go_check_planted', GATE)
        nilaway = os.environ.get('FROSTLINE_TEST_NILAWAY')
        if not nilaway:
            self.skipTest('no nilaway: pr_check provides it (canon/ci/test_tools.py); run python3 canon/ci/pr_check.py --suite canon/ci')
        for module in ('go',) + gate.LINT_MODULES:
            path = gate.module_path(gate.ROOT.parent / module)
            with self.subTest(module=module, path=path), tempfile.TemporaryDirectory(prefix='planted-') as scratch:
                tree = Path(scratch).resolve()   # nilaway names files by their real path
                (tree / 'go.mod').write_text(f'module {path}\n\ngo 1.25\n')
                (tree / 'planted.go').write_text(self.PLANT.format(name='planted'))
                (tree / 'below').mkdir()
                (tree / 'below/planted.go').write_text(self.PLANT.format(name='below'))
                args = gate.nilaway_args(nilaway, tree)
                caught = self.nilaway(args, tree)
                self.assertNotEqual(caught.returncode, 0, caught.stdout + caught.stderr)
                said = caught.stdout + caught.stderr
                self.assertIn(f'{tree}/planted.go:6', said)
                self.assertIn(f'{tree}/below/planted.go:6', said)
                # the trap the step must not fall into: with a slash after the path the root package goes unchecked
                trap = self.nilaway([a + '/' if a == f'-include-pkgs={path}' else a for a in args], tree)
                self.assertNotIn(f'{tree}/planted.go:6', trap.stdout + trap.stderr)


if __name__ == '__main__':
    unittest.main()
