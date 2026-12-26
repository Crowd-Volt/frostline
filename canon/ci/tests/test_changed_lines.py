"""changed_lines.py: which lines of a change it breaks, that it never edits the tree, and that on a small Go module it says of each
break what is true: noticed by the package's own tests, by a package that imports it, by a child process of a test, or by nothing."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('changed_lines', HERE.parent / 'changed_lines.py')
assert SPEC is not None and SPEC.loader is not None
C = importlib.util.module_from_spec(SPEC)
sys.modules['changed_lines'] = C   # dataclasses looks its module up by name
SPEC.loader.exec_module(C)


class Lines(unittest.TestCase):
    def test_the_added_lines_of_a_diff(self) -> None:
        diff = textwrap.dedent('''\
            diff --git a/x.go b/x.go
            --- a/x.go
            +++ b/x.go
            @@ -3 +3,2 @@ func a() {
            -old
            +new
            +new
            @@ -9,2 +10,0 @@
            -gone
            -gone
            @@ -20,0 +20 @@
            +one
            diff --git a/gone.go b/gone.go
            --- a/gone.go
            +++ /dev/null
            @@ -1 +0,0 @@
            -all
            ''')
        self.assertEqual(C.added_lines(diff), {'x.go': {3, 4, 20}})

    def breaks(self, source: str) -> list[tuple[int, str, str]]:
        return [(b.line, b.old, b.new) for b in C.breaks_of('x.go', source, range(1, source.count('\n') + 2))]

    def test_each_rule_that_fits_a_line_breaks_it_once(self) -> None:
        self.assertEqual(self.breaks('if a == b && c == d || e <= f {'), [(1, '==', '!='), (1, '<=', '<'), (1, '&&', '||'), (1, '||', '&&')])
        self.assertEqual(self.breaks('return true, nil\nreturn false\nreturned = true'), [(1, 'return true', 'return false'),
                                                                                             (2, 'return false', 'return true')])
        self.assertEqual(self.breaks('case a > b, c >= d:'), [(1, '>=', '>'), (1, '>', '>=')])

    def test_text_is_no_code(self) -> None:
        self.assertEqual(self.breaks('x := "a == b" // c != d\n/* e < f\n g > h */ y := `i &&\n j || k`\nz := \' \' + "\\" == "'), [])
        self.assertEqual(self.breaks('if s == "//" && t != `"` {'), [(1, '==', '!='), (1, '!=', '=='), (1, '&&', '||')])

    def test_a_break_changes_its_own_place_only(self) -> None:
        source = 'é := 1\nif a == b { // a == b\n\treturn true\n}\n'
        breaks = C.breaks_of('x.go', source, {2, 3})
        self.assertEqual(C.planted(source, breaks), 'é := 1\nif a != b { // a == b\n\treturn false\n}\n')
        self.assertEqual(C.planted(source, breaks[:1]), source.replace('a == b {', 'a != b {'))

    def test_two_breaks_of_a_line_are_never_planted_together(self) -> None:
        breaks = C.breaks_of('x.go', 'if a == b && c {\nif d == e {', {1, 2})
        self.assertEqual([[(b.line, b.old) for b in g] for g in C.one_per_line(breaks)], [[(1, '=='), (2, '==')], [(1, '&&')]])


MODULE = {
    'go.mod': 'module frostline\n\ngo 1.21\n',
    'low/low.go': '''\
        package low

        // Least has a caller that looks at it.
        func Least(a, b int) bool {
            return a == b
        }

        // Shown is run by a test that looks at nothing.
        func Shown(a, b int) bool {
            return a == b
        }

        // Above is only looked at by the package that imports this one.
        func Above(a int) bool {
            return a != 0
        }

        // Child is only run by a child process of a test.
        func Child(a int) bool {
            return a != 0
        }

        func never(a, b int) bool {
            switch {
            case a == b && a != 7:
                return true
            }
            return false
        }

        // Ends is a break vet would refuse to build a test of (x != "a" || x != "b").
        func Ends(x string) bool {
            return x != "a" && x != "b"
        }

        // Kind is told apart in a switch.
        func Kind(a int) string {
            switch {
            case a == 3:
                return "three"
            }
            return "other"
        }
        ''',
    'low/other_windows.go': 'package low\n\nfunc other(a int) bool { return a == 1 }\n',
    'low/low_test.go': '''\
        package low

        import (
            "os"
            "os/exec"
            "testing"
        )

        func TestLeast(t *testing.T) {
            if !Least(1, 1) || Least(1, 2) {
                t.Fatal("least")
            }
        }

        func TestShown(t *testing.T) { Shown(1, 1) }

        func TestAlwaysRed(t *testing.T) {
            Shown(1, 1)
            t.Fatal("red with nothing broken")
        }

        func TestKind(t *testing.T) {
            if Kind(3) != "three" {
                t.Fatal("kind")
            }
        }

        func TestEnds(t *testing.T) {
            if Ends("a") || Ends("b") || !Ends("c") {
                t.Fatal("ends")
            }
        }

        func TestChild(t *testing.T) {
            if os.Getenv("CHILD") == "1" {
                if !Child(1) {
                    os.Exit(3)
                }
                os.Exit(0)
            }
            cmd := exec.Command(os.Args[0], "-test.run=^TestChild$")
            cmd.Env = append(os.Environ(), "CHILD=1")
            if err := cmd.Run(); err != nil {
                t.Fatal(err)
            }
        }
        ''',
    'high/high.go': 'package high\n\nimport "frostline/low"\n\n// Up is Above.\nfunc Up(a int) bool { return low.Above(a) }\n',
    'high/high_test.go': '''\
        package high

        import "testing"

        func TestUp(t *testing.T) {
            if !Up(1) {
                t.Fatal("up")
            }
        }
        ''',
}


def run_main(ci: bool = True, **doubles: object) -> str:
    """What main prints, on CI's machine or a person's. It must exit 0."""
    out = io.StringIO()
    with mock.patch.multiple(C, **doubles), mock.patch.dict(os.environ, clear=False), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(out if ci else sys.stderr):
        for name in ('GITHUB_STEP_SUMMARY', 'GITHUB_ACTIONS'):
            os.environ.pop(name, None)
        if ci:
            os.environ['GITHUB_ACTIONS'] = 'true'
        code = C.main([])
    if code != 0:
        raise AssertionError(f'main answered {code}: {out.getvalue()}')
    return out.getvalue()


class OnAModule(unittest.TestCase):
    """The whole check over MODULE, with every line of low.go taken for a change. Go is the caller's, else the gate's pinned one."""

    def setUp(self) -> None:
        gate = C.gate()
        self.env = dict(os.environ) if shutil.which('go') else gate.go_env(gate.toolchain(gate.cache_dir(os.environ)))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.scratch = Path(tmp.name) / 'canon/go', Path(tmp.name) / 's'
        self.scratch.mkdir()
        for name, text in MODULE.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(textwrap.dedent(text).replace('    ', '\t'))
        self.env.update(GOFLAGS='-mod=mod -trimpath', GOWORK='off', GOTOOLCHAIN='local', GOCACHE=os.environ.get('GOCACHE') or tmp.name + '/c')

    def check(self, seconds: float, *files: str) -> tuple[object, dict[int, str], list]:
        breaks = [b for f in files for b in C.breaks_of(f, (self.root / f).read_text(), range(1, 200))]
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        report = C.Check(C.Go(self.root, self.env, seconds, self.scratch), 2, lambda _text: None).run(breaks)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}, before, 'the tree was edited')
        self.assertEqual(sorted(map(str, [*report.noticed, *report.unnoticed, *report.skipped])), sorted(map(str, breaks)), 'a break is not accounted for')
        return report, {n: text.split('(')[0].removeprefix('func ') for n, text in
                        enumerate((self.root / 'low/low.go').read_text().split('\n'), 1) if text.startswith('func ')}, breaks

    def test_every_break_is_said_as_it_is(self) -> None:
        report, funcs, _ = self.check(300, 'low/low.go', 'low/other_windows.go')

        def of(found: dict) -> dict[str, list[str]]:
            out: dict[str, list[str]] = {}
            for b, why in found.items():
                name = 'other' if 'windows' in b.file else funcs[max(n for n in funcs if n <= b.line)]
                out.setdefault(name, []).append(f'{b.old} {why}')
            return {k: sorted(v) for k, v in out.items()}
        self.assertEqual(of(report.noticed), {'Least': ['== frostline/low TestLeast'], 'Above': ['!= frostline/high TestUp'],
                                              'Child': ['!= frostline/low TestChild'], 'Ends': ['!= frostline/low TestEnds', '&& frostline/low TestEnds'], 'Kind': ['== frostline/low TestKind']})
        unseen = 'no test of its package reaches it; none of 2 packages that could notice does'
        self.assertEqual(of(report.unnoticed), {
            'Shown': ['== tests reach it and pass; none of 2 packages that could notice does'],
            'never': [f'!= {unseen}', f'&& {unseen}', f'== {unseen}', f'return false {unseen}', f'return true {unseen}']})
        self.assertEqual(of(report.skipped), {'other': ['== not built on this system']})
        self.assertEqual(report.notes, ['frostline/low: 1 tests fail here with nothing broken and were not counted: TestAlwaysRed'])

    def test_what_the_time_does_not_reach_is_listed_as_not_tried(self) -> None:
        report, _, breaks = self.late()
        self.assertEqual(set(report.skipped), set(breaks))
        self.assertEqual(set(report.skipped.values()), {'out of time'})
        text = C.words(report, len(breaks), 1, [])
        for b in breaks:
            self.assertIn(f'canon/go/{b.file}:{b.line}', text)

    def test_a_setup_that_used_up_the_time_leaves_every_break_not_tried(self) -> None:
        report, _, breaks = self.check(-1, 'low/low.go')
        self.assertEqual(report.skipped, dict.fromkeys(breaks, 'out of time'))
        self.assertIn(f'none of {len(breaks)} breaks was tried', C.words(report, len(breaks), 1, []))

    def test_a_module_go_cannot_list_is_a_note(self) -> None:
        (self.root / 'low/more.go').write_text('package low\n\nimport _ "example.com/not/vendored"\n')
        self.env.update(GOFLAGS='-mod=mod', GOPROXY='off')
        report, _, breaks = self.check(300, 'low/low.go')
        self.assertEqual(report.skipped, dict.fromkeys(breaks, 'go list failed'))
        self.assertEqual(len(report.notes), 1)
        self.assertIn('example.com/not/vendored', report.notes[0])

    def test_main_tries_the_breaks_with_the_gates_toolchain(self) -> None:
        breaks = C.breaks_of('low/low.go', (self.root / 'low/low.go').read_text(), range(1, 7))
        gate = SimpleNamespace(cache_dir=mock.Mock(), toolchain=mock.Mock(), typescript_compiler=mock.Mock(return_value='tsc'), host_name=mock.Mock(),
                               go_env=lambda _go: self.env)
        out = run_main(REPO=self.root.parents[1], changed=mock.Mock(return_value=(breaks, [])), gate=mock.Mock(return_value=gate))
        self.assertIn('0 of 1 breaks went unnoticed', out)
        self.assertIn('1 noticed', out)

    def late(self) -> tuple[object, dict[int, str], list]:
        """The check with no time left once the packages are listed."""
        listed = C.Go.packages

        def packages(go: object) -> dict:
            found = listed(go)
            go.end = 0
            return found
        with mock.patch.object(C.Go, 'packages', packages):
            return self.check(300, 'low/low.go')


class Words(unittest.TestCase):
    def test_a_bound_moved_by_one_is_listed_apart(self) -> None:
        a, b = C.breaks_of('x.go', 'if a == b {\nif a < b {', {1, 2})
        text = C.words(C.Report(unnoticed={a: 'w', b: 'w'}), 2, 3, ['review/edge/x.go'])
        first, second = text.split('Nor these')
        self.assertIn('x.go:1', first)
        self.assertNotIn('x.go:2', first)
        self.assertIn('x.go:2', second)
        self.assertIn('review/edge/x.go', text)
        self.assertIn('2 of 2 breaks went unnoticed', text)

    def test_no_go_line_needs_no_toolchain(self) -> None:
        out = run_main(changed=mock.Mock(return_value=([], [])), gate=mock.Mock(side_effect=AssertionError('asked for the toolchain')))
        self.assertIn('No line of Go code this can break was added.', out)

    def test_a_report_that_cannot_be_made_is_a_note_and_never_red(self) -> None:
        out = run_main(changed=mock.Mock(side_effect=subprocess.CalledProcessError(128, ['git', 'merge-base'])))
        self.assertIn('### Changed Go lines: the report could not be made', out)
        self.assertIn('merge-base', out)
        breaks = C.breaks_of('x.go', 'if a == b {', {1})
        out = run_main(changed=mock.Mock(return_value=(breaks, [])), gate=mock.Mock(side_effect=OSError('no toolchain')))
        self.assertIn('### Changed Go lines: the report could not be made', out)
        self.assertIn('canon/go/x.go:1', out)
        self.assertIn('no toolchain', out)

    def test_no_step_of_its_job_marks_a_pull_request_red(self) -> None:
        job = (HERE.parents[2] / '.github/workflows/pr-check.yml').read_text().split('\n  changed-lines:\n')[1]
        steps = [step for step in job.split('\n      - ')[1:] if "if: steps.go.outputs.changed == '1'" in step]
        self.assertEqual(len(steps), 2)
        for step in steps:
            self.assertIn('\n        continue-on-error: true', step)

    def test_a_persons_own_machine_runs_no_broken_code(self) -> None:
        asked, said = mock.Mock(side_effect=AssertionError('read the change')), io.StringIO()
        with contextlib.redirect_stderr(said), self.assertRaises(SystemExit) as refused:
            run_main(ci=False, changed=asked)
        self.assertEqual(refused.exception.code, 2)
        self.assertIn('home folder', said.getvalue())
        asked.assert_not_called()

    def test_a_change_is_read_from_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args: str) -> None:
                subprocess.run(['git', '-C', tmp, '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], check=True, capture_output=True)

            def write(path: str, text: str) -> None:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text)
            git('init', '-q', '-b', 'main')
            write('canon/go/a/a.go', 'package a\n\nvar x = 1 == 1\n')
            git('add', '-A')
            git('commit', '-qm', 'one')
            git('switch', '-qc', 'topic')
            write('canon/go/a/a.go', 'package a\n\nvar x = 1 == 1\nvar y = 2 != 1\n')
            write('canon/go/a/a_test.go', 'package a\n\nvar z = 2 != 1\n')
            write('canon/go/a/gen.go', '// Code generated by x. DO NOT EDIT.\npackage a\n\nvar g = 2 != 1\n')
            write('canon/go/vendor/v/v.go', 'package v\n\nvar v = 2 != 1\n')
            write('review/edge/e.go', 'package e\n\nvar e = 2 != 1\n')
            git('add', '-A')
            git('commit', '-qm', 'two')
            with mock.patch.object(C, 'REPO', repo):
                breaks, others = C.changed('main')
        self.assertEqual([(b.file, b.line, b.old) for b in breaks], [('a/a.go', 4, '!=')])
        self.assertEqual(others, ['review/edge/e.go'])


if __name__ == '__main__':
    unittest.main()
