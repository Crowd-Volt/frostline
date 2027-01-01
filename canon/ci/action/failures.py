#!/usr/bin/env python3
"""The failed tests of JUnit files, for the two places where a reviewer looks first.

    failures.py notes LABEL FILE          one line of markdown for each failed test, for the job summary and the comment
    failures.py annotations FILE...       GitHub's `::error file=...,line=...::` lines, which put each failure on its line in the pull request

XCTest and Swift Testing name the file of a failure as the machine that built the tests knew it. GitHub wants the name inside the repository, so the
name is cut to the part that the checkout (GITHUB_WORKSPACE) has. A failure that names no line stands where its test begins, and says so. One whose file
cannot be told for certain is reported without a line: on a wrong line it would be worse than on none. The files are not the action's own, so names and messages are data: escaped, cut short, never run."""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import NamedTuple
from xml.etree import ElementTree

MAX_FILE = 64 << 20
NOTES = 10         # failed tests named in the summary for each run
ANNOTATIONS = 10   # GitHub shows no more errors than this of one step
REASON = 300       # characters of a reason in the summary
MESSAGE = 1000     # and in an annotation
MAX_ENTRIES = 200_000   # files and folders looked at for a file that is known by its name alone
# "/Users/runner/work/App/App/Tests/CartTests.swift:42: XCTAssertEqual failed", "CartTests.swift:9:5: Expectation failed"
PLACE = re.compile(r'(?P<path>[^\n:]*[^\s:/][^\n:/]*\.(?:swift|mm?|c|cc|cpp|h)):(?P<line>\d{1,7})(?::(?P<column>\d{1,5}))?: (?P<text>.*)', re.S)
NO_PLACE = re.compile(r'<unknown>:0: ')   # XCTest's own word for it: of a phone's program it can tell the line of an assertion, not that of a call that failed
OF_OTHERS = frozenset(('.build', 'DerivedData', 'SourcePackages', 'node_modules', 'Pods', 'Carthage'))   # folders with other people's sources
MADE = frozenset(('build', 'Build'))
MAX_SOURCE = 1 << 20
BEGINS = '\n(this is where the test begins: the line that failed is not known)'
TESTS = re.compile(r'\bimport (?:XCTest|Testing)\b|XCTestCase\b')


def md_text(text: str) -> str:
    """text as markdown that shows it as typed: md.sh's md_text, which says why each mark is there"""
    out = ''.join('\\' + c if c in '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~' and c != '@' else c for c in text.translate({10: ' ', 13: ' ', 9: ' '}))
    out = out.replace('@', '@&#8203;').replace('\\#', '\\#&#8203;').replace('\\$', '&#8203;\\$&#8203;')
    for gh in ('GH', 'Gh', 'gH', 'gh'):
        out = out.replace(gh + '\\-', gh + '\\-&#8203;')
    return out


class Failure(NamedTuple):
    """One failed test: its class and name, and what it said, each reason as it stands in the file"""
    case: str
    reasons: list[str]
    flaky: bool = False   # it passed when it ran again


class Place(NamedTuple):
    path: str
    line: int
    column: int | None = None
    begin: bool = False   # not where it failed, which is not known, but where the test begins


def failed(file: Path) -> list[Failure]:
    """the testcases of a JUnit file that have a failure, an error, or a failure before they passed; none when the file cannot be read"""
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_FILE:
            return []
        text = file.read_bytes().decode('utf-8-sig')
        if '<!DOCTYPE' in text or '\0' in text:   # no entities: report.py's rule
            return []
        root = ElementTree.fromstring(text)
    except (OSError, UnicodeDecodeError, ElementTree.ParseError):
        return []
    found = []
    for case in root.iter('testcase'):
        bad = case.find('failure')
        if bad is None:
            bad = case.find('error')
        if bad is not None:
            found.append(Failure(name_of(case), reasons(bad)))
        elif (bad := case.find('flakyFailure')) is not None:
            found.append(Failure(name_of(case), reasons(bad), flaky=True))
    return found


def name_of(case: ElementTree.Element) -> str:
    """Class/test as `--only` takes it; a flow, whose class is its file, by its name alone"""
    name, group = case.get('name') or '?', case.get('classname') or ''
    return name if not group or group.endswith(('.yaml', '.yml')) else '%s/%s' % (group, name)


