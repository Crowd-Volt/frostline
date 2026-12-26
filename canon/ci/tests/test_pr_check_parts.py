"""The parts a pull request's check is cut into (pr_check.py PARTS, one job each in .github/workflows/pr-check.yml).

What must hold: between them the parts run every step, every Go package and every Python test file that the whole check runs, each once;
a package or a file nobody has timed is dealt like any other; and the last job passes only when every part is there and passed."""
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]
REPO = CI.parents[1]
WORKFLOW = REPO / '.github/workflows/pr-check.yml'
KNOBS = ('FROSTLINE_GO_PINS', 'FROSTLINE_GORU_TESTS', 'FROSTLINE_KIT_RELEASE', 'FROSTLINE_FUZZ_EXECS', 'FROSTLINE_GO_RACE_DIRS',
         'FROSTLINE_GO_RACE_WHY', 'FROSTLINE_GO_RACE_SHARD', 'FROSTLINE_GO_RACE_RAN', 'FROSTLINE_GO_TEST_P', 'FROSTLINE_GO_GATE_PARALLEL')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC = load('pr_check_parts_under_test', CI / 'pr_check.py')
GATE = load('frostline_go_check_parts_under_test', CI.parent / 'go/tools/check.py')
PACKAGES = [f'frostline/p{i}' for i in range(23)]
NORACE, RULINGS, WORKER_TESTS = GATE.norace_tests({}), GATE.ruling_packages(), GATE.worker_tests()   # each reads every Go test file: once is enough here


def parts(kind):
    return [name for name, part in PC.PARTS.items() if part[0] == kind]


