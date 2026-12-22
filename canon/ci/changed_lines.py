#!/usr/bin/env python3
"""Break each Go line a change adds, one break at a time, and say which breaks no test notices.

    python3 canon/ci/changed_lines.py [--base REF] [--seconds 180] [--jobs N]      (in CI only)

A test that runs a line and does not look at what it does passes whatever the line says. This finds such lines in canon/go among
those the change adds: it turns `==` into `!=`, `&&` into `||`, `return true` into `return false` (RULES), and runs the tests that
could tell. It is a report: whatever goes wrong is a note in it, and it exits 0. It never edits the tree: a broken file exists only in
a scratch folder, named to the compiler by `go build -overlay`.

It runs on CI's throwaway machine and refuses any other: broken code runs as whoever starts it, with their home folder and their systemd
session (one break of a device's pause called the real `systemctl --user freeze`).

How it stays inside --seconds:
 1. The changed package's tests run once each, alone and unbroken, with coverage: which test reaches which line.
 2. Each break is built and given only the tests that reach its line. The first that fails notices it.
 3. The breaks left are planted together, and the whole test binaries of the package and of every package that imports it run once.
    A binary that passes has noticed none of them; one that fails is asked again with fewer until it is known which.
Whatever the time did not reach is listed as not tried, by file and line. Step 3 is also what covers a line that only a child process
of a test runs, which step 1 cannot see."""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import dataclasses
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GO_ROOT = 'canon/go'
MODULE = 'frostline'
RULES = tuple((re.compile(rx), new) for rx, new in (
    (r'(?<= )==(?= )', '!='), (r'(?<= )!=(?= )', '=='), (r'(?<= )<=(?= )', '<'), (r'(?<= )>=(?= )', '>'), (r'(?<= )<(?= )', '<='),
    (r'(?<= )>(?= )', '>='), (r'(?<= )&&(?= )', '||'), (r'(?<= )\|\|(?= )', '&&'),
    (r'\breturn true\b', 'return false'), (r'\breturn false\b', 'return true')))
BOUNDS = ('<', '<=', '>', '>=')
# Comments and strings: an operator inside one is text, not code.
TEXT = re.compile(r'//[^\n]*|/\*.*?\*/|`[^`]*`|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
LIST = '{{.Dir}}\t{{.ImportPath}}\t{{join .GoFiles " "}} {{join .CgoFiles " "}}\t{{len .TestGoFiles}}{{len .XTestGoFiles}}\t' \
       '{{join .Imports " "}} {{join .TestImports " "}} {{join .XTestImports " "}}'
TEST_LIMIT_S = 60          # one test alone, unbroken
ANNOTATIONS = 10           # what GitHub shows of one step's warnings


class OutOfTime(Exception):
    """--seconds are over."""


class NotListed(Exception):
    """`go list` failed, as on an import that is not vendored."""


@dataclasses.dataclass(frozen=True)
class Break:
    file: str              # under canon/go
    line: int
    start: int             # where in the file the old text is
    old: str
    new: str
    text: str              # the line as it is written

    def __str__(self) -> str:
        return f'{GO_ROOT}/{self.file}:{self.line}  {self.old} -> {self.new}  | {self.text.strip()[:110]}'


@dataclasses.dataclass
class Package:
    path: str              # frostline/domain/x
    dir: Path
    files: set[str]        # what this system builds of it
    tested: bool
    imports: set[str]


@dataclasses.dataclass
class Report:
    noticed: dict[Break, str] = dataclasses.field(default_factory=dict)       # break -> the test that failed
    unnoticed: dict[Break, str] = dataclasses.field(default_factory=dict)     # break -> what was asked
    skipped: dict[Break, str] = dataclasses.field(default_factory=dict)       # break -> why it was not tried
    notes: list[str] = dataclasses.field(default_factory=list)
    failed: bool = False                                                      # it could not be made; a note says why


def git(*args: str) -> str:
    return subprocess.run(['git', '-C', str(REPO), *args], capture_output=True, text=True, check=True, errors='replace').stdout


def added_lines(diff: str) -> dict[str, set[int]]:
    """The lines each file has after a `git diff -U0` that it did not have before."""
    out: dict[str, set[int]] = {}
    path = ''
    for line in diff.splitlines():
        if line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else ''
        elif path and (m := re.match(r'@@ -\S+ \+(\d+)(?:,(\d+))? @@', line)):
            first, count = int(m[1]), int(m[2] or 1)
            out.setdefault(path, set()).update(range(first, first + count))
    return {p: lines for p, lines in out.items() if lines}


def mask(source: str) -> str:
    """source with its comments and strings blanked, every other character where it was."""
    return TEXT.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]), source)