def reasons(bad: ElementTree.Element) -> list[str]:
    """What the test said. The text of a failure has a line for each failed assertion, and the message is the first of them; other texts, as that of
    a flow, are about the run, and there the message is the reason."""
    message, text = (bad.get('message') or '').strip(), (bad.text or '').strip()
    lines = [line for line in text.splitlines() if PLACE.fullmatch(line) or NO_PLACE.match(line)]
    if lines:
        return lines
    if message in ('', 'crashed'):
        return [text or message or 'it said nothing']
    return [message]


class Checkout:
    """The files of the repository, to find there what the build machine called by another path"""
    def __init__(self, root: str | None, repository: str | None):
        self.root = Path(os.path.realpath(root)) if root and os.path.isabs(root) and os.path.isdir(root) else None
        self.repository = (repository or '').rpartition('/')[2]
        self.names: dict[str, list[str]] | None = None
        self.tests: dict[str, str] | None = None

    def has(self, path: str) -> bool:
        """whether PATH is a file inside the checkout, and not by way of a link that leads out of it"""
        if self.root is None:
            return False
        real = os.path.realpath(self.root / path)
        return real.startswith(str(self.root) + os.sep) and os.path.isfile(real)

    def cut(self, path: str) -> str | None:
        """PATH as the repository names it, or None when that is not certain"""
        parts = [part for part in path.split('/') if part and part != '.']
        if '..' in parts or OF_OTHERS & set(parts[:-1]):
            return None
        for at in range(len(parts) - 1):   # the longest end of the path that the checkout has; a name alone could be any file
            if self.has(tail := '/'.join(parts[at:])):
                return tail
        if self.repository and path.startswith('/'):   # a job without a checkout, and a build on a runner of GitHub's: /Users/runner/work/App/App/...
            for at in range(len(parts) - 3):
                if parts[at] == 'work' and parts[at + 1] == parts[at + 2] == self.repository:
                    return '/'.join(parts[at + 3:]) if self.root is None or not self.sources() else None
        return self.only(parts[-1]) if parts else None

    def sources(self) -> dict[str, list[str]]:
        """the source files of the checkout, by their names"""
        if self.names is None:
            self.names = {}
            left = MAX_ENTRIES
            for folder, folders, files in os.walk(self.root) if self.root else ():
                folders[:] = sorted(one for one in folders if one not in OF_OTHERS | MADE and not one.startswith('.'))
                left -= len(folders) + len(files)
                if left < 0:   # a name that is seen once may be there twice: say nothing
                    self.names = {}
                    break
                for one in files:
                    if one.endswith(('.swift', '.m', '.mm')):
                        self.names.setdefault(one, []).append(os.path.relpath(os.path.join(folder, one), self.root))
        return self.names

    def only(self, name: str) -> str | None:
        """the one source file of the checkout with this NAME: Swift Testing says no more than that"""
        found = self.sources().get(name, [])
        return found[0] if len(found) == 1 and self.has(found[0]) else None

    def declared(self, case: str) -> Place | None:
        """where the test CASE begins, when one place alone can be meant"""
        if self.tests is None:
            self.tests = {}
            for path in (one for many in self.sources().values() for one in many if self.has(one)):
                file = Path(os.path.realpath(self.root / path)) if self.root else Path(path)
                try:
                    text = file.read_text(errors='replace') if file.stat().st_size <= MAX_SOURCE else ''
                except OSError:
                    continue
                if TESTS.search(text):
                    self.tests[path] = text
        group, _, name = case.rpartition('/')
        if name.endswith(')') and not re.search(r'[./]', group):   # Module/test(): a Swift test in no suite
            group = ''
        group, name = re.split(r'[./]', group)[-1], re.sub(r'\(.*', '', name, flags=re.S)
        if not re.fullmatch(r'\w+', name):   # a test that has a title in place of its name
            return None
        test = re.compile(r'(?:\bfunc\s+|-\s*\(\s*void\s*\)\s*)%s\b' % re.escape(name))
        kind = re.compile(r'(?:\b(?:class|struct|actor|enum|extension)\s+(?:\w+\.)*|@implementation\s+)%s\b' % re.escape(group))
        found = [Place(path, text.count('\n', 0, at.start()) + 1, begin=True) for path, text in self.tests.items()
                 if group in ('', 'SwiftTesting') or kind.search(text) for at in test.finditer(text)]
        return found[0] if len(found) == 1 else None

    def place(self, case: str, reason: str) -> tuple[Place | None, str]:
        """where the test CASE failed for this REASON, and the reason without that; a file that is not the repository's stays in the words by its name"""
        said = PLACE.fullmatch(reason)
        if not said:
            return self.declared(case), NO_PLACE.sub('', reason, count=1) if NO_PLACE.match(reason) else reason
        path, line = self.cut(said['path'].strip()), int(said['line'])
        if path is None or line < 1:
            return None, '%s:%d: %s' % (said['path'].strip().rpartition('/')[2], line, said['text'])
        return Place(path, line, int(said['column']) if said['column'] else None), said['text']


    def told(self, case: str, reason: str) -> str:
        """REASON of the test CASE in one line for a reader of markdown, and where it happened: `3 is not 2 (Tests/CartTests.swift:12)`"""
        place, text = self.place(case, reason)
        return md_text(shorter(' '.join(text.split()), REASON)) + (' (%s)' % md_text('%s:%d' % (place.path, place.line)) if place else '')