class GoParts(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='parts-')
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def steps(self, mode, env=None, room=64 << 30):
        """The commands `check.py MODE` runs, every tool a stand-in; `go test -race` reports each package it is given."""
        ran = []

        def run(*args, env, capture=False, cwd=None, tee=False, events=None):
            args = list(map(str, args))
            ran.append(args)
            if args[:3] == ['go', 'test', '-run']:   # the jail lane's tests of the real worker: each passes
                return events([json.dumps({'Action': 'pass', 'Package': p, 'Test': name}) for p, names in WORKER_TESTS.items() for name in names])
            if args[:2] == ['go', 'list']:
                return ''.join(f'{GATE.ROOT / p.removeprefix("frostline/")}\t{p}\t\t\n' for p in PACKAGES)
            if args[:3] == ['go', 'test', '-race']:
                return ''.join(f'ok  \t{p}\t1.0s\n' for p in args if p.startswith('frostline/'))
            if 'goru-worker/build.sh' in ' '.join(args):
                Path(args[2]).write_bytes(b'worker')
                return '--- PASS: TestRVGORU (0.1s)\n'
            return ''
        with mock.patch.object(GATE, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                mock.patch.object(GATE, 'memory_headroom', return_value=room), \
                mock.patch.object(GATE, 'norace_tests', return_value=NORACE), mock.patch.object(GATE, 'ruling_packages', return_value=RULINGS), \
                mock.patch.object(GATE, 'run', mock.MagicMock(side_effect=run)), mock.patch.object(GATE, 'worker_tests', return_value=WORKER_TESTS), \
                mock.patch.object(GATE, 'install_nilaway', return_value=Path('/cache/nilaway')), \
                mock.patch.object(GATE, 'goru_source', return_value=Path('/cache/goru-source-x')), \
                mock.patch.object(GATE, 'fuzz_targets', return_value=[('frostline/p1', 'FuzzOne')]), \
                mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.tmp / mode)}):
            for knob in KNOBS:
                os.environ.pop(knob, None)
            os.environ.update(env or {})
            with contextlib.redirect_stdout(io.StringIO()):
                GATE.check(mode)
        return ran

    @staticmethod
    def pieces(steps):
        """STEPS counted, the scratch folder of the jail's build and the packages of the race run apart: (steps, race packages)."""
        packages, rest = Counter(), Counter()
        for args in steps:
            if args[:3] == ['go', 'test', '-race']:
                packages.update(a for a in args if a.startswith('frostline/'))
                args = [a for a in args if not a.startswith('frostline/') and a != './...']
            rest[re.sub(r'\S*/(?:flg-|goru-lint-)\w+', 'SCRATCH', ' '.join(args))] += 1
        return rest, packages

    def of_the_parts(self, env=None):
        steps, packages = Counter(), Counter()
        for name in (n for n in PC.PARTS if n.startswith('go-') or n == 'lint'):
            kind, k, n = PC.PARTS[name]
            more = {'FROSTLINE_GO_RACE_SHARD': f'{k}/{n}'} if kind == 'go-race' else {}
            with mock.patch.object(PC, 'changed_paths', return_value=None):   # what pr_check itself asks for the part
                mode = PC.go_plan({}, do_lint=kind == 'lint', do_tests=kind != 'lint', part=name)[0][-1]
            got = self.pieces(self.steps(mode, {**(env or {}), **more}))
            steps, packages = steps + got[0], packages + got[1]
        return steps, packages

    def test_the_parts_run_every_step_of_the_whole_gate_and_every_package_once(self):
        for env in ({}, {'FROSTLINE_KIT_RELEASE': '1'}, {'FROSTLINE_GO_PINS': '0', 'FROSTLINE_GORU_TESTS': '0'}):
            for room in (64 << 30, 3 << 30):
                with self.subTest(env=env, room=room):
                    whole, _ = self.pieces(self.steps('all', env, room))
                    steps, packages = self.of_the_parts(env)
                    race = next(s for s in whole if s.startswith('go test -race'))
                    listing = next(s for s in whole if s.startswith('go list'))
                    self.assertEqual(steps[race], PC.RACE_PARTS)
                    fuzzed = len(GATE.fuzz_modules())
                    self.assertEqual((whole[listing], steps[listing]), (1 + fuzzed, PC.RACE_PARTS + fuzzed))   # for the race run, and for the fuzz targets
                    self.assertEqual({**steps, race: 1, listing: 1 + fuzzed}, dict(whole))
                    self.assertTrue(any('nilaway -include-pkgs=frostline ' in s for s in whole) and any('-fuzz=^FuzzOne$' in s for s in whole), whole)
                    self.assertEqual(packages, Counter(PACKAGES))   # each of what ./... holds, once

    def test_a_selection_of_packages_is_dealt_whole_and_an_empty_part_tests_nothing(self):
        env = {'FROSTLINE_GO_RACE_DIRS': 'p3:tests p7:tests'}
        steps, packages = self.of_the_parts(env)
        self.assertEqual(packages, Counter(['frostline/p3', 'frostline/p7']))
        self.assertEqual(sum(n for s, n in steps.items() if s.startswith('go test -race')), 2)   # never a bare `go test -race`

    def test_a_race_part_says_which_packages_there_are_and_which_it_ran(self):
        out = self.tmp / 'ran.json'
        self.steps('race', {'FROSTLINE_GO_RACE_SHARD': f'1/{PC.RACE_PARTS}', 'FROSTLINE_GO_RACE_RAN': str(out)})
        got = json.loads(out.read_text())
        self.assertEqual(got['all'], PACKAGES)
        self.assertTrue(got['ran'] and set(got['ran']) < set(PACKAGES))
        self.assertEqual(GATE.raced('ok  \ta\t1.0s\n?   \tb\t[no test files]\nFAIL\tc\t2.0s\nok  \td\t0.1s [no tests to run]\n--- PASS: X\n'),
                         ['a', 'b', 'c', 'd'])

    def test_shards_hold_every_package_once_with_or_without_a_record_and_are_even(self):
        seconds = json.loads(GATE.RACE_SECONDS.read_text())
        for listed in (sorted(seconds), [*seconds, 'frostline/new', 'frostline/new2'], ['frostline/new'], []):
            for n in (1, 3, 4, 7):
                hands = GATE.race_shards(listed, n, seconds)
                self.assertEqual(Counter(p for h in hands for p in h), Counter(listed))
        whole = GATE.in_pieces(sorted(seconds), PC.RACE_PARTS)
        load = [sum(GATE.race_cost(p, seconds) for p in h) for h in GATE.race_shards(whole, PC.RACE_PARTS, seconds)]
        self.assertLess(max(load), 1.25 * sum(load) / len(load), load)

    def test_two_pieces_of_a_package_are_never_in_one_part_and_every_piece_is_in_one(self):
        """in one part they would run at the same time on one machine, where the tests of a package were never side by side before"""
        seconds = {'frostline/p1': 1000.0, 'frostline/p2': 1.0}
        with mock.patch.object(GATE, 'RACE_PIECES', {'frostline/p1': 3, 'frostline/p2': 4, 'frostline/gone': 2}):
            self.assertEqual(GATE.in_pieces(PACKAGES, 1), PACKAGES)
            for n in (2, 3, 5):
                whole = GATE.in_pieces(PACKAGES, n)
                self.assertEqual(len(whole), len(PACKAGES) - 2 + min(3, n) + min(4, n))
                hands = GATE.race_shards(whole, n, seconds)
                self.assertEqual(Counter(p for h in hands for p in h), Counter(whole))
                for h in hands:
                    self.assertEqual(max(Counter(p.partition('@')[0] for p in h).values()), 1, h)

    def test_a_part_with_a_piece_runs_it_through_race_piece_and_is_red_unless_its_tests_ran(self):
        tests, left_out = ['TestA', 'TestB', 'TestC'], sorted(NORACE)[0]

        def part(k, ran=None, told=True):
            seen = {}

            def run(*args, env, capture=False, cwd=None, tee=False, events=None):
                if args[:2] == ('go', 'list'):
                    return ''.join(f'{GATE.ROOT / p.removeprefix("frostline/")}\t{p}\t\t\n' for p in PACKAGES)
                seen['args'], pieces = list(args), json.loads(env.get('FROSTLINE_GO_RACE_PIECES', '{}'))
                rows = [{'Action': 'output', 'Package': p, 'Output': f'ok  \t{p}\t1.0s\n'} for p in args if p.startswith('frostline/')]
                rows += [{'Action': 'pass', 'Package': r['Package']} for r in rows]
                for p, piece in pieces.items():
                    mine = GATE.race_piece.piece_of([*tests, left_out], piece)
                    if told:
                        (Path(env['FROSTLINE_GO_RACE_PIECES_SAY']) / p.replace('/', '_')).write_text(json.dumps({'all': tests, 'mine': mine}))
                    rows += [{'Action': 'pass', 'Package': p, 'Test': t} for t in (set(mine) - {left_out} if ran is None else ran)]
                return events([json.dumps(r) for r in rows])
            out = self.tmp / f'ran{k}.json'
            with mock.patch.object(GATE, 'RACE_PIECES', {'frostline/p1': 2}), mock.patch.object(GATE, 'run', mock.MagicMock(side_effect=run)), \
                    mock.patch.object(GATE, 'install', side_effect=lambda cache, name, *a: self.tmp / name), \
                    mock.patch.object(GATE, 'norace_tests', return_value=NORACE), mock.patch.object(GATE, 'worker_tests', return_value={}), \
                    mock.patch.object(GATE, 'typescript_compiler', return_value=Path('/cache/tsc')), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.tmp), 'FROSTLINE_GO_RACE_SHARD': f'{k}/{PC.RACE_PARTS}',
                                                 'FROSTLINE_GO_RACE_RAN': str(out)}):
                for knob in set(KNOBS) - {'FROSTLINE_GO_RACE_SHARD', 'FROSTLINE_GO_RACE_RAN'}:
                    os.environ.pop(knob, None)
                GATE.check('race')
            return seen['args'], json.loads(out.read_text())
        ran, having = [], []
        for k in range(1, PC.RACE_PARTS + 1):
            args, got = part(k)
            ran += got['ran']
            self.assertFalse([a for a in args if '@' in a], 'go knows no such package')
            self.assertEqual('-exec' in args, 'frostline/p1' in args)
            having += [k] if '-exec' in args else []
        self.assertEqual(sorted(ran), sorted(got['all']))
        self.assertTrue({'frostline/p1@0/2', 'frostline/p1@1/2'} <= set(ran) and len(having) == 2)
        for ended in (['TestA'], ['TestA', 'TestB', 'TestC'], []):   # one lost, one that is the other piece's, none
            with self.assertRaisesRegex(ValueError, r'^frostline/p1@0/2: it had 2 tests to run and ran '):
                part(having[0], ended)
        with self.assertRaisesRegex(ValueError, 'did not run it through race_piece.py'):
            part(having[0], told=False)

    def test_a_part_that_is_no_part_is_refused(self):
        self.assertEqual((GATE.race_shard('2/4'), GATE.race_shard('')), ((2, 4), (1, 1)))
        for asked in ('0/4', '5/4', 'x', '1'):
            with self.assertRaises(ValueError):
                GATE.race_shard(asked)

    def test_a_part_with_nothing_to_do_passes_and_says_why(self):
        out = io.StringIO()
        with mock.patch.object(PC, 'changed_paths', return_value=['README.md']), contextlib.redirect_stdout(out):
            for name in (n for n in PC.PARTS if n.startswith('go-')):
                self.assertEqual(PC.go_check({}, do_lint=False, do_tests=True, part=name), 0)
            self.assertEqual(PC.go_check({}, do_lint=True, do_tests=False, part='lint'), 0)   # says nothing: it has more to do than Go
        self.assertEqual(out.getvalue().count('nothing to do: no input of the Go gate changed'), len([n for n in PC.PARTS if n.startswith('go-')]))

    def test_each_go_part_asks_the_gate_for_its_own_share(self):
        with mock.patch.object(PC, 'changed_paths', return_value=None):
            for name, (kind, k, n) in PC.PARTS.items():
                if kind.startswith('go-'):
                    argv, env = PC.go_plan({}, do_lint=False, do_tests=True, part=name)
                    self.assertEqual(argv[-1], kind.removeprefix('go-'))
                    self.assertEqual(env.get('FROSTLINE_GO_RACE_SHARD'), f'{k}/{n}' if kind == 'go-race' else None)