def breaks_of(file: str, source: str, lines: Iterable[int]) -> list[Break]:
    """One break for each rule that fits a line, at the first place it fits."""
    code, written, out, starts = mask(source).split('\n'), source.split('\n'), [], [0]
    for text in written:
        starts.append(starts[-1] + len(text) + 1)
    for n in sorted(lines):
        if n > len(code):
            continue
        for rx, new in RULES:
            if m := rx.search(code[n - 1]):
                out.append(Break(file, n, starts[n - 1] + m.start(), m[0], new, written[n - 1]))
    return out


def planted(source: str, breaks: Iterable[Break]) -> str:
    for b in sorted(breaks, key=lambda b: -b.start):
        source = source[:b.start] + b.new + source[b.start + len(b.old):]
    return source


def one_per_line(breaks: Iterable[Break]) -> list[list[Break]]:
    """The breaks in groups that can be planted together: two of one line could undo each other."""
    seen: dict[tuple[str, int], int] = defaultdict(int)
    groups: dict[int, list[Break]] = defaultdict(list)
    for b in breaks:
        groups[seen[b.file, b.line]].append(b)
        seen[b.file, b.line] += 1
    return [groups[k] for k in sorted(groups)]


class Coverage:
    """Which tests of a package reach which line of the changed files."""

    def __init__(self) -> None:
        self.blocks: dict[str, dict[tuple[int, int, int, int], set[str]]] = defaultdict(lambda: defaultdict(set))
        self.lock = threading.Lock()

    def add(self, test: str, profile: str) -> None:
        with self.lock:
            for line in profile.splitlines()[1:]:
                if m := re.fullmatch(r'(\S+):(\d+)\.(\d+),(\d+)\.(\d+) \d+ (\d+)', line):
                    tests = self.blocks[m[1].removeprefix(MODULE + '/')][int(m[2]), int(m[3]), int(m[4]), int(m[5])]
                    if m[6] != '0':
                        tests.add(test)

    def reaching(self, b: Break, source: str) -> set[str]:
        """The tests that run b's place. A place in no block (a `case` of a switch, a package variable) is run by whatever runs any of
        its function before it, or by every test."""
        at = (b.line, b.start - source.rfind('\n', 0, b.start))
        blocks = self.blocks.get(b.file, {})
        inside = [k for k in blocks if k[:2] <= at < k[2:]]
        if inside:
            return set(blocks[max(inside)])
        func = max((n for n, text in enumerate(source.split('\n')[:b.line], 1) if text.startswith('func ')), default=0)
        near = [tests for k, tests in blocks.items() if func <= k[0] <= b.line] if func else list(blocks.values())
        return set().union(*near)