def shorter(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 3].rstrip() + '...'


def notes(label: str, found: list[Failure], checkout: Checkout) -> Iterator[str]:
    """`- LABEL: Class/test failed: reason (file:line)`, LABEL being markdown already"""
    found = sorted(found, key=lambda one: one.flaky)
    for one in found[:NOTES]:
        more = len(one.reasons) - 1
        yield '- %s: %s %s: %s%s' % (label, md_text(one.case), 'is flaky, it passed when it ran again' if one.flaky else 'failed', checkout.told(one.case, one.reasons[0]), ', and %d more' % more if more else '')
    if len(found) > NOTES:
        yield '- %s: and %d more: the JUnit file has them all' % (label, len(found) - NOTES)


def data(text: str) -> str:
    """as the data of a workflow command: GitHub's own three escapes, without which a line break would begin a command of the test's"""
    return text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def value(text: str) -> str:
    """as one of its properties"""
    return data(text).replace(':', '%3A').replace(',', '%2C')


def command(kind: str, case: str, place: Place | None, text: str) -> str:
    """GitHub's line for one annotation: KIND is error or warning"""
    where = {} if place is None else {'file': place.path, 'line': str(place.line), **({'col': str(place.column)} if place.column else {})}
    return '::%s %s::%s' % (kind, ','.join('%s=%s' % (key, value(said)) for key, said in {**where, 'title': shorter(case, 200)}.items()), data(shorter(text, MESSAGE) + (BEGINS if place and place.begin else '')))


def annotations(found: list[Failure], checkout: Checkout) -> Iterator[str]:
    """At most ANNOTATIONS errors: the first reason of every test before the second one of any. As many warnings for the flaky ones"""
    if again := [one for one in found if one.flaky]:
        yield from annotations([one for one in found if not one.flaky], checkout)
        for one in again[:ANNOTATIONS]:
            place, text = checkout.place(one.case, one.reasons[0] if one.reasons else 'it failed')
            yield command('warning', one.case, place, 'flaky, it passed when it ran again: ' + text)
        return
    rows, seen = [], set()
    for turn in range(max((len(one.reasons) for one in found), default=0)):
        for one in found:
            if turn < len(one.reasons):
                place, text = checkout.place(one.case, one.reasons[turn])
                if (one.case, place, text) not in seen:   # an assertion in a loop says the same many times
                    seen.add((one.case, place, text))
                    rows.append((one.case, place, text))
    for case, place, text in rows[:ANNOTATIONS]:
        yield command('error', case, place, text)
    if len(rows) > ANNOTATIONS:
        yield 'GitHub shows %d errors of one step: %d more stand in the JUnit files' % (ANNOTATIONS, len(rows) - ANNOTATIONS)


def main(argv: list[str], env: Mapping[str, str]) -> int:
    checkout = Checkout(env.get('GITHUB_WORKSPACE'), env.get('GITHUB_REPOSITORY'))
    if len(argv) == 3 and argv[0] == 'notes':
        lines = notes(argv[1], failed(Path(argv[2])), checkout)
    elif len(argv) > 1 and argv[0] == 'annotations':
        lines = annotations([one for file in argv[1:] for one in failed(Path(file))], checkout)
    else:
        print('failures: notes LABEL FILE, or annotations FILE...', file=sys.stderr)
        return 2
    for line in lines:
        print(line.encode('utf-8', 'replace').decode('utf-8'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:], os.environ))