class Pieces(unittest.TestCase):
    """A package cut in pieces, by the real `go test`: between them the pieces run what Go itself lists, each test once."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='pieces-')
        self.addCleanup(scratch.cleanup)
        self.go = Path(scratch.name).resolve() / 'go'
        (self.go / 'tools').mkdir(parents=True)
        (self.go / 'a/b').mkdir(parents=True)
        (self.go / 'tools/race_piece.py').write_text((CI.parent / 'go/tools/race_piece.py').read_text())
        (self.go / 'go.mod').write_text('module frostline\n\ngo 1.25\n')
        (self.go / 'a/b/one_test.go').write_text(
            'package b\n\nimport (\n\t"fmt"\n\t"os"\n\t"testing"\n)\n\nfunc TestMain(m *testing.M) {\n\tfmt.Println("a word of its own")\n\tos.Exit(m.Run())\n}\n\n'
            'func TestNoTestSeesThePieces(t *testing.T) {\n\tif s := os.Getenv("FROSTLINE_GO_RACE_PIECES") + os.Getenv("FROSTLINE_GO_RACE_PIECES_SAY"); s != "" {\n'
            '\t\tt.Fatal(s)\n\t}\n}\n\nfunc TestParts(t *testing.T) {\n\tt.Run("TestA", func(t *testing.T) { t.Parallel() })\n}\n\n'
            'func TestSideBySide(t *testing.T) { t.Parallel() }\n\nfunc TestSkips(t *testing.T) { t.Skip("no") }\n\nfunc BenchmarkNever(b *testing.B) { b.Fatal("ran") }\n\n'
            'func FuzzSeeds(f *testing.F) {\n\tf.Add(1)\n\tf.Fuzz(func(t *testing.T, n int) {})\n}\n')
        (self.go / 'a/b/two_test.go').write_text('package b_test\n\nimport "fmt"\n\nfunc ExampleSays() {\n\tfmt.Println(1)\n\t// Output: 1\n}\n\nfunc Example_quiet() {}\n')
        self.env = dict(GATE.go_env(GATE.toolchain(GATE.cache_dir(os.environ))), GOFLAGS='')

    def go_test(self, *args, env=None):
        done = subprocess.run(['go', 'test', '-vet=off', *args, './a/b'], cwd=self.go, env=env or self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def pieces(self, k):
        """what each of K pieces ran, by go's own events, held against what it took"""
        ran = []
        for i in range(k):
            says = Path(tempfile.mkdtemp(dir=self.go))
            env = dict(self.env, FROSTLINE_GO_RACE_PIECES=json.dumps({'frostline/a/b': f'{i}/{k}'}), FROSTLINE_GO_RACE_PIECES_SAY=str(says))
            said = self.go_test('-json', '-count=1', '-exec', f"'{sys.executable}' -I '{self.go}/tools/race_piece.py'", env=env)
            _, _, ended = GATE.read_events(said.splitlines())
            GATE.piece_ran('frostline/a/b', f'frostline/a/b@{i}/{k}', says, ended, ())
            ran += [name for _, name in ended if '/' not in name]
        return Counter(ran)

    def test_the_pieces_run_what_go_lists_and_a_test_written_a_minute_ago_too(self):
        for new in ('', 'package b\n\nimport "testing"\n\nfunc TestWrittenAMinuteAgo(t *testing.T) {}\n\nfunc Test\u00c4(t *testing.T) {}\n'):
            if new:
                (self.go / 'a/b/three_test.go').write_text(new)
            listed = {n for n in self.go_test('-list=.').split() if n.startswith(('Test', 'Fuzz', 'Example')) and n != 'Example_quiet'}   # (go only compiles that one)
            self.assertEqual(len(listed), 8 if new else 6)
            for k in (2, 3):
                self.assertEqual(self.pieces(k), Counter(listed), (new, k))