class Go:
    """Builds and runs test binaries of canon/go, each in a process group of its own, until the time is over."""

    def __init__(self, root: Path, env: dict[str, str], seconds: float, scratch: Path) -> None:
        self.root, self.env, self.scratch, self.end = root, env, scratch, time.monotonic() + seconds
        self.serial = 0
        self.lock = threading.Lock()

    def path(self, suffix: str) -> Path:
        with self.lock:
            self.serial += 1
            return self.scratch / f'{self.serial}{suffix}'

    def call(self, args: Sequence[str | Path], cwd: Path, limit: float | None = None) -> tuple[int | None, str]:
        """(exit code, output); the code is None when it ran past limit. OutOfTime when it ran past the end."""
        left = self.end - time.monotonic()
        if left <= 0:
            raise OutOfTime
        with tempfile.TemporaryFile() as log:
            p = subprocess.Popen(list(map(str, args)), cwd=cwd, env=self.env, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                code: int | None = p.wait(min(left, limit or left))
            except subprocess.TimeoutExpired:
                code = None
            finally:   # what a test left running ends with it
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
            if code is None and time.monotonic() >= self.end:
                raise OutOfTime
            log.seek(0)
            return code, log.read().decode(errors='replace')

    def packages(self) -> dict[str, Package]:
        code, out = self.call(['go', 'list', '-f', LIST, './...'], self.root)
        if code:
            raise NotListed(' '.join(out[-2000:].split()))
        found = {}
        for line in out.splitlines():
            folder, path, files, tests, imports = line.split('\t')
            found[path] = Package(path, Path(folder), set(files.split()), tests != '00', set(imports.split()))
        return found

    def build(self, package: Package, breaks: Sequence[Break] = (), cover: Sequence[str] = ()) -> Path | None:
        """package's test binary with breaks planted, None when it does not build."""
        out, args = self.path('.test'), ['go', 'test', '-c', '-vet=off']   # vet refuses some breaks, such as x != a || x != b
        if breaks:
            replace = {}
            for file in {b.file for b in breaks}:
                broken = self.path('.go')
                broken.write_text(planted((self.root / file).read_text(), [b for b in breaks if b.file == file]))
                replace[str(self.root / file)] = str(broken)
            overlay = self.path('.json')
            overlay.write_text(json.dumps({'Replace': replace}))
            args += ['-overlay', str(overlay)]
        if cover:
            args += ['-covermode=set', '-coverpkg=' + ','.join(cover)]
        code, _ = self.call([*args, '-o', out, package.path], self.root)
        return out if code == 0 and out.is_file() else None

    def run(self, binary: Path, package: Package, tests: Iterable[str] = (), limit: float | None = None, first: bool = False,
            profile: Path | None = None) -> tuple[bool, list[str]]:
        """(passed, the tests that failed). A run past its limit, or one that died, failed with no name."""
        args: list[str | Path] = [binary, '-test.timeout=0']
        if names := sorted(tests):
            args.append('-test.run=^(' + '|'.join(names) + ')$')
        if first:
            args.append('-test.failfast')
        if profile:
            args.append(f'-test.coverprofile={profile}')
        code, out = self.call(args, package.dir, limit)
        return code == 0, sorted(set(re.findall(r'^--- FAIL: (\w+)', out, re.M)))


class Check:
    def __init__(self, go: Go, jobs: int, say: Callable[[str], None]) -> None:
        self.go, self.jobs, self.say = go, jobs, say
        self.report = Report()
        self.sources: dict[str, str] = {}
        self.took: dict[tuple[str, str], float] = {}
        self.broken_alone: dict[str, set[str]] = defaultdict(set)   # package -> tests that fail with nothing broken

    def each(self, work: Callable, items: Iterable) -> bool:
        """work over items, jobs at a time. False when the time ran out; what has not started then does not."""
        with cf.ThreadPoolExecutor(self.jobs) as pool:
            futures = [pool.submit(work, item) for item in items]
            errors = [e for f in futures if (e := f.exception())]
        for e in errors:
            if not isinstance(e, OutOfTime):
                raise e
        return not errors

    def map(self, package: Package, files: Sequence[str]) -> Coverage | None:
        """Step 1. None when the package's tests do not build."""
        binary = self.go.build(package, cover=sorted({f'{MODULE}/{Path(f).parent.as_posix()}' for f in files}))
        if not binary:
            return None
        _, names = self.go.call([binary, '-test.list=.'], package.dir, TEST_LIMIT_S)
        tests, coverage = re.findall(r'^(?:Test|Fuzz|Example)\w*$', names, re.M), Coverage()

        def alone(test: str) -> None:
            profile, t0 = self.go.path('.cov'), time.monotonic()
            passed, _ = self.go.run(binary, package, [test], TEST_LIMIT_S, profile=profile)
            self.took[package.path, test] = time.monotonic() - t0
            if passed and profile.is_file():
                coverage.add(test, profile.read_text())
            elif not passed:
                self.broken_alone[package.path].add(test)
        if not self.each(alone, tests):
            raise OutOfTime
        return coverage

    def one(self, b: Break, package: Package, tests: set[str]) -> None:
        """Step 2: does a test that reaches b notice it?"""
        binary = self.go.build(package, [b])
        if not binary:
            self.report.skipped[b] = 'the broken line does not compile'
            return
        try:
            usual = sum(self.took.get((package.path, t), 0) for t in tests)
            passed, failed = self.go.run(binary, package, tests, 20 + 5 * usual, first=True)
        finally:
            binary.unlink(missing_ok=True)
        if not passed:
            self.report.noticed[b] = f'{package.path} {" ".join(failed) or "(it died or never ended)"}'

    def together(self, package: Package, breaks: Sequence[Break], tests: Sequence[str] = ()) -> dict[Break, str]:
        """Step 3: the breaks a test of package notices when all are planted at once, found by asking again with fewer."""
        if not breaks:
            return {}
        binary = self.go.build(package, breaks)
        if not binary:
            if len(breaks) == 1:
                self.report.skipped[breaks[0]] = 'the broken line does not compile'
                return {}
            return self.halves(package, breaks, tests)
        try:
            passed, failed = self.go.run(binary, package, tests)
        finally:
            binary.unlink(missing_ok=True)
        if passed:
            return {}
        if fresh := set(failed) - self.broken_alone[package.path]:   # which of them fail with nothing broken?
            if not tests and (clean := self.go.build(package)):
                self.broken_alone[package.path] |= set(self.go.run(clean, package, fresh)[1])
                fresh -= self.broken_alone[package.path]
        if failed and not fresh:
            return {}
        if len(breaks) == 1:
            return {breaks[0]: f'{package.path} {" ".join(sorted(fresh)) or "(it died or never ended)"}'}
        found = self.halves(package, breaks, sorted(fresh))
        if not tests and found:   # the breaks found may have hidden what another test sees of the rest
            found |= self.together(package, [b for b in breaks if b not in found])
        return found

    def halves(self, package: Package, breaks: Sequence[Break], tests: Sequence[str]) -> dict[Break, str]:
        middle = len(breaks) // 2
        return self.together(package, breaks[:middle], tests) | self.together(package, breaks[middle:], tests)

    def run(self, breaks: Sequence[Break]) -> Report:
        try:
            packages = self.go.packages()
        except OutOfTime:
            self.report.skipped = dict.fromkeys(breaks, 'out of time')
            return self.report
        except NotListed as e:
            self.report.skipped = dict.fromkeys(breaks, 'go list failed')
            self.report.notes.append(f'`go list` failed, so nothing was tried: {e}')
            return self.report
        by_package: dict[str, list[Break]] = defaultdict(list)
        for b in breaks:
            path = f'{MODULE}/{Path(b.file).parent.as_posix()}'
            if path not in packages or Path(b.file).name not in packages[path].files:
                self.report.skipped[b] = 'not built on this system'
                continue
            self.sources.setdefault(b.file, (self.go.root / b.file).read_text())
            by_package[path].append(b)
        asked: dict[Break, list[str]] = defaultdict(list)
        reached: dict[Break, bool] = {}
        try:
            self.alone(packages, by_package, reached)
            self.beside(packages, by_package, asked)
        except OutOfTime:
            pass
        for path, mine in by_package.items():
            all_of_them = [p for p in importers(packages, path) if packages[p].tested]
            for b in mine:
                if b in self.report.noticed or b in self.report.skipped:
                    continue
                done = asked[b]
                if path not in done and not reached.get(b):
                    self.report.skipped[b] = 'out of time'
                    continue
                where = 'no test of its package reaches it' if reached.get(b) is False else 'tests reach it and pass'
                if packages[path].tested is False:
                    where = 'its package has no test'
                missing = len(set(all_of_them) - set(done))
                self.report.unnoticed[b] = where + (f'; {missing} of {len(all_of_them)} packages that could notice were not asked (out of time)'
                                                    if missing else f'; none of {len(all_of_them)} packages that could notice does')
        for path, tests in sorted((p, t) for p, t in self.broken_alone.items() if t):
            self.report.notes.append(f'{path}: {len(tests)} tests fail here with nothing broken and were not counted: {" ".join(sorted(tests))}')
        return self.report

    def alone(self, packages: dict[str, Package], by_package: dict[str, list[Break]], reached: dict[Break, bool]) -> None:
        """Steps 1 and 2, package by package, the one with the fewest breaks first."""
        for path, mine in sorted(by_package.items(), key=lambda kv: len(kv[1])):
            if not packages[path].tested:
                continue
            coverage = self.map(packages[path], sorted({b.file for b in mine}))
            if coverage is None:
                self.report.notes.append(f'{path}: its tests do not build')
                continue
            tests = {b: coverage.reaching(b, self.sources[b.file]) for b in mine}
            self.say(f'{path}: {len(mine)} breaks, {sum(map(bool, tests.values()))} of them on lines its tests reach')

            def ask(b: Break, path: str = path, tests: dict[Break, set[str]] = tests) -> None:
                if tests[b]:
                    self.one(b, packages[path], tests[b])
                reached[b] = bool(tests[b])
            if not self.each(ask, mine):
                raise OutOfTime

    def beside(self, packages: dict[str, Package], by_package: dict[str, list[Break]], asked: dict[Break, list[str]]) -> None:
        """Step 3, the changed packages before those that import them, the nearest first."""
        order: dict[str, int] = {}
        for path in by_package:
            for place, p in enumerate(importers(packages, path)):
                if packages[p].tested:
                    order[p] = min(order.get(p, place), place)
        reach = {path: set(importers(packages, path)) for path in by_package}

        def ask(p: str) -> None:
            left = [b for path, mine in by_package.items() if p in reach[path] for b in mine
                    if b not in self.report.noticed and b not in self.report.skipped]
            for group in one_per_line(left):
                for b, by in self.together(packages[p], group).items():
                    self.report.noticed[b] = by
            for b in left:
                asked[b].append(p)
        if not self.each(ask, sorted(order, key=lambda p: (order[p], p))):
            raise OutOfTime


def importers(packages: dict[str, Package], path: str) -> list[str]:
    """path and every package that imports it, at any depth, tests' imports included: the nearest first."""
    by: dict[str, list[str]] = defaultdict(list)
    for p in packages.values():
        for i in p.imports:
            by[i].append(p.path)
    out, seen = [path], {path}
    for p in out:
        for q in sorted(by[p]):
            if q not in seen:
                seen.add(q)
                out.append(q)
    return out


def bound(b: Break) -> bool:
    """A break that moves a bound by one: often no value ever sits on it, so it can be the same program."""
    return b.old in BOUNDS


def words(report: Report, breaks: int, took: float, others: Sequence[str]) -> str:
    """The report as Markdown."""
    came_to = f'{len(report.unnoticed)} of {breaks} breaks went unnoticed'
    if report.failed:
        came_to = 'the report could not be made'
    elif breaks and not report.noticed and not report.unnoticed:
        came_to = f'none of {breaks} breaks was tried'
    out = [f'### Changed Go lines: {came_to}', '',
           'Each line of `canon/go` this change adds was broken in one place at a time (`==` to `!=`, `&&` to `||`, `return true` to '
           '`return false`), and the tests that could notice were run. This is a report: it fails nothing.', '',
           f'{len(report.noticed)} noticed, {len(report.unnoticed)} unnoticed, {len(report.skipped)} not tried, in {took:.0f} s.', '']

    def rows(title: str, found: dict[Break, str]) -> None:
        if found:
            out.extend([f'**{title}**', '', '| Line | Break | Code | |', '|---|---|---|---|'])
            for b, why in sorted(found.items(), key=lambda kv: (kv[0].file, kv[0].line)):
                cells = (f'{GO_ROOT}/{b.file}:{b.line}', f'`{b.old}` to `{b.new}`', f'`{b.text.strip()[:110]}`', why)
                out.append('| ' + ' | '.join(c.replace('|', '\\|') for c in cells) + ' |')
            out.append('')
    rows('No test notices these', {b: w for b, w in report.unnoticed.items() if not bound(b)})
    rows('Nor these, which move a bound by one and may be the same program', {b: w for b, w in report.unnoticed.items() if bound(b)})
    rows('Not tried', report.skipped)
    if others:
        out.extend(['**Go files outside `canon/go`, never tried here:** ' + ', '.join(others), ''])
    out.extend(f'- {note}' for note in report.notes)
    return '\n'.join(out) + '\n'


def gate() -> object:
    """canon/go/tools/check.py: its pinned toolchain and the environment its tests run in."""
    spec = importlib.util.spec_from_file_location('frostline_go_check', REPO / GO_ROOT / 'tools/check.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def changed(base: str) -> tuple[list[Break], list[str]]:
    """The breaks of the Go lines added since the merge base with base, and the changed Go files that are not canon/go's."""
    start = git('merge-base', 'HEAD', base).strip()
    breaks, others = [], []
    for path, lines in sorted(added_lines(git('diff', '-U0', '-M', '--no-ext-diff', '--no-color', start, '--', '*.go')).items()):
        rel = path.removeprefix(GO_ROOT + '/')
        if path.endswith('_test.go') or '/testdata/' in path or '/vendor/' in path:
            continue
        source = (REPO / path).read_text(errors='replace')
        if rel == path:
            others.append(path)
        elif not re.search(r'^// Code generated .* DO NOT EDIT\.$', source[:4096], re.M):
            breaks += breaks_of(rel, source, lines)
    return breaks, others


def try_all(breaks: Sequence[Break], seconds: float, jobs: int) -> Report:
    """The breaks tried with the gate's own toolchain; what it takes to get that is part of the seconds."""
    end = time.monotonic() + seconds
    check = gate()
    cache = check.cache_dir(os.environ)
    env = check.go_env(check.toolchain(cache))
    env['FROSTLINE_TEST_TSC'] = str(check.typescript_compiler(cache, check.host_name()))
    with tempfile.TemporaryDirectory(prefix='flcl-') as scratch:
        go = Go(REPO / GO_ROOT, env, end - time.monotonic(), Path(scratch))
        return Check(go, jobs, lambda text: print(text, flush=True)).run(breaks)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n', 1)[0])
    ap.add_argument('--base', default='origin/main', help='compare with the merge base of this ref (default origin/main)')
    ap.add_argument('--seconds', type=float, default=180, help='stop trying breaks after this long (default 180)')
    ap.add_argument('--jobs', type=int, default=len(os.sched_getaffinity(0)), help='builds and test binaries at once (default: the CPUs)')
    args = ap.parse_args(argv)
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        ap.error('this runs deliberately broken code with your own home folder and systemd session, so it runs in CI only: '
                 'read the report of the pull request')
    began = time.monotonic()
    breaks: list[Break] = []
    others: list[str] = []
    try:
        breaks, others = changed(args.base)
        if breaks:
            report = try_all(breaks, args.seconds - (time.monotonic() - began), args.jobs)
        else:
            report = Report(notes=['No line of Go code this can break was added.'])
    except (Exception, SystemExit) as e:   # a report is never why a pull request is red
        traceback.print_exc()
        report = Report(skipped=dict.fromkeys(breaks, 'the report could not be made'), failed=True,
                        notes=[f'{type(e).__name__}: {e}'.replace('\n', ' ')])
    text = words(report, len(breaks), time.monotonic() - began, others)
    print(text)
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary, 'a') as out:
            out.write(text)
        real = [b for b in report.unnoticed if not bound(b)] + [b for b in report.unnoticed if bound(b)]
        for b in real[:ANNOTATIONS]:
            print(f'::warning file={GO_ROOT}/{b.file},line={b.line},title=No test notices this break::'
                  f'{b.old} to {b.new}: {report.unnoticed[b]}'.replace('\n', ' '))
    return 0


if __name__ == '__main__':
    sys.exit(main())