class PythonParts(unittest.TestCase):
    def deal(self, scoped=None, kind='python'):
        return [PC.deal_files(PC.part_suites(kind, PC.SUITES), scoped, k, n) for part, k, n in PC.PARTS.values() if part == kind]

    def test_the_parts_hold_every_test_file_of_every_suite_once(self):
        want = Counter(f'{s}/{f.stem}' for s in PC.SUITES for f in PC.suite_tests_dir(s).glob('test_*.py'))
        for scoped in (None, {s: None for s in PC.SUITES}):
            got = Counter()
            for kind in PC.SUITE_PARTS:
                hands = self.deal(scoped, kind)
                ran = Counter(f'{s}/{stem}' for mine, _ in hands for s, stems in mine.items() for stem in stems)
                got += ran
                for mine, whole in hands:
                    self.assertEqual(whole, sorted(ran))
                    self.assertTrue(all(mine.values()), 'an empty list would mean the whole suite to tests()')
            self.assertEqual(got, want)

    def test_no_part_has_much_more_to_do_than_another(self):
        """until 2026-12-23 only the tests' seconds were dealt evenly: one part had 553 CPU seconds, another 329, and that is what a part waits for"""
        seconds, cpu = (PC._read_durations(PC.DURATIONS_FILE, key) for key in ('suites', 'cpu'))
        work = []
        for mine, _whole in self.deal():
            each = [PC.file_work(s, PC.suite_tests_dir(s) / f'{stem}.py', seconds.get(s, {}), cpu.get(s, {})) for s, stems in mine.items() for stem in stems]
            work.append(max(sum(x) for x in zip(*each)))
        self.assertLess(max(work), 1.1 * sum(work) / len(work), work)

    def test_what_is_built_for_one_file_alone_counts_as_that_files_work(self):
        for suite, stem in PC.TOOL_CPU_S:
            self.assertTrue((PC.suite_tests_dir(suite) / f'{stem}.py').is_file(), 'renamed: its part would get as much as the others')

    def test_a_suite_with_a_part_of_its_own_is_in_that_part_alone(self):
        self.assertEqual({k for k, _, _ in PC.PARTS.values()}, {'lint', 'go-rest', 'go-jail', 'go-pins', 'go-race', *PC.SUITE_PARTS})
        for kind, suite in PC.OWN_PART.items():
            self.assertIn(suite, PC.SUITES)
            self.assertEqual(PC.part_suites(kind, PC.SUITES), [suite])
            self.assertNotIn(suite, PC.part_suites('python', PC.SUITES))
            (mine, whole), = self.deal(kind=kind)
            self.assertEqual((list(mine), len(whole)), ([suite], len(list(PC.suite_tests_dir(suite).glob('test_*.py')))))
            self.assertEqual(self.deal({'canon/ci': None}, kind), [({}, [])])   # a change that needs none of it

    def test_the_quick_look_leaves_a_suite_with_a_part_of_its_own_to_that_part(self):
        """2026-12-23: the first changed test of the Metal compiler failed in the lint part, which has none of its tools"""
        for kind, suite in PC.OWN_PART.items():
            changed = [f.relative_to(REPO).as_posix() for f in PC.suite_tests_dir(suite).glob('test_*.py')]
            self.assertTrue(PC.fast_selection(changed, [suite])[0])
            chosen, left = PC.fast_scope([*changed, 'canon/ci/tests/test_workflows.py'], PC.SUITES, {}, 1000)
            self.assertEqual([job for job in chosen if job[0] == suite] + [job for jobs, _ in left.values() for job in jobs if job[0] == suite], [])
            self.assertIn(('canon/ci', 'test_workflows'), chosen)
            self.assertIn(suite, PC.part_suites(kind, PC.SUITES))

    def test_what_the_scope_chose_is_dealt_and_nothing_else(self):
        hands = self.deal({'canon/ci': ['test_workflows', 'test_pr_check_parts']})
        self.assertEqual(sorted(stem for mine, _ in hands for stems in mine.values() for stem in stems), ['test_pr_check_parts', 'test_workflows'])

    def test_the_pieces_of_a_cut_file_fit_in_memory_beside_each_other(self):
        """A piece without a record of its own counts as its whole file. Until 2026-12-23 seven pieces of test_edge.py counted 1.1 GB each,
        so they ran one after another, and a job that waits long enough for memory lets nothing else start: python-1 took 359 s."""
        room = PC.size_arg(PC.PART_MEM_MAX) * PC.TEST_MEM_SHARE
        seconds, memory = (PC._read_durations(PC.DURATIONS_FILE, key) for key in ('suites', 'mem'))
        cut = 0
        for suite, files in seconds.items():
            run = mock.Mock(mem=memory.get(suite, {}))
            for name, secs in files.items():
                k = min(PC.MAX_PARTS, int(-(-secs // PC.SPLIT_S)))
                if k > 1 and not name.startswith('script '):
                    cut += 1
                    self.assertLess(sum(PC.job_mem(run, [f'{name}@{i}/{k}']) for i in range(k)), room, f'{suite}/{name}')
        self.assertGreater(cut, 5)


class Runs(unittest.TestCase):
    def test_a_commit_on_main_keeps_its_run_and_a_pull_request_keeps_its_last(self):
        """2026-12-23: 23 of the 42 runs of main in six hours were cancelled by the merge after them, and their commits stayed unchecked."""
        block = re.search(r'^concurrency:\n((?:  .*\n)+)', WORKFLOW.read_text(), re.M)[1]
        said = dict(re.findall(r'^  ([\w-]+): (.*)$', block, re.M))
        self.assertEqual(said, {'group': "pr-check-${{ github.event_name == 'push' && github.sha || github.ref }}",
                                'cancel-in-progress': "${{ github.event_name != 'push' }}"})


class Verdict(unittest.TestCase):
    def needs(self):
        got = {name: {'result': 'success', 'outputs': {}} for name in PC.PARTS}
        for kind in ('go-race', 'python'):
            names, pieces = parts(kind), [f'{kind}/{i}' for i in range(9)]
            for k, name in enumerate(names):
                got[name]['outputs']['ran'] = PC.receipt(pieces, pieces[k::len(names)])
        return got

    def verdict(self, needs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = PC.main(['--verdict', needs if isinstance(needs, str) else json.dumps(needs)])
        return rc, out.getvalue()

    def test_it_passes_only_when_every_part_passed(self):
        self.assertEqual(self.verdict(self.needs())[0], 0)
        for name in PC.PARTS:
            for result in ('failure', 'cancelled', 'skipped', 'timed_out', '', None, 'Success'):
                needs = self.needs()
                needs[name]['result'] = result
                rc, said = self.verdict(needs)
                self.assertEqual(rc, 1, (name, result))
                self.assertIn(f'PR-CHECK FAIL {name}: ', said)

    def test_a_part_that_is_missing_or_unknown_fails(self):
        for name in PC.PARTS:
            needs = self.needs()
            del needs[name]
            self.assertEqual(self.verdict(needs)[0], 1, name)
        self.assertEqual(self.verdict({**self.needs(), 'go-race-9': {'result': 'success'}})[0], 1)
        for unreadable in ('', '{}', '[]', 'null', '{"lint": 1}'):
            self.assertEqual(self.verdict(unreadable)[0], 1, unreadable)

    def test_a_piece_no_part_ran_or_two_ran_fails(self):
        for kind in ('go-race', 'python'):
            name = parts(kind)[0]
            head, first, *others = self.needs()[name]['outputs']['ran'].split()
            other = self.needs()[parts(kind)[1]]['outputs']['ran'].split()[1]
            for ran in (' '.join([head, *others]),                      # one piece not run
                        ' '.join([head, first, *others, other]),        # one run by two parts
                        ' '.join([head, other, *others]),               # both at once: the count is right, the names are not
                        '10:0123456789abcdef ' + ' '.join([first, *others]),   # this part saw another tree
                        ''):
                needs = self.needs()
                needs[name]['outputs']['ran'] = ran
                rc, said = self.verdict(needs)
                self.assertEqual(rc, 1, ran)
                self.assertIn(f'PR-CHECK FAIL {kind}: ', said)


class Workflow(unittest.TestCase):
    """Read by line, as canon/ci/tests/test_workflows.py does: the check needs no YAML module."""
    def setUp(self):
        self.jobs = {m[1]: m[2] for m in re.finditer(r'^  ([\w-]+):\n((?:    .*\n|\n)+)', WORKFLOW.read_text().split('\njobs:\n', 1)[1] + '\n', re.M)}

    def test_every_part_is_a_job_that_runs_that_part_with_the_same_steps(self):
        self.assertLessEqual({*PC.PARTS, 'check'}, set(self.jobs))   # (a report beside the check may have a job too)
        for name, (_kind, _k, n) in PC.PARTS.items():
            job = self.jobs[name]
            self.assertIn(f'    env: {{PR_CHECK_PART: {name}}}\n', job)
            self.assertRegex(job, r'(?m)^    steps: [&*]part\b')
            self.assertNotRegex(job, r'(?m)^    (if|continue-on-error|needs):')
            self.assertEqual('steps.run.outputs.ran' in job, n > 1, name)
        first = self.jobs[next(iter(PC.PARTS))]
        self.assertIn('pr_check.py --part "$PR_CHECK_PART" --receipt "$GITHUB_OUTPUT"\n', first)
        self.assertNotIn('continue-on-error', first)

    def test_no_job_reads_a_cache_a_pull_request_can_write(self):
        """GitHub looks in the pull request's own ref first: one push saves a doctored Go build cache there, the next removes the edit, and
        the check restores it (shown 2026-12-22 on the cache of #23: a broken package passed)."""
        self.assertNotRegex(WORKFLOW.read_text(), r'uses: *actions/(cache|setup-go)|enable-cache')

    def test_the_required_job_always_runs_and_waits_for_every_part(self):
        job = self.jobs['check']
        self.assertIn('    name: lint + CLI unit tests\n', job)
        self.assertIn('    if: always()\n', job)
        self.assertEqual(re.search(r'^    needs: \[(.*)\]$', job, re.M)[1].split(', '), list(PC.PARTS))
        self.assertIn('NEEDS: ${{ toJSON(needs) }}\n', job)
        self.assertIn('pr_check.py --verdict "$NEEDS"\n', job)
        self.assertNotIn('continue-on-error', job)
        self.assertEqual(WORKFLOW.read_text().count('name: lint + CLI unit tests\n'), 1)


if __name__ == '__main__':
    unittest.main()
