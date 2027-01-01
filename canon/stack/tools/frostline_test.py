#!/usr/bin/env python3
"""canon4.9 H11: `frostline test` building blocks (XCTest without a Mac, xcodebuild test-without-building emulation).

Ported from lab 3 verdict24 (patches 0169/0174: tools/xct_prepare.py, xct_hostcfg.py, xct_drive4.sh, xct_loop4.sh,
xct_agg.py). The launch itself is an ordinary frostline session: launch.py --xct selects the XCTest runner
(runner/xct-run.py, the XCTest entry point) and additions-xct; the DisplayHost app child is the test host
(hosted bundle: XCTestBundlePath + libXCTestBundleInject in the child-only env, P82) or the xctest agent (logic bundle).

  prepare(xctestrun, target)  -> per-target input dir (receipt kind frostline-xctest-host-input) + config.json
  watch(app_run, ...)         -> writes app_run/xct-stop when the suite finished, a test hung or no suite line appeared
  started(app_run)            -> tests that started in one iteration (the relaunch skip list grows by these)
  aggregate(iterations)       -> per-test results over the relaunch iterations (a test counts once, where it started;
                                 started with no result line = crashed)
  junit(summary)              -> JUnit XML text
"""
import errno, hashlib, itertools, json, mmap, os, plistlib, re, shutil, stat, subprocess, time
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape, quoteattr

import sys   # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as FC   # noqa: E402  canon4.11 H13: one resolver
import frostline_openat as OA   # noqa: E402  SEC-H2: app_run is a guest write root
from frostline_errors import Step  # noqa: E402


def _xct_stop(app_run: Path) -> None:
    """app_run/xct-stop as a new empty file renamed over the name by the run folder's fd: a link or FIFO the app put there is replaced,
    never followed (Path.touch opened it through the link and updated the target)"""
    OA.write_beneath(app_run, Path(app_run) / 'xct-stop', b'')
APPS_ROOT = FC.resolve(export=False).apps   # an import exports nothing: the CLI that imports it already did (frostline_core._enter_cli)
STACK = Path(__file__).resolve().parent.parent
HELPER_JSON = STACK / 'xct' / 'helper.json'
DROP_ENV = {'OS_ACTIVITY_DT_MODE'}   # os_log to stderr; canon runs OS_ACTIVITY_MODE=disable
XCTEST_LOADER = 'libXCTestBundleInject.dylib'   # Apple's: loads XCTest and the test bundle into the app that hosts them
# what an app that does the loader's work itself has to name somewhere: XCTest or its libraries, its entry points, a test bundle
OWN_XCTEST = (b'XCTest.framework', b'libXCTest', b'XCTestSuite', b'XCTestDriver', b'.xctest')
DARWIN = '/Volumes/SystemRoot'       # host path as the Darwin side sees it (lab 3: dyld_sim and the skip file)
SUITE_DONE = re.compile(r"^Test Suite '(All tests|Selected tests)' (passed|failed) at", re.M)
CASE = re.compile(r"Test Case '-\[(\S+) (\S+)\]' (started|passed|failed|skipped)(?: \((\d+(?:\.\d+)?) seconds\))?")
SUITE_BEGUN = re.compile(r"^Test Suite '(?:All tests|Selected tests)' started at", re.M)
WORSE = ('passed', 'skipped', 'failed')   # of two results of one test in one start the later in this row counts
FAILURE = re.compile(r"^(\S+:\d+|/[^\n:]*:\d+): error: -\[(\S+) (\S+)\] : (.*)$", re.M)
# Match top-level XCTest activities. Nested diagnostics are indented further after the timestamp.
XCT_EVENT = re.compile('|'.join((CASE.pattern, FAILURE.pattern, r'^ +t = +[0-9.]+s (\S.*)$')), re.M)
ST_RUN = re.compile(r'Test run with (\d+) tests? (?:in \d+ suites? )?(passed|failed) after')
# Swift Testing console lines (swift-testing ConsoleOutputRecorder): "<sym> Test name() passed after 0.004 seconds.",
# "... failed after ...", "... skipped", "... recorded an issue at File.swift:12:3: ...", "Test run started."
# lab 3 v46: a parameterized test's result line reads "Test name(arg:) with 2 test cases passed after ..." (it was never matched,
# so parameterized tests were not counted at all); its per-case lines ("Test case passing 1 argument ...") are not tests.
# lab 3 v58 (L3-0324): a test with a display name (@Test("Title is ...")) prints it quoted: `Test "Title is ..." with 3 test cases
# passed`; those lines did not match (the name had to end in ')'), so such tests were never counted (MEASURED: NetNewsWire 5 of 6)
# lab 3 v62 (L3-0336): a display name may itself contain '"' (`Test "key=Jefe, data="what do you want for nothing?"" passed`,
# MEASURED in NetNewsWire RSCore): the quoted name runs lazily to the '"' that the rest of the result line follows; it was
# `"[^"]*"`, so such a test had no result and was missing from the JUnit and the count
ST_NAME = r'(\S.*?\)|"[^\n]*?")'
# "passed after 1 seconds with [1 warning and ]1 known issue." = Xcode's expected failure (x86sim 78ea857a #211, GPL-3.0-or-later,
# reimplemented). A parameterized test stays passed: only verbose output prints the per-case lines that would show every case
# had one. Wording as read in swift-testing: NEEDS A MAC CONFIRMATION RUN.
ST_CASE = re.compile(r"^\S* ?Test (?!case passing )" + ST_NAME + r"(?: with (\d+) test cases?)? (passed|failed|skipped)"
                     r"(?: after (\d+(?:\.\d+)?) seconds)?(?: with (?:\d+ warnings? and )?(\d+) known issues?)?", re.M)
ST_ISSUE = re.compile(r"^\S* ?Test " + ST_NAME + r" recorded an issue(?: with \d+ arguments? .+?)? at ([^\n:]*(?:\.\w+|<unknown>):\d+(?::\d+)?):? (.*)$", re.M)
ST_START = re.compile(r"Test run started\.")
# lab 3 v46: Swift Testing prints "◇ Test name() started." for each test (hosted runs too); a started test with no result line
# is open. Activity = any XCTest case/suite line or Swift Testing test line (the hang stop's clock).
ST_TEST_START = re.compile(r"^\S* ?Test (?!case passing )" + ST_NAME + r" started\.$", re.M)
ACTIVITY = re.compile(r"^(?:frostline-swift \{|Test Case '|Test Suite '|\S* ?Test (?:\S.*?\)|\"[^\n]*?\") (?:started\.|passed|failed|skipped|recorded an issue|with \d+ test cases?))", re.M)
# lab 3 v62 (L3-0336): a result line glued to text the test process wrote without a newline (ImageIO's
# `sysctlbyname for kern.hv_vmm_present failed with status -1✔ Test x() passed after 0.140 seconds.`, MEASURED in NetNewsWire
# RSCore and Images) did not start a line, so the test counted as started without a result (crashed). logs() puts a newline
# before every Swift Testing symbol + " Test " and every "Test Case '-[" / "Test Suite '" that does not start a line. The
# symbols are swift-testing's Event.Symbol (Unicode forms, plus the SF Symbols private-use plane): ◇ ➜ ✔ ✘ ⚠ ↳ ⎙ ±.
ST_SYMBOL = '[\u25C7\u279C\u2714\u2718\u26A0\u21B3\u2399\u00B1\U00100000-\U0010FFFF]\uFE0E?'
GLUED = re.compile(r"(?<=[^\n])(?=" + ST_SYMBOL + r" Test |frostline-swift \{|Test Case '-\[|Test Suite '[^'\n]+' (?:started|passed|failed) at)")


def test_plan_env(t: Mapping[str, Any]) -> dict[str, str]:
    """a test target's EnvironmentVariables then TestingEnvironmentVariables, without DROP_ENV and without the loader keys
    the runner owns (core-438, review of D253 P1: a test plan must not replace the device's checked darlingserver, and the
    hosted route hands child_env to the app child's mldr directly)"""
    env = {k: v for k, v in (t.get('EnvironmentVariables') or {}).items() if k not in DROP_ENV}
    env.update(t.get('TestingEnvironmentVariables') or {})
    return {k: v for k, v in env.items() if not k.startswith('__mldr_')}


def unglue(txt):
    return GLUED.sub('\n', txt)


SUITE_START = re.compile(r"^Test Suite '([^']+)' started at", re.M)
SUITE_END = re.compile(r"^Test Suite '([^']+)' (?:passed|failed) at", re.M)


def open_class(txt):
    """lab 3 v58 (L3-0320): the test class whose suite started last and never ended, when no test case started in it after
    that: the process died in the class's setUp/tearDown (outside a test case), so a relaunch that skips only started tests
    would die there again. None when the last open suite is the bundle's or a run's ("All tests", "*.xctest")."""
    starts = [(m.start(), m.group(1)) for m in SUITE_START.finditer(txt)]
    ended = {m.group(1) for m in SUITE_END.finditer(txt)}
    for pos, name in reversed(starts):
        if name in ended:
            continue
        if name in ('All tests', 'Selected tests') or name.endswith('.xctest'):
            return None
        after = txt[pos:]
        cases = [c for c, m, r, _ in CASE.findall(after) if r == 'started']
        if not cases or all(c.rsplit('.', 1)[-1] != name.rsplit('.', 1)[-1] for c in cases):
            return name
        return None
    return None


SWIFT = re.compile(r'^frostline-swift (\{.*\})$', re.M)   # xctconfig2.m, 4.


class SwiftTest:
    """one Swift test in one start of the app: its lines and those of its cases put together"""

    def __init__(self, cls: str, name: str) -> None:
        self.cls, self.name = cls, name
        self.open: set[int] = set()   # the numbers that began and did not end
        self.cases = self.known = 0
        self.seconds = 0.0
        self.skipped, self.failures, self.warnings = '', list[str](), list[str]()
        self.ended = False
        self.suite = ''   # set for a suite that was left out as a whole: its full name

    @property
    def id(self) -> str:
        """as XCTest takes it in a list of tests: Module.Suite/test(), and a test in no suite by its name alone"""
        return f'{self.cls}/{self.name}' if '.' in self.cls else self.name

    @property
    def result(self) -> str:
        if self.failures:
            return 'failed'
        return 'skipped' if self.skipped else 'expected_failure' if self.known and not self.cases else 'passed'

    def row(self, it: Mapping[str, Any], result: str) -> dict[str, Any]:
        return {'class': self.cls, 'name': self.name, 'result': result, 'seconds': None if result == 'crashed' else round(self.seconds, 6), 'iteration': it['name'],
                'stop': it.get('stop'), 'framework': 'swift-testing', **({'known_issues': self.known} if self.known else {}),
                **({'failures': self.failures[:8]} if self.failures else {}), **({'warnings': self.warnings[:8]} if self.warnings else {}), **({'skipped_why': self.skipped} if self.skipped.strip() else {})}


class SwiftRun:
    """What XCTest told of the Swift tests of one start, by their full names. None of it is there when this XCTest has no such reports: the console's lines count then."""

    def __init__(self, txt: str) -> None:
        self.tests: dict[tuple[str, str], SwiftTest] = {}
        self.outside: list[str] = []   # issues of no test: a detached task's
        self.begun = self.done = self.lost = 0
        self.refused, self.share, self.module = '', None, ''
        self.known_elsewhere: list[str] = []   # names of the console with a known issue that no one test here has
        numbers: dict[int, SwiftTest] = {}
        for line in SWIFT.findall(txt):
            try:
                said = json.loads(line)
                self._take(said, said['e'], numbers)
            except (ValueError, KeyError, TypeError, AttributeError):   # a test may print such a line too
                self.lost += 1
        suites = {t.cls for t in self.tests.values() if not t.suite}
        for key, one in list(self.tests.items()):   # its tests have rows of their own
            if one.suite and any(x == one.suite or x.startswith(one.suite + '/') for x in suites):
                del self.tests[key]
        for name, _, result, _, known in ST_CASE.findall(txt):   # XCTest hands no known issue on (MEASURED): the console alone has them, by the function's name or the title
            if known and result == 'passed':
                named = [t for t in self.tests.values() if t.name == name]
                if len(named) == 1:
                    named[0].known = named[0].known or int(known)
                else:
                    self.known_elsewhere.append(name)

    def _take(self, said: dict[str, Any], event: str, numbers: dict[int, SwiftTest]) -> None:
        if event == 'names':
            self.module = str(said['module'])
        elif event == 'run':
            self.begun += 1
        elif event == 'ran':
            self.done += 1
            self.refused = self.refused or ('' if said['ok'] or not said['text'] else str(said['text']))
        elif event == 'part':
            self.share = self.share or {'of': int(said['of']), 'mine': int(said['mine'])}
        elif event == 'lost':
            self.lost += 1
        elif event == 'test' or event == 'skip' and not said['n']:
            path = '/'.join(map(str, said['in']))
            name = str(said.get('name') or '')
            if not name:   # a whole suite is left out
                outer, _, name = path.rpartition('/')
                path = outer
            cls = '.'.join(filter(None, (self.module, path))) or 'SwiftTesting'
            test = self.tests.setdefault((cls, name), SwiftTest(cls, name))
            if event == 'skip':
                test.suite = '.'.join(filter(None, (self.module, '/'.join(map(str, said['in'])))))
                test.skipped, test.ended = str(said['text']) or ' ', True
                return
            numbers[int(said['n'])] = test
            test.open.add(int(said['n']))
            test.cases += bool(said['case'])
        elif event == 'end':
            test = numbers[int(said['n'])]
            test.open.discard(int(said['n']))
            test.ended, test.seconds = True, max(test.seconds, float(said['s']))
        elif event in ('issue', 'known', 'skip', 'warning'):
            text = ' '.join(filter(None, map(str.strip, str(said['text']).splitlines())))   # a reason is one line of the JUnit file
            if said.get('file'):
                text = f"{said['file']}:{int(said['line'])}: {text}"
            if not said['n']:
                if event == 'issue':
                    self.outside.append(text)
                return
            test = numbers[int(said['n'])]
            if event == 'issue':
                test.failures.append(text)
            elif event == 'warning':   # no failure, as in Xcode: a failed XCTAssert in a Swift test is one, unless SWIFT_TESTING_XCTEST_INTEROP_MODE says otherwise
                test.warnings.append(text)
            elif event == 'known':
                test.known += 1
            else:
                test.skipped = text or ' '

    def open(self) -> list[SwiftTest]:
        return [t for t in self.tests.values() if t.open]

    def finished(self) -> bool:
        return self.done >= self.begun


def swift_run(txt: str) -> SwiftRun | None:
    """the reports of this start, or None when there are none (or none of a test, although the console has some: this XCTest reports in another way)"""
    if 'frostline-swift {' not in txt:
        return None
    run = SwiftRun(txt)
    return run if run.begun and (run.tests or run.outside or run.refused or not ST_CASE.search(txt)) else None


def st_begun(txt: str) -> bool:
    run = swift_run(txt)
    return bool(run.tests or not run.finished()) if run else bool(ST_START.search(txt))


def st_open(txt):
    """lab 3 v46: Swift Testing tests that started and have no result line yet, in start order."""
    if run := swift_run(txt):
        return [t.id for t in run.open()]
    done = {m[0] for m in ST_CASE.findall(txt)}
    return [nm for nm in dict.fromkeys(ST_TEST_START.findall(txt)) if nm not in done]


def st_incomplete(txt):
    """lab 3 v46: a Swift Testing run started and its "Test run with N tests" line never came."""
    if run := swift_run(txt):
        return not run.finished()
    return bool(ST_START.search(txt)) and not ST_RUN.search(txt)


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def _entries(root):
    out = []
    for p in sorted(root.rglob('*')):
        st = p.lstat(); e = {'path': str(p.relative_to(root)), 'mode': stat.S_IMODE(st.st_mode)}
        if stat.S_ISLNK(st.st_mode):
            e.update(kind='symlink', target=os.readlink(p))
        elif stat.S_ISDIR(st.st_mode):
            e.update(kind='directory')
        else:
            e.update(kind='file', bytes=st.st_size, sha256=sha(p))
        out.append(e)
    return out


def _copy(src, dst):
    # hard links when the products are on the same filesystem (unchanged bytes), else a plain copy
    r = subprocess.run(['cp', '-al', str(src), str(dst)], capture_output=True)
    if r.returncode:   # canon4.10: cp -al leaves a partial tree (e.g. EXDEV across mounts); copy afresh, not into it
        shutil.rmtree(dst, ignore_errors=True)
        subprocess.run(['cp', '-a', str(src), str(dst)], check=True)
    for p in sorted(Path(dst).rglob('._*')) if Path(dst).is_dir() else []:   # canon4.10: macOS AppleDouble files are not product content
        if p.is_file() or p.is_symlink():
            p.unlink()


def _target(target: dict[str, Any]) -> dict[str, Any]:
    for key in ('BlueprintName', 'TestBundlePath'):
        if not isinstance(target.get(key), str) or not target[key]:
            raise TestProductError(f'{key} must be a nonempty string')
    for key in ('TestHostPath', 'UITargetAppPath', 'TestHostBundleIdentifier'):
        if key in target and not isinstance(target[key], str):
            raise TestProductError(f'{key} must be a string')
    for key in ('OnlyTestIdentifiers', 'SkipTestIdentifiers', 'CommandLineArguments'):
        if key in target and (not isinstance(target[key], list)
                              or not all(isinstance(value, str) for value in target[key])):
            raise TestProductError(f'{key} must be a list of strings')
    return target


def _targets(plist: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if 'TestConfigurations' in plist:    # FormatVersion 2
        configs = plist['TestConfigurations']
        if not isinstance(configs, list):
            raise TestProductError('TestConfigurations must be a list')
        for config in configs:
            if not isinstance(config, dict) or not isinstance(config.get('TestTargets', []), list):
                raise TestProductError('invalid test configuration')
            for target in config.get('TestTargets', []):
                if not isinstance(target, dict):
                    raise TestProductError('invalid test target')
                yield _target(target)
    else:                                # FormatVersion 1: one dict per target
        for key, target in plist.items():
            if isinstance(target, dict) and 'TestBundlePath' in target:
                yield _target(dict(target, BlueprintName=target.get('BlueprintName', key)))


# Bounds apply before parsers allocate from bundle-controlled metadata.
MAX_TEST_PLIST = 1 << 20
MAX_TEST_BINARY = 128 << 20


class TestProductError(ValueError):
    """Malformed or unsafe metadata from an XCTest products directory."""


def _open_product(root: Path, path: Path, flags: int) -> int:
    from frostline_openat import openat2 as _openat2

    try:
        rel = path.relative_to(root)
    except ValueError as error:
        raise TestProductError('test product leaves its root') from error
    if '..' in rel.parts or '..' in root.parts or '\0' in str(rel) or '\0' in str(root):
        raise TestProductError('invalid test product path')
    ceiling = os.open('/', os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        anchor = _openat2(ceiling, str(root.relative_to('/')), os.O_PATH | os.O_DIRECTORY)
        if anchor is None:
            raise TestProductError('test product lookup requires openat2')
        try:
            fd = _openat2(anchor, str(rel), flags)
            if fd is None:
                raise TestProductError('test product lookup requires openat2')
            return fd
        finally:
            os.close(anchor)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.EXDEV, errno.ENOTDIR):
            raise TestProductError('test product lookup crossed a link or left its root') from error
        raise
    finally:
        os.close(ceiling)


def _read_product(root: Path, path: Path, limit: int) -> bytes:
    with os.fdopen(_open_product(root, path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise TestProductError('test product must be a regular file')
        if info.st_size > limit:
            raise TestProductError('test product exceeds its size limit')
        data = src.read(limit + 1)
    if len(data) > limit:
        raise TestProductError('test product exceeds its size limit')
    return data


def _decode_product_plist(data: bytes) -> dict[str, Any]:
    try:
        value = plistlib.loads(data)
    except (ValueError, TypeError, IndexError, AttributeError, _st.error, RecursionError, ExpatError) as error:
        raise TestProductError('malformed test product plist') from error
    if not isinstance(value, dict):
        raise TestProductError('test product plist must be a dictionary')
    return value


def _product_plist(root: Path, path: Path) -> dict[str, Any]:
    return _decode_product_plist(_read_product(root, path, MAX_TEST_PLIST))


def _product_exists(root: Path, path: Path) -> bool:
    try:
        os.close(_open_product(root, path, os.O_PATH))
    except FileNotFoundError:
        return False
    return True


def _resolve(root: Path, path: str) -> tuple[Path, str]:
    """Resolve an Xcode products path, including the flattened layout."""
    rel = path.split('__TESTROOT__/', 1)[1] if '__TESTROOT__/' in path else path
    if not rel:
        raise FileNotFoundError('no test product path supplied')
    relative = Path(rel)
    if relative.is_absolute() or '..' in relative.parts or relative == Path('.'):
        raise TestProductError('invalid test product path')
    parent = '' if relative.parent == Path('.') else str(relative.parent)
    for cand in (root / relative, root / relative.name):
        if _product_exists(root, cand):
            return cand, parent
    raise FileNotFoundError('%s: not under %s' % (path, root))


# lab 2 C155: the tests of a bundle without running it (`frostline test --list`): XCTestCase subclasses and their test methods from
# the bundle's Objective-C metadata, as XCTest discovers them at run time (+[XCTestCase testInvocations]: instance methods named
# test*, no arguments; Swift `throws` / `async` tests appear as test<X>AndReturnError: / test<X>WithCompletionHandler: and are
# reported as test<X>). Static and read-only: works for UI and unit bundles on any host, no device. Swift Testing (@Test) is not
# ObjC metadata and is not listed.
import struct as _st

MAX_MACHO_COMMANDS = 4096
MAX_MACHO_ENTRIES = 200_000
MAX_MACHO_SYMBOL_BYTES = 4096


def _macho_string(data: bytes, start: int, end: int) -> str:
    if start >= end:
        raise TestProductError('Mach-O string starts outside its table')
    terminator = data.find(b'\0', start, min(end, start + MAX_MACHO_SYMBOL_BYTES))
    if terminator < 0:
        raise TestProductError('unterminated or oversized Mach-O string')
    return data[start:terminator].decode('utf-8', 'replace')


def _macho_slice(data: bytes) -> bytes:
    if len(data) < 32:
        raise TestProductError('not a 64-bit Mach-O')
    magic = _st.unpack_from('>I', data)[0]
    if magic in (0xcafebabe, 0xcafebabf):
        count = _st.unpack_from('>I', data, 4)[0]
        layout, stride = ('>iiQQ', 32) if magic == 0xcafebabf else ('>iiII', 20)
        table_end = 8 + count * stride
        if count > 64 or table_end > len(data):
            raise TestProductError('invalid Mach-O architecture table')
        for i in range(count):
            cpu, _sub, offset, size = _st.unpack_from(layout, data, 8 + i * stride)
            if cpu == 0x0100000c:
                if offset < table_end or size < 32 or offset + size > len(data):
                    raise TestProductError('invalid Mach-O architecture slice')
                data = data[offset:offset + size]
                break
        else:
            raise TestProductError('no arm64 slice')
    if _st.unpack_from('<I', data)[0] != 0xfeedfacf:
        raise TestProductError('not a 64-bit Mach-O')
    return data


class _MachO:
    def __init__(self, data):
        d = self.d = _macho_slice(data)
        ncmds, command_bytes = _st.unpack_from('<II', d, 16)
        off, end = 32, 32 + command_bytes
        if ncmds > MAX_MACHO_COMMANDS or ncmds * 8 > command_bytes or end > len(d):
            raise TestProductError('invalid Mach-O load command table')
        self.segs, self.sects, self.base = [], {}, None
        chained = dyinfo = None
        for _ in range(ncmds):
            if off + 8 > end:
                raise TestProductError('truncated Mach-O load command')
            cmd, size = _st.unpack_from('<II', d, off)
            if size < 8 or off + size > end:
                raise TestProductError('invalid Mach-O load command size')
            if cmd == 0x19:   # LC_SEGMENT_64
                if size < 72:
                    raise TestProductError('truncated Mach-O segment')
                name = d[off + 8:off + 24].split(b'\0')[0].decode('ascii', 'replace')
                vm, vms, fo, fs = _st.unpack_from('<QQQQ', d, off + 24)
                nsect = _st.unpack_from('<I', d, off + 64)[0]
                if nsect > (size - 72) // 80 or fo + fs > len(d):
                    raise TestProductError('invalid Mach-O segment bounds')
                self.segs.append((vm, vms, fo, fs, name))
                if fo == 0 and fs and self.base is None:
                    self.base = vm
                for k in range(nsect):
                    so = off + 72 + k * 80
                    sn = d[so:so + 16].split(b'\0')[0].decode('ascii', 'replace'); gn = d[so + 16:so + 32].split(b'\0')[0].decode('ascii', 'replace')
                    addr, ssize = _st.unpack_from('<QQ', d, so + 32); sofs = _st.unpack_from('<I', d, so + 48)[0]
                    self.sects.setdefault(sn, []).append((gn, addr, ssize, sofs))
            elif cmd == 0x80000034:   # LC_DYLD_CHAINED_FIXUPS
                if size < 16:
                    raise TestProductError('truncated Mach-O fixup command')
                chained = _st.unpack_from('<II', d, off + 8)
            elif cmd in (0x22, 0x80000022):   # LC_DYLD_INFO(_ONLY)
                if size < 48:
                    raise TestProductError('truncated Mach-O bind command')
                dyinfo = _st.unpack_from('<IIIIIIIIII', d, off + 8)
            off += size
        if off != end:
            raise TestProductError('invalid Mach-O load command table size')
        self.base = self.base or 0
        self.fmt, self.imports, self.binds = None, [], {}
        self.strings: dict[int, str] = {}
        self.string_bytes_left = 8 * MAX_TEST_PLIST
        if chained:
            self._chained(*chained)
        elif dyinfo:
            for boff, bsize in ((dyinfo[2], dyinfo[3]), (dyinfo[4], dyinfo[5]), (dyinfo[6], dyinfo[7])):
                if bsize:
                    self._binds(boff, bsize)

    def fileoff(self, vm):
        for a, sz, fo, fs, _n in self.segs:
            if a <= vm < a + min(sz, fs):
                return fo + (vm - a)
        return None

    def u64(self, vm):
        o = self.fileoff(vm)
        return None if o is None or o + 8 > len(self.d) else _st.unpack_from('<Q', self.d, o)[0]

    def cstr(self, vm):
        o = self.fileoff(vm)
        if o is None:
            return None
        if o not in self.strings:
            value = _macho_string(self.d, o, len(self.d))
            self.string_bytes_left -= len(value) + 1
            if self.string_bytes_left < 0:
                raise TestProductError('Mach-O strings exceed their budget')
            self.strings[o] = value
        return self.strings[o]

    def _chained(self, doff: int, dsize: int) -> None:
        d = self.d
        end = doff + dsize
        if dsize < 28 or end > len(d):
            raise TestProductError('invalid Mach-O fixup bounds')
        version, starts, imports, symbols, count, ifmt, sfmt = _st.unpack_from('<IIIIIII', d, doff)
        stride = {1: 4, 2: 8, 3: 16}.get(ifmt, 0)
        if (version or sfmt or not stride or count > MAX_MACHO_ENTRIES or
                starts < 28 or starts + 4 > dsize or imports < 28 or imports + count * stride > symbols or symbols > dsize):
            raise TestProductError('invalid Mach-O fixup table')
        segc = _st.unpack_from('<I', d, doff + starts)[0]
        if segc > len(self.segs) or starts + 4 + 4 * segc > dsize:
            raise TestProductError('invalid Mach-O fixup segment table')
        for i in range(segc):
            so = _st.unpack_from('<I', d, doff + starts + 4 + 4 * i)[0]
            if so:
                if starts + so + 8 > dsize:
                    raise TestProductError('invalid Mach-O fixup segment')
                self.fmt = _st.unpack_from('<H', d, doff + starts + so + 6)[0]; break
        names: dict[int, str] = {}
        total = 0
        for i in range(count):
            if ifmt == 3:
                v = _st.unpack_from('<Q', d, doff + imports + stride * i)[0]; noff = v >> 32
            else:
                v = _st.unpack_from('<I', d, doff + imports + stride * i)[0]; noff = v >> 9
            name = names.get(noff)
            if name is None:
                name = _macho_string(d, doff + symbols + noff, end)
                total += len(name)
                if total > MAX_TEST_PLIST * 8:
                    raise TestProductError('Mach-O import names exceed their budget')
                names[noff] = name
            self.imports.append(name)

    def _binds(self, boff, bsize):
        d, i, end = self.d, boff, boff + bsize
        if end > len(d) or bsize > 8 * MAX_TEST_PLIST:
            raise TestProductError('invalid Mach-O bind table size')
        sym, ptr = None, 0
        def uleb(i):
            r = 0
            for sh in range(0, 64, 7):
                if i >= end:
                    break
                b = d[i]; i += 1; r |= (b & 0x7f) << sh
                if not b & 0x80 and r.bit_length() <= 64:
                    return r, i
            raise TestProductError('invalid Mach-O bind integer')
        remaining = MAX_MACHO_ENTRIES - len(self.binds)
        while i < end:
            b = d[i]; i += 1; op, imm = b & 0xf0, b & 0x0f
            if op == 0x00:
                continue
            if op in (0x10, 0x30, 0x50):
                continue
            if op == 0x20:
                _, i = uleb(i)
            elif op == 0x40:
                sym = _macho_string(d, i, end)
                self.string_bytes_left -= len(sym) + 1
                if self.string_bytes_left < 0:
                    raise TestProductError('Mach-O bind names exceed their budget')
                i = d.index(b'\0', i, min(end, i + MAX_MACHO_SYMBOL_BYTES)) + 1
            elif op == 0x60:
                _, i = uleb(i)
            elif op == 0x70:
                off, i = uleb(i); ptr = self.segs[imm][0] + off if imm < len(self.segs) else 0
            elif op == 0x80:
                off, i = uleb(i); ptr = (ptr + off) & 0xffffffffffffffff
            elif op == 0x90:
                remaining -= 1
                if remaining < 0:
                    raise TestProductError('Mach-O binds exceed their budget')
                self.binds[ptr] = sym; ptr += 8
            elif op == 0xa0:
                remaining -= 1
                if remaining < 0:
                    raise TestProductError('Mach-O binds exceed their budget')
                self.binds[ptr] = sym; off, i = uleb(i); ptr += 8 + off
            elif op == 0xb0:
                remaining -= 1
                if remaining < 0:
                    raise TestProductError('Mach-O binds exceed their budget')
                self.binds[ptr] = sym; ptr += 8 + imm * 8
            elif op == 0xc0:
                cnt, i = uleb(i); skip, i = uleb(i)
                remaining -= cnt
                if remaining < 0:
                    raise TestProductError('Mach-O binds exceed their budget')
                for _ in range(cnt):
                    self.binds[ptr] = sym; ptr += 8 + skip
            else:
                break

    def ptr(self, vm):
        """(local vmaddr, None) or (None, imported symbol) for the pointer stored at vm."""
        v = self.u64(vm)
        if v is None:
            return None, None
        if self.fmt in (2, 6):   # DYLD_CHAINED_PTR_64 / _64_OFFSET
            if v >> 63:
                o = v & 0xffffff
                return None, self.imports[o] if o < len(self.imports) else '?'
            t = v & 0xfffffffff
            return (self.base + t if self.fmt == 6 else t), None
        if self.fmt is not None:
            raise ValueError('unsupported chained pointer format %d' % self.fmt)
        if vm in self.binds:
            return None, self.binds[vm]
        return (v or None), None

    def section(self, name):
        for gn, addr, size, offset in self.sects.get(name, []):
            if gn.startswith('__DATA'):
                if (size % 8 or size // 8 > MAX_MACHO_ENTRIES or offset + size > len(self.d)
                        or (size and (self.fileoff(addr) != offset or self.fileoff(addr + size - 1) != offset + size - 1))):
                    raise TestProductError('invalid Mach-O Objective-C section bounds')
                return addr, size
        return None, 0


def _swift_class_name(n):
    """_TtC<len><module><len><name> -> name (XCTest's identifier for a Swift test class); ObjC names unchanged."""
    m = re.fullmatch(r'_TtC(\d+)(.*)', n or '')
    if not m:
        return n
    rest = m.group(2)[int(m.group(1)):]
    m2 = re.fullmatch(r'(\d+)(.*)', rest)
    return m2.group(2)[:int(m2.group(1))] if m2 else n


# class methods by which a test class chooses its tests itself: what it runs is known only when it runs (a base class that hides its own
# tests, a class that makes one test per case of a table)
OWN_SUITE = {'defaultTestSuite', 'testInvocations'}


class ClassKinds:
    """classes of a bundle that a name alone does not settle: own choose their tests themselves (OWN_SUITE); open_ended are those and the ones
    whose parent is in another library, so only a run says all of their tests; same_name are two or more classes of one name in several modules"""

    def __init__(self) -> None:
        self.own: set[str] = set()
        self.open_ended: set[str] = set()
        self.same_name: set[str] = set()


def _bundle_tests(mo: _MachO, kinds: ClassKinds | None = None) -> dict[str, list[str]]:
    """{class: its test methods}, a method of two classes of one name twice. kinds takes the names of the special ones"""
    kinds = kinds or ClassKinds()
    addr, size = mo.section('__objc_classlist')
    classes: dict[int, dict[str, Any]] = {}

    methods_left = MAX_MACHO_ENTRIES
    def methods(meth_p):
        nonlocal methods_left
        names = []
        if not meth_p:
            return names
        o = mo.fileoff(meth_p)
        if o is None:
            return names
        if o + 8 > len(mo.d):
            raise TestProductError('truncated Mach-O Objective-C method list')
        ent, cnt = _st.unpack_from('<II', mo.d, o)
        rel, esz = bool(ent & 0x80000000), ent & 0xfffc
        methods_left -= cnt
        end = o + 8 + esz * cnt
        if (methods_left < 0 or esz < (12 if rel else 24) or end > len(mo.d)
                or mo.fileoff(meth_p + end - o - 1) != end - 1):
            raise TestProductError('invalid Mach-O Objective-C method list')
        for k in range(cnt):
            e = meth_p + 8 + k * esz
            if rel:
                roff, toff = _st.unpack_from('<ii', mo.d, o + 8 + k * esz)
                sel_p, _ = mo.ptr(e + roff)
                type_p = e + 4 + toff
            else:
                sel_p, _ = mo.ptr(e)
                type_p, _ = mo.ptr(e + 8)
            names.append((mo.cstr(sel_p) if sel_p else None, (mo.cstr(type_p) if type_p else None) or ''))
        return names

    def own_suite(cls: int) -> bool:
        """whether the class itself (its metaclass's methods) says which tests it has"""
        meta, _ = mo.ptr(cls)
        data, _ = mo.ptr(meta + 32) if meta else (None, None)
        ro = (data or 0) & 0x00007ffffffffff8
        meth_p, _ = mo.ptr(ro + 32) if ro else (None, None)
        return any(sel in OWN_SUITE for sel, _ in methods(meth_p))

    for i in range(0, size if addr else 0, 8):
        cls, _ = mo.ptr(addr + i)
        if not cls:
            continue
        sup_local, sup_ext = mo.ptr(cls + 8)
        data, _ = mo.ptr(cls + 32)
        ro = (data or 0) & 0x00007ffffffffff8
        if not ro:
            continue
        name_p, _ = mo.ptr(ro + 24)
        meth_p, _ = mo.ptr(ro + 32)
        classes[cls] = {'name': _swift_class_name(mo.cstr(name_p) if name_p else None), 'super': sup_local, 'super_ext': sup_ext,
                        'methods': {x for x in methods(meth_p) if x[0]}, 'own': own_suite(cls)}
    cat_addr, cat_size = mo.section('__objc_catlist')
    for i in range(0, cat_size if cat_addr else 0, 8):
        cat, _ = mo.ptr(cat_addr + i)
        if not cat:
            continue
        cls, _ = mo.ptr(cat + 8)        # category_t.cls (a classref to the class it attaches to)
        if not cls or cls not in classes:
            continue                    # a category on a class outside this image, or a non-listed class
        meth_p, _ = mo.ptr(cat + 16)    # category_t.instanceMethods (test methods are instance methods)
        classes[cls]['methods'].update(x for x in methods(meth_p) if x[0])
    def test_name(sel: str, types: str) -> str | None:
        if not sel.startswith('test'):
            return None
        if ':' not in sel:   # XCTest takes a method that returns nothing: a property named testUser is no test
            return sel if types[:1] in ('v', '') else None
        for suffix in ('AndReturnError:', 'WithCompletionHandler:'):
            if sel.endswith(suffix) and sel.count(':') == 1:
                return sel[:-len(suffix)]
        return None
    inherited_left = 8 * MAX_MACHO_ENTRIES
    def chain(c):
        nonlocal inherited_left
        seen, out = set(), []
        while c in classes and c not in seen:
            inherited_left -= 1
            if inherited_left < 0:
                raise TestProductError('Mach-O class hierarchy exceeds its budget')
            seen.add(c); out.append(c); nxt = classes[c]['super']
            if nxt in classes:
                c = nxt
            else:
                return out, classes[c]['super_ext'] or ''
        return out, ''
    result: dict[str, list[str]] = {}
    for c, info in classes.items():
        line, ext = chain(c)
        name = info['name']
        if isinstance(name, str) and name and (
                any(classes[a]['own'] for a in line) or ext and not ext.endswith(('_$_XCTestCase', '_$_NSObject', 'SwiftObject'))):
            kinds.open_ended.add(name)
        if not ext.endswith('OBJC_CLASS_$_XCTestCase') or not isinstance(name, str) or not name:
            continue
        tests: set[str] = set()
        for a in line:   # inherited test methods run in the subclass too
            methods_here = classes[a]['methods']
            inherited_left -= len(methods_here)
            if inherited_left < 0:
                raise TestProductError('Mach-O inherited methods exceed their budget')
            for sel, types in methods_here:
                t = test_name(sel, types)
                if t:
                    tests.add(t)
        if tests:
            if name in result:
                kinds.same_name.add(name)
            result[name] = sorted([*result.get(name, ()), *tests])
            if any(classes[a]['own'] for a in line):
                kinds.own.add(name)
    return result


def _test_binary(data: bytes, kinds: ClassKinds | None = None) -> tuple[dict[str, list[str]], bool]:
    try:
        binary = _MachO(data)
        return _bundle_tests(binary, kinds), '__swift5_tests' in binary.sects
    except TestProductError:
        raise
    except (ValueError, IndexError, TypeError, _st.error) as error:
        raise TestProductError('malformed test executable') from error


def without_module(name: str) -> str:
    """Module.Class/test as the static list has it: Class/test"""
    cls, sep, test = name.partition('/')
    return cls.rsplit('.', 1)[-1] + sep + test


def list_tests(xctestrun: str | Path, target: str | None = None, named: Iterable[str] | None = None) -> dict[str, Any]:
    """C155: `frostline test --list`: every test identifier (Class/method) of one target of an .xctestrun, and the subset its
    OnlyTestIdentifiers/SkipTestIdentifiers select (an identifier is Class or Class/method, as in the .xctestrun). named: the identifiers of --only, in place of OnlyTestIdentifiers."""
    xctestrun = Path(xctestrun).absolute(); root = xctestrun.parent
    targets_in_file = list(_targets(_product_plist(root, xctestrun)))
    ts = targets_in_file
    if target:
        ts = [t for t in ts if t['BlueprintName'] == target]
    configurations = len(ts)
    if len(ts) > 1 and len({(t['BlueprintName'], t['TestBundlePath']) for t in ts}) == 1:
        ts = ts[:1]   # one target repeated by test-plan configurations (same bundle): the first one's selection
    if len(ts) != 1:
        raise TestProductError('choose one target with --target: %s' % ', '.join(sorted({t['BlueprintName'] for t in targets_in_file})))
    t = ts[0]
    raw = t['TestBundlePath']
    if raw.startswith('__TESTHOST__/'):   # inside the host app (Xcode's layout), or flattened next to the .xctestrun
        try:
            host, _ = _resolve(root, t.get('TestHostPath', ''))
            relative = Path(raw.split('__TESTHOST__/', 1)[1])
            if relative.is_absolute() or '..' in relative.parts:
                raise TestProductError('invalid test bundle path')
            cand = host / relative
            bundle = cand if _product_exists(root, cand) else _resolve(root, raw.rsplit('/', 1)[1])[0]
        except FileNotFoundError:
            bundle = _resolve(root, raw.rsplit('/', 1)[1])[0]
    else:
        bundle, _cfg = _resolve(root, raw)
    try:
        info = _product_plist(root, bundle / 'Info.plist')
    except FileNotFoundError:
        info = {}
    leaf = info.get('CFBundleExecutable', bundle.stem)
    if not isinstance(leaf, str) or not leaf or leaf in ('.', '..') or '/' in leaf:
        raise TestProductError('invalid test executable name')
    exe = bundle / leaf
    kinds = ClassKinds()
    data = _read_product(root, exe, MAX_TEST_BINARY)
    found, swift_testing = _test_binary(data, kinds)
    ids = []
    remaining = 8 * MAX_TEST_PLIST
    for c in sorted(found):
        for method in found[c]:
            remaining -= len(c) + len(method) + 1
            if remaining < 0:
                raise TestProductError('Mach-O test identifiers exceed their budget')
            ids.append('%s/%s' % (c, method))
    only, skip = list(named or t.get('OnlyTestIdentifiers') or []), list(t.get('SkipTestIdentifiers') or [])
    only_set, skip_set = set(map(without_module, only)), set(map(without_module, skip))
    chosen = [i for i in ids if (not only_set or i in only_set or i.split('/', 1)[0] in only_set)
              and i not in skip_set and i.split('/', 1)[0] not in skip_set]
    known = set(ids) | set(found)
    unknown = [x for x in only if without_module(x) not in known]
    if named and (wrong := [x for x in unknown if without_module(x).split('/', 1)[0] not in kinds.open_ended]):
        # Swift tests are listed only when they run: a test's name is taken as it is (no_such_swift_test looks afterwards), a suite's must be a type of the bundle
        wrong = [x for x in wrong if not (swift_testing and (x.endswith(')') or b'\0' + without_module(x).rsplit('/', 1)[-1].encode() + b'\0' in data))]
        if wrong:
            raise TestProductError(f"--only names no test of this bundle: {', '.join(wrong)[:300]} (--list shows them)")
    if named and (two := [x for x in only if without_module(x).split('/', 1)[0] in kinds.same_name]):
        # MEASURED on a device: Other.CartTests/testTotal ran the CartTests of the bundle's own module, and the run was green
        raise TestProductError(f"--only cannot tell two classes of one name apart, whatever module is named: {', '.join(two)[:300]}. Leave --only out")
    return {'target': t['BlueprintName'], 'ui': bool(t.get('IsUITestBundle')), 'bundle': str(bundle), 'count': len(ids),
            'classes': {c: len(found[c]) for c in sorted(found)}, 'tests': ids, 'selected_count': len(chosen), 'selected': chosen,
            'only_identifiers_unmatched': unknown, 'configurations': configurations,
            # the classes whose tests only a run can tell, and whether the .xctestrun chooses tests by name (what it does not name is left out)
            'own_suites': sorted(kinds.own), 'same_name_classes': sorted(kinds.same_name), 'only_named': bool(only_set),
            'swift_testing': swift_testing,   # @Test functions are listed only when they run (summary swift_testing_runs)
            'method': 'static: Objective-C metadata of the bundle (no device)'}


# no Swift Testing test is called this: with a Swift Testing name in the list, Testing.framework runs only what is named, which is none
NO_SWIFT_TESTING = 'FrostlineNoSuite/none()'
NO_XCTEST = 'FrostlineNoSuite/none'   # and no XCTest class this, for a part that has a share of the Swift tests alone


def classes_digest(listed: Mapping[str, Any]) -> str:
    """what a part of a bundle is a part of: its classes and the tests chosen in them"""
    return hashlib.sha256('\n'.join(listed['selected']).encode()).hexdigest()[:16]


def _numbers(text: str, count: int) -> set[int]:
    """"0-3,7" as {0, 1, 2, 3, 7}, each below count"""
    out: set[int] = set()
    for piece in filter(None, text.split(',')):
        first, _, last = piece.partition('-')
        if not first.isdigit() or not (last or first).isdigit() or not int(first) <= int(last or first) < count:
            raise TestProductError(f'--part names a class that is not in this bundle: {piece[:40]}')
        out.update(range(int(first), int(last or first) + 1))
    return out


def take_part(cfg: dict[str, Any], listed: Mapping[str, Any], part: str) -> list[str]:
    """Narrows cfg's selection to one part of the bundle, and answers its tests of the static list. PART is DIGEST:only:NUMBERS or
    DIGEST:not:NUMBERS, the numbers being places in the sorted classes of listed['selected'] (names would not fit into one call to the core for
    a bundle of a thousand classes). `only` runs these classes. `not` runs everything but these, so what the static list cannot name (Swift
    Testing, a class whose parent is in another library) runs there, and there alone. With :swift:K/N behind it the part runs the K-th of N
    shares of the Swift tests, and no other of them."""
    digest, _, rest = part.partition(':')
    kind, _, numbers = rest.partition(':')
    numbers, _, share = numbers.partition(':swift:')
    if share and not re.fullmatch(r'\d{1,3}/\d{1,3}', share):
        raise TestProductError('--part names no share of the Swift tests')
    if share:
        cfg['swift_part'] = share
    if digest != classes_digest(listed) or kind not in ('only', 'not'):
        raise TestProductError('--part is a part of other test products than these: run the whole split again on one build')
    methods: dict[str, list[str]] = {}
    for test in listed['selected']:
        methods.setdefault(test.split('/', 1)[0], []).append(test)
    names = sorted(methods)
    chosen = {names[i] for i in _numbers(numbers, len(names))}
    only = cfg.get('only_identifiers') or []
    if kind == 'not':
        # an .xctestrun that names its tests keeps the others: XCTest runs a test that both lists name nowhere
        cfg['skip_identifiers'] = [*(cfg.get('skip_identifiers') or []), *sorted(chosen)]
        if only:
            cfg['only_identifiers'] = [x for x in only if without_module(x).split('/', 1)[0] not in chosen]
            if not cfg['only_identifiers']:
                raise TestProductError('--part leaves no test of the .xctestrun')
        return [t for name in names if name not in chosen for t in methods[name]]
    if not chosen and not share:
        raise TestProductError('--part names no class')
    picked: list[str] = []
    for name in sorted(chosen):
        picked += [name] if not only or name in only else methods[name]
    cfg['only_identifiers'] = (picked or [NO_XCTEST]) if share else [*picked, NO_SWIFT_TESTING]
    return [t for name in sorted(chosen) for t in methods[name]]


def _hosted(t):
    """lab 4 t91: a test bundle that runs inside a host app. Xcode 27.2 writes a UI-test target with IsUITestBundle and
    IsXCTRunnerHostedTestBundle and no IsAppHostedTestBundle (MEASURED: ParityHarness, Mac batch 1); it was read as a logic test,
    and `frostline test` failed with "__TESTHOST__/PlugIns/<X>.xctest: not under <products>"."""
    return bool(t.get('IsAppHostedTestBundle') or t.get('IsXCTRunnerHostedTestBundle')
                or (t.get('IsUITestBundle') and t.get('TestHostPath')))


def _starts_its_own_tests(app: Path) -> bool:
    """an app that loads XCTest by itself names it, or a test bundle, in one of its own binaries. Its test bundles and Apple's
    own test libraries, which Xcode may copy beside them, do not count."""
    import frostline_exec as FX
    apples = {x + '.framework' for x in FX.TEST_FRAMEWORKS}
    for p in sorted(app.rglob('*')):
        parts = p.relative_to(app).parts
        if any(x.endswith('.xctest') or x.startswith('libXCTest') or x in apples for x in parts):
            continue
        if p.is_symlink() or not p.is_file() or p.stat().st_size < 4:
            continue
        with open(p, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if data[:4] in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe') and any(data.find(x) >= 0 for x in OWN_XCTEST):
                return True
    return False


def _load_xctest(t: Mapping[str, Any], env: dict[str, str], app: Path) -> dict[str, str]:
    """a test inside its app needs an entry that loads XCTest there: without it the app starts and no test ever does. A file without
    the entry gets it here, unless the file or the app may load XCTest in another way: that run stays as it is. Returns the words for
    test_note: under 'note' when the entry was added, under 'lacks' when it was not. The runner of a UI test loads XCTest by itself,
    also when a file written by hand does not call the bundle a UI test."""
    if not t.get('IsAppHostedTestBundle') or t.get('IsUITestBundle') or t.get('IsXCTRunnerHostedTestBundle'):
        return {}
    if t.get('UITargetAppPath') or str(t.get('TestHostPath') or '').endswith('-Runner.app'):
        return {}
    inserted = [x for x in env.get('DYLD_INSERT_LIBRARIES', '').split(':') if x]
    if any(x.rsplit('/', 1)[-1] == XCTEST_LOADER for x in inserted):
        return {}
    said = (f"the .xctestrun does not load XCTest into the app of {t['BlueprintName']}. Under TestingEnvironmentVariables it lacks "
            f"DYLD_INSERT_LIBRARIES = __PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/{XCTEST_LOADER}, which "
            "`xcodebuild build-for-testing` writes")
    if inserted or _starts_its_own_tests(app):
        return {'lacks': said}
    env['DYLD_INSERT_LIBRARIES'] = '@SIMROOT@/Developer/usr/lib/' + XCTEST_LOADER
    return {'note': said + '. This run added it'}


OWN_DOWN = 'test: the iteration is over'   # why _cmd_test's own `down` says it stops the phone
# commands that do nothing to a running phone: anything else that was done to it during a test may be why the test failed
READS = frozenset(('look', 'uitree', 'scene', 'expect', 'wait', 'logs', 'autopsy', 'status', 'doctor', 'record', 'report', 'net status', 'net probe',
                   'state list', 'state save', 'frame status', 'frame stats', 'device list', 'device release', 'device ask', 'test', 'gc'))
# and those that do only with these first words ('' = without any)
READ_WORDS = {'device camera': ('status',), 'device motion': ('status',), 'device bluetooth': ('status',), 'device keyboard': ('list',),
              'device conditions': ('', 'status', 'list'), 'device face-id': ('status',), 'device accessibility': ('',)}
MAY_HAVE_LANDED = frozenset(('outcome-unknown', 'timeout', 'device-failed'))   # errors that do not say that nothing reached the phone


def _only_read(verb: str, argv: list[Any], result: Mapping[str, Any]) -> bool:
    if verb == 'device clipboard':   # its words are not in the record (calllog.go): a read says which types it found
        return 'types' in result
    words = [str(x) for x in argv[len(verb.split()):] if not str(x).startswith(('--deadline', '--json'))]
    return verb in READS or (words[0] if words else '') in READ_WORDS.get(verb, ())


def _calls(run: str | None) -> list[str]:
    """the run's record of calls. A full one goes on in a new file, which begins with the old one's first line"""
    lines: list[str] = []
    for name in ('agent-calls.jsonl.1', 'agent-calls.jsonl') if run else ():
        try:
            more = (Path(str(run)) / name).read_text(errors='replace').splitlines()
        except OSError:
            continue
        lines += more[1:] if lines and more[:1] == lines[:1] else more
    return lines


def done_by_others(run: str | None) -> list[dict[str, Any]]:
    """what somebody else did to the phone while it ran the tests, from the run's record of calls: when, and which command. A command
    that reached nothing is left out, and so is what a command said: a typed text is nobody's business here. Who uses the phone by hand
    on a page (`frostline view`) takes hold of it first, and again while they do: one row. The page's own call, `live`, ends after the
    phone, mostly too late for this; when it is there it says how many inputs came."""
    rows: list[dict[str, Any]] = []
    for line in _calls(run):
        try:
            row = json.loads(line)
            argv, result = row['argv'], row['result']
            verb, inputs = str(result.get('cmd') or argv[0]), int(result.get('inputs') or 0)
            when = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(row['t']))
            landed = result.get('ok') is not False or result.get('injector') == 'done' or result.get('error') in MAY_HAVE_LANDED
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
            continue
        if verb == 'device hold':
            rows += [{'t': when, 'command': verb}] if landed and verb not in [x['command'] for x in rows] else []
        elif verb == 'live':
            rows += [{'t': when, 'command': verb, 'inputs': inputs}] if inputs else []
        elif landed and not _only_read(verb, argv, result) and not verb.startswith('_') and not any(OWN_DOWN in str(x) for x in argv):
            rows.append({'t': when, 'command': verb})
    return rows


def others_note(rows: list[dict[str, Any]]) -> str:
    """the words for the answer: which commands, how often, and when the first one came"""
    many: dict[str, int] = {}
    for x in rows:
        many[x['command']] = many.get(x['command'], 0) + x.get('inputs', 1)
    if not rows:
        return ''
    byhand = {'device hold': 'by hand on a page that shows it', 'live': f"{many.get('live')} inputs on such a page"}
    said = [byhand.get(c) or f'{n} x {c}' for c, n in many.items()]
    first = min(x['t'] for x in rows)
    return (f"while the tests ran, somebody else used this phone: {', '.join(said[:6])}{' and more' if len(said) > 6 else ''}, "
            f"since {first[11:-1]} UTC. done_by_others in summary.json has each one")


def test_note(cfg: Mapping[str, Any], run: int, twice: bool = False) -> str:
    """what the summary says of the products: an entry that prepare added, or, when no test ran, the one that is missing. twice: one
    start of the app ran the tests twice, which an entry of ours does when the app starts them too."""
    said = cfg.get('note') or ('' if run else cfg.get('lacks') or '')
    if twice and cfg.get('note'):
        said += '. The tests ran twice in one start: the app may start them by itself too'
    return said


def run_of(session: Mapping[str, Any] | None, iname: str) -> str | None:
    """the folder of the run a test started; none when somebody's `down` and `up` put another phone there meanwhile: its calls are its own"""
    return session.get('run') if session and session.get('id') == iname else None


def remarks(cfg: Mapping[str, Any], run: int, twice: bool, run_dirs: list[str | None]) -> dict[str, Any]:
    """the summary's note, and what others did to the phone meanwhile (the first 500), from the folders of the runs it is made of"""
    others = [x for d in run_dirs for x in done_by_others(d)]
    said = [x for x in (test_note(cfg, run, twice), others_note(others)) if x]
    return {'done_by_others': others[:500], 'note': '. '.join([*said[:1], *(x[0].upper() + x[1:] for x in said[1:])])}


def targets(xctestrun):
    path = Path(xctestrun).absolute()
    p = _product_plist(path.parent, path)
    return [{'name': t['BlueprintName'], 'hosted': _hosted(t),
             'bundle': t['TestBundlePath'].rsplit('/', 1)[1]} for t in _targets(p)]


def _app_test_fields(info: dict[str, Any]) -> tuple[str, str]:
    executable, identifier = info.get('CFBundleExecutable'), info.get('CFBundleIdentifier')
    if not isinstance(executable, str) or not executable or executable in ('.', '..') or '/' in executable:
        raise TestProductError('invalid test executable name')
    if not isinstance(identifier, str) or not identifier:
        raise TestProductError('invalid test bundle identifier')
    return executable, identifier


def prepare(xctestrun, target=None, platform=None):
    """One target of an .xctestrun -> (input dir, receipt sha256, config path, config)."""
    xctestrun = Path(xctestrun).absolute(); root = xctestrun.parent
    data = _read_product(root, xctestrun, MAX_TEST_PLIST)
    run_digest = hashlib.sha256(data).hexdigest()
    p = _decode_product_plist(data)
    ts = list(_targets(p))
    if target:
        ts = [t for t in ts if t['BlueprintName'] == target]
    if len(ts) != 1:
        raise ValueError('choose one target with --target: %s' % ', '.join(t['BlueprintName'] for t in _targets(p)))
    t = ts[0]; name = t['BlueprintName']; hosted = _hosted(t)
    bundle_leaf = t['TestBundlePath'].rsplit('/', 1)[1]
    key = hashlib.sha256(('%s|%s|%s' % (run_digest, name, xctestrun)).encode()).hexdigest()[:12]
    d = APPS_ROOT / ('xct-%s-%s' % (re.sub(r'[^0-9A-Za-z.-]', '_', name), key))
    if d.exists():
        shutil.rmtree(d)
    (d / 'expanded').mkdir(parents=True)
    assembled = False
    if hosted:
        try:
            host, cfgdir = _resolve(root, t['TestHostPath'])
        except FileNotFoundError:
            if not t.get('IsUITestBundle'):
                raise
            host = Path(platform or '') / 'Developer/Library/Xcode/Agents/XCTRunner.app'
            if not host.is_dir():
                raise FileNotFoundError('UI tests need derived Developer/Library/Xcode/Agents/XCTRunner.app; '
                                        'run the installer with --xctest-platform and a complete simulator platform')
            cfgdir = str(Path(t['TestHostPath'].replace('__TESTROOT__/', '')).parent)
            assembled = True
        app_name = host.name
        info = _product_plist(host if assembled else root, host / 'Info.plist')
        if assembled:
            info.update(CFBundleExecutable='XCTRunner', CFBundleName=name, CFBundleDisplayName=name)
        executable, bundle_id = _app_test_fields(info)
        _copy(host, d / 'expanded' / app_name)
        if assembled:
            dst = d / 'expanded' / app_name
            # Break the hard link before writing metadata. Platform and products stay immutable.
            info['CFBundleIdentifier'] = t.get('TestHostBundleIdentifier') or ('dev.frostline.' + re.sub(r'[^A-Za-z0-9.-]', '-', name) + '.xctrunner')
            bundle_id = info['CFBundleIdentifier']
            (dst / 'Info.plist').unlink()
            (dst / 'Info.plist').write_bytes(plistlib.dumps(info))
            raw = t['TestBundlePath'].replace('__TESTHOST__/', '')
            try:
                bundle, _ = _resolve(root, raw)
            except FileNotFoundError:
                bundle, _ = _resolve(root, bundle_leaf)
            plugins = dst / 'PlugIns'; plugins.mkdir(exist_ok=True)
            _copy(bundle, plugins / bundle_leaf)
            for extra in ['Frameworks', 'PackageFrameworks']:
                if (root / extra).is_dir():
                    dependencies = dst / extra
                    dependencies.mkdir(exist_ok=True)
                    for dependency in sorted((root / extra).iterdir()):
                        target_path = dependencies / dependency.name
                        if target_path.is_symlink() or target_path.is_file():
                            target_path.unlink()
                        elif target_path.exists():
                            shutil.rmtree(target_path)
                        _copy(dependency, target_path)
    else:
        bundle, cfgdir = _resolve(root, t['TestBundlePath'])
        test_root = bundle.parent
        app_name = cfgdir.rsplit('/', 1)[-1] if cfgdir else 'Debug-iphonesimulator'   # the logic test root
        executable = bundle_leaf + '/' + bundle_leaf[:-len('.xctest')]
        bundle_id = 'com.apple.dt.xctest.tool'
        dst = d / 'expanded' / app_name; dst.mkdir()
        _copy(bundle, dst / bundle_leaf)
        for extra in ['PackageFrameworks'] + [fw.name for fw in test_root.glob('*.framework')]:
            if (test_root / extra).exists():
                _copy(test_root / extra, dst / extra)
    # lab 2 C101: a UI test bundle (IsUITestBundle, an XCTRunner host) names its app under test (UITargetAppPath). It is copied
    # into the input beside the runner (target/<App>.app) and given to the runner's XCTest configuration (xctconfig2.m:
    # initializeForUITesting, targetApplicationPath, targetApplicationBundleID), as Xcode's test configuration does.
    ui_target = None
    if hosted and t.get('IsUITestBundle') and t.get('UITargetAppPath'):
        tgt, _ = _resolve(root, t['UITargetAppPath'])
        tinfo = _product_plist(root, tgt / 'Info.plist')
        (d / 'target').mkdir()
        _copy(tgt, d / 'target' / tgt.name)
        target_executable, target_id = _app_test_fields(tinfo)
        ui_target = {'app_name': tgt.name, 'bundle_id': target_id, 'executable': target_executable,
                     'path': str(d / 'target' / tgt.name), 'entries': _entries(d / 'target' / tgt.name)}
    receipt = {'kind': 'frostline-xctest-host-input', 'app_name': app_name, 'executable': executable, 'bundle_id': bundle_id,
               'xctestrun': str(xctestrun), 'xctestrun_sha256': run_digest, 'blueprint': name, 'hosted': hosted,
               'entries': _entries(d / 'expanded' / app_name)}
    if ui_target:
        receipt['ui_target'] = ui_target
    (d / 'receipt.json').write_text(json.dumps(receipt, indent=1) + '\n')
    tr = cfgdir or ''
    def plat(v):
        v = v.replace('__PLATFORMS__/iPhoneSimulator.platform', '@SIMROOT@')
        v = v.replace('__TESTROOT__/' + tr, '@APPDIR@' if hosted else '@APP@') if tr else v.replace('__TESTROOT__', '@APPDIR@' if hosted else '@APP@')
        return v.replace('__TESTHOST__', '@APP@')
    env = test_plan_env(t)
    ins = ':'.join(x for x in env.get('DYLD_INSERT_LIBRARIES', '').split(':') if x and not x.endswith('/libRPAC.dylib'))
    env.pop('DYLD_INSERT_LIBRARIES', None)
    if ins:
        env['DYLD_INSERT_LIBRARIES'] = ins
    env = {k: plat(v) for k, v in env.items()}
    remark = _load_xctest(t, env, d / 'expanded' / app_name)
    if assembled:
        for key, suffix in [('DYLD_FRAMEWORK_PATH', 'Developer/Library/Frameworks'),
                            ('DYLD_LIBRARY_PATH', 'Developer/usr/lib')]:
            paths = [x for x in env.get(key, '').split(':') if x]
            for path in ['@APP@/Frameworks', '@APP@/PackageFrameworks', '@SIMROOT@/' + suffix,
                         '@SIMROOT@/Developer/Library/PrivateFrameworks']:
                if path not in paths:
                    paths.append(path)
            env[key] = ':'.join(paths)
    cfg: dict[str, Any]
    if hosted:
        env['XCTestBundlePath'] = '@APP@/PlugIns/' + bundle_leaf
        if ui_target:   # lab 2 C101: the Darwin path of the copied target (host paths are seen under /Volumes/SystemRoot)
            env['FROSTLINE_XCT_UI_TARGET_PATH'] = DARWIN + ui_target['path']
            env['FROSTLINE_XCT_UI_TARGET_BUNDLE_ID'] = ui_target['bundle_id']
        cfg = {'mode': 'hosted', 'arguments': list(t.get('CommandLineArguments', [])), 'env': {}, 'child_env': env}
        if ui_target:
            cfg['ui_target'] = {k: ui_target[k] for k in ('app_name', 'bundle_id', 'executable', 'path')}
            if NO_STEP_PICTURES not in cfg['arguments']:
                cfg['arguments'] += [NO_STEP_PICTURES, 'YES']
    else:
        env = {k: v.replace('@APPDIR@', '@APP@') for k, v in env.items()}
        cfg = {'mode': 'logic', 'arguments': list(t.get('CommandLineArguments', [])) + ['@APP@/' + bundle_leaf], 'env': env, 'child_env': {}}
    cfg.update(blueprint=name, module=t.get('ProductModuleName'), skip_identifiers=t.get('SkipTestIdentifiers') or [],
               only_identifiers=t.get('OnlyTestIdentifiers') or [], app_receipt_sha256=sha(d / 'receipt.json'), input=str(d))
    cfg.update(remark)
    return d, cfg


def for_xctest(cfg: dict[str, Any], key: str) -> list[str]:
    """The names of cfg's KEY (only_identifiers, skip_identifiers) as XCTest gets them. Xcode writes a test into an .xctestrun without its
    module: Class/test, Suite/test(). XCTest honours some of those names only with the module in front (MEASURED on phones: a test of Swift
    Testing in a logic bundle, chosen or skipped, and one skipped method of a hosted Swift class: it ran although the file skips it). So each
    such name goes in with both spellings; one that fits nothing changes nothing. But a method that is chosen, Class/testA, goes in once: XCTest
    finds it without its module, and runs it once for each spelling that it is given (MEASURED)."""
    names, module = cfg.get(key) or [], cfg.get('module')
    once = re.compile(r'[^/]+/test[^/()]*') if key == 'only_identifiers' else None
    return [x for one in names for x in ([one, f'{module}.{one}'] if module and one and '.' not in one.split('/')[0] and not (once and once.fullmatch(one)) else [one])]


SWIFT_SERIAL = {'FROSTLINE_XCT_SWIFT_SERIAL': '1', 'SWT_EXPERIMENTAL_MAXIMUM_PARALLELIZATION_WIDTH': '1'}   # Swift tests one after the other


def shares_swift(platform: Path | None) -> bool:
    """whether this XCTest reports Swift tests by name, so that xctconfig2.m can share them out"""
    try:
        core = (Path(platform or '') / 'Developer/Library/PrivateFrameworks/XCTestCore.framework/XCTestCore').read_bytes()
    except OSError:
        return False
    return b'XCTReportingSessionTestReporter' in core and b'XCTTestEnumerationOptions' in core


def configure(cfg, skip_file):
    """lab 3 0174 xct_hostcfg + loop4 env: the configuration helper (sha-pinned) and the relaunch skip list."""
    helper = json.loads(HELPER_JSON.read_text())
    path = STACK / 'xct' / helper['dylib']
    assert sha(path) == helper['sha256'], 'XCTest configuration helper differs from its pin'
    cfg = json.loads(json.dumps(cfg))
    e = cfg['child_env'] if cfg['mode'] == 'hosted' else cfg['env']
    ins = [x for x in e.get('DYLD_INSERT_LIBRARIES', '').split(':') if x]
    if DARWIN + str(path) not in ins:
        ins.append(DARWIN + str(path))
    e['DYLD_INSERT_LIBRARIES'] = ':'.join(ins)
    e.setdefault('FROSTLINE_XCT_MODULE', cfg.get('module') or '')
    e['NSUnbufferedIO'] = 'YES'
    e['FROSTLINE_XCT_SKIP_FILE'] = DARWIN + str(skip_file)
    if cfg.get('swift_serial'):
        e.update(SWIFT_SERIAL)
    if cfg.get('swift_part'):
        e['FROSTLINE_XCT_SWIFT_PART'] = cfg['swift_part']
    if cfg.get('ui_target'):
        e['FROSTLINE_XCT_SCREENS'] = '@RUN@/' + SCREENS   # xctconfig2.m, 3.
    if cfg.get('profiles'):   # the app of a UI test gets both from xctconfig2.m
        e['LLVM_PROFILE_FILE'] = e['__XPC_LLVM_PROFILE_FILE'] = f'@RUN@/{PROFILES}/%m%c.profraw'
    if cfg.get('only_identifiers'):
        identifiers = cfg['only_identifiers']
        if not isinstance(identifiers, list) or not all(isinstance(x, str) and x and not any(c in x for c in '\r\n\0') for x in identifiers):
            raise ValueError('OnlyTestIdentifiers must contain nonempty single-line identifiers')
        only_file = Path(skip_file).with_name('only.txt')
        only_file.write_text('\n'.join(for_xctest(cfg, 'only_identifiers')) + '\n')
        e['FROSTLINE_XCT_ONLY_FILE'] = DARWIN + str(only_file)

    cfg['overrides'] = {'xctconfig_helper': {'path': str(path), 'sha256': helper['sha256']}, 'skip_file': str(skip_file)}
    return cfg


# XCTest takes a picture at every step of a UI test, for Xcode's report. Nothing here reads them, and they cost 40 % of the phone's processor time and a quarter of
# the test's (MEASURED, 15 taps). A target that passes the argument itself keeps its own value; the test's own screenshots are not touched.
NO_STEP_PICTURES = '-DisableDiagnosticScreenshots'
SCREENS = 'xct-screens'     # in the run's folder: N.png and N.txt, what was on the screen when a UI test failed
SCREEN = re.compile(r'^frostline-xctconfig screen (\d{1,3}) of -\[.+\]$', re.M)   # the test's own name for itself has no module: whose it is, its place among the tests' lines says
SCREEN_MAX = {'.png': 16 << 20, '.txt': 1 << 20}   # of one file
SCREENS_MAX = 64 << 20                             # of all of a run's


# Code coverage. The program itself counts in a file that it maps (%c), so a process that is killed, as the app of a UI test always is, has told all that it did. One
# file for each program or library (%m): a later start of the same one goes on counting in it.
PROFILES = 'profiles'             # in the run's folder
PROFILE = re.compile(r'[0-9_]{1,40}\.profraw')
PROFILES_MAX, PROFILES_MOST = 192 << 20, 400   # of all starts of one run, below what the core hands back


def counts_lines(products: Path) -> bool:
    """whether a program or library in PRODUCTS was built to count the lines that run (CLANG_COVERAGE_MAPPING): its load commands name the map"""
    for folder, _, names in os.walk(products):
        for name in names:
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                continue
            with path.open('rb') as f:
                if f.read(4) in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
                    f.seek(0)
                    with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
                        if image.find(b'__llvm_covmap') >= 0:
                            return True
    return False


def keep_profiles(summary: dict[str, Any], iterations: Iterable[Mapping[str, Any]], out: Path) -> None:
    """The counts that the programs of a run wrote, as coverage-N.profraw of OUT. What is left out is said: coverage that lacks a part looks like lines that no test reached."""
    import frostline_runs as FRU
    kept, left, missed = 0, PROFILES_MAX, 0
    for it in iterations:
        folder = Path(it.get('app_run') or '') / PROFILES
        try:   # the test may write here too: names of ours alone, and each file is read as its logs are
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            names = sorted(name for name in os.listdir(fd) if PROFILE.fullmatch(name))
        finally:
            os.close(fd)
        for name in names:
            data = FRU.read_guest_file(folder / name, left + 1)
            if not data or len(data) > left or kept == PROFILES_MOST:
                missed += 1
                continue
            kept, left = kept + 1, left - len(data)
            with open(out / f'coverage-{kept}.profraw', 'xb') as f:
                f.write(data)
    summary['profiles'] = kept
    said = f'the coverage is not whole: {missed} files of counts could not be kept (the most of one run: {PROFILES_MAX >> 20} MB)' if missed else '' if kept else 'no program of this run wrote its counts: there is no code coverage'
    if said:
        summary['note'] = '. '.join(filter(None, (summary.get('note'), said[0].upper() + said[1:] if summary.get('note') else said)))


def screens(iterations: Iterable[Mapping[str, Any]]) -> Iterator[tuple[tuple[str, str], str, bytes]]:
    """((class, test), '.png' or '.txt', bytes) for each file that a failed UI test left (xctconfig2.m). The app may write in that folder too: files are read as its logs are, and called by a number, never by a name of its own."""
    import frostline_runs as FRU
    left = SCREENS_MAX
    for it in iterations:
        txt = logs(it['app_run']) if it.get('app_run') else ''
        case, read = None, 0
        for said in SCREEN.finditer(txt):
            if cases := CASE.findall(txt, read, said.start()):
                case = (cases[-1][0], cases[-1][1]) if cases[-1][2] == 'started' else None
            read = said.end()
            if case is None:
                continue
            for kind, most in SCREEN_MAX.items():
                data = FRU.read_guest_file(Path(it['app_run']) / SCREENS / (said[1] + kind), min(most, left) + 1)
                if data and len(data) <= min(most, left) and (kind != '.png' or data.startswith(b'\x89PNG\r\n')):
                    left -= len(data)
                    yield case, kind, data


def open_case(txt: str) -> tuple[str, str] | None:
    """the XCTest test that started last and has no result: it hangs, or its process is gone"""
    cases = CASE.findall(txt)
    return (cases[-1][0], cases[-1][1]) if cases and cases[-1][2] == 'started' else None


def keep_screens(summary: dict[str, Any], iterations: Iterable[Mapping[str, Any]], out: Path, looks: Iterable[tuple[tuple[str, str], str, bytes]] = ()) -> None:
    """The pictures and lists of elements of the tests that did not pass, as files of OUT, and their names in the tests' rows: `picture`, `elements`.
    LOOKS: those that the host took of a test that never ended. A test that has no picture all the same is counted in the summary's note."""
    rows = {(t['class'], t['name']): t for t in summary['tests'] if t['result'] in ('failed', 'crashed', 'flaky')}
    for case, kind, data in itertools.chain(screens(iterations), looks):
        row, key = rows.get(case), 'picture' if kind == '.png' else 'elements'
        if row is None or key in row:   # it passed after all, or there is one of its first failure
            continue
        stem = 'failed-' + re.sub(r'[^0-9A-Za-z_.-]', '_', f"{case[0].rsplit('.', 1)[-1]}.{case[1]}")[:120]
        name, n = stem + kind, 1
        while (out / name).exists():   # one name in two modules
            n += 1
            name = f'{stem}-{n}{kind}'
        with open(out / name, 'xb') as f:
            f.write(data)
        row[key] = name
    if bare := sum('picture' not in t for t in rows.values()):
        said = f'{bare} of the {len(rows)} tests that did not pass have no picture (the most that is kept: 50 tests a launch, {SCREENS_MAX >> 20} MB a run)'
        summary['note'] = '. '.join(filter(None, (summary.get('note'), said[0].upper() + said[1:] if summary.get('note') else said)))


TEST_LOG_MAX = 32 << 20   # each of the app's stdout.log and stderr.log, from its end (gc keeps 16 MiB of a finished one)


def logs(app_run):
    import frostline_runs as FRU  # the app's own logs: no link, no FIFO, bounded (SEC-2516 F3)
    return unglue(''.join(FRU.read_guest_file(Path(app_run) / n, TEST_LOG_MAX, tail=True).decode('utf-8', 'replace')
                          for n in ('stdout.log', 'stderr.log')))


def st_seen(txt):
    """lab 3 v62 (L3-0337): Swift Testing tests that started or reported in one iteration (relaunch progress: Swift Testing
    tests are not in the skip list, so a relaunch that reached tests no earlier iteration reached made progress)."""
    if run := swift_run(txt):
        return {t.id for t in run.tests.values()}
    return set(ST_TEST_START.findall(txt)) | {m[0] for m in ST_CASE.findall(txt)}


CHILD = re.compile(r'launched actual-child pid=(\d+)')


def _proc_start(pid):
    """lab 3 0233: (start time) of a live, non-zombie process, else None."""
    try:
        stat = Path('/proc/%d/stat' % pid).read_text()
    except OSError:
        return None
    rest = stat.rsplit(')', 1)[-1].split()
    return None if rest[0] in ('Z', 'X', 'x') else rest[19]


CASES_DONE_GRACE_S = 30.0   # every selected case has its result and nothing else was logged this long: the suite is over


def _selected_cases(expect: list[str] | None) -> set[tuple[str, str]] | None:
    """{(class, method)} of an explicit selection of XCTest cases (Class/method), or None when it names more than that"""
    out = set()
    for item in expect or ():
        cls, sep, method = str(item).rpartition('/')
        if not sep or not cls or not method:
            return None
        out.add((cls.rsplit('.', 1)[-1], method))
    return out or None


def cases_done(txt: str, wanted: set[tuple[str, str]] | None) -> bool:
    """every case of `wanted` has a passed/failed/skipped line, and none is open (REVIEW r8: a UI test passed and its
    screenshot was captured, but no `Test Suite 'All tests' passed` line came, so the run waited out its bound)"""
    if not wanted or st_begun(txt):
        return False
    done = {(c.rsplit('.', 1)[-1], m) for c, m, state, _ in CASE.findall(txt) if state != 'started'}
    return wanted <= done


def watch(app_run, alive, bound, test_hang=150, stall=240, log=None, *, launch_failed=None, expect: list[str] | None = None,
          session: dict | None = None, last_look: Callable[[], None] | None = None):
    """Watch until the suite ends or its launch, process, or deadline stops it. expect: the explicit selection (Class/method)
    when there is one; once every one of those has its result and CASES_DONE_GRACE_S has passed with no other test line, the
    suite is over even when XCTest never printed its closing line. session: the device's record, which says whose numbers its log has. last_look: called before a
    device is stopped whose test never ended."""
    def stopped(why: str) -> str:
        if last_look:
            last_look()
        _xct_stop(app_run)
        return why
    import frostline_runs as FRU
    here = lambda number: FRU.numbered_here(session, number) if session else number   # noqa: E731
    app_run = Path(app_run); last, last_t, launched = None, time.time(), None
    child, child_start, gone = None, None, None
    wanted, done_at = _selected_cases(expect), None
    while time.time() < bound:
        txt = logs(app_run)
        if launched is None and 'launched actual-child' in txt:
            launched = time.time()
        if launch_failed and launched is None and not (CASE.search(txt) or st_begun(txt) or SUITE_DONE.search(txt)):
            if launch_failed():
                return 'launch-failed'
        if not alive():
            return 'exit'
        if SUITE_DONE.search(txt) and not st_incomplete(txt):
            time.sleep(8)
            # lab 3 v46: a hosted bundle's Swift Testing run starts right after the XCTest suite line (MEASURED: 12 lines later
            # on lab 3); stopping without looking again cut it off and its results vanished. Keep watching if it started.
            txt = logs(app_run)
            if not st_incomplete(txt):
                _xct_stop(app_run); return 'suite'
        if wanted and cases_done(txt, wanted):
            done_at = done_at or time.time()
            if time.time() - done_at >= CASES_DONE_GRACE_S:
                if log:
                    log(f'every selected case has its result and no suite line came in {CASES_DONE_GRACE_S:.0f}s: suite over')
                _xct_stop(app_run)
                return 'suite'
        else:
            done_at = None
        # lab 3 0233: the test process (DisplayHost's actual child: the xctest agent or the test host app) is a host process.
        # When it dies before its suite ends (a crash, an XCTest precondition trap) the session stays up, so this loop used to
        # wait the whole --test-hang (150 s) and report test-hang. End the iteration 3 s after the process is gone (its last
        # log lines are written), as `exit`. Only a pid seen alive here is watched (its start time guards against pid reuse).
        kids = CHILD.findall(txt)
        if kids and int(kids[-1]) != child:
            child, gone = int(kids[-1]), None
            child_start = _proc_start(here(child))
            # lab 3 v58 (L3-0320): a test process already gone when first seen (it died within the first poll: a class
            # setUp abort 1 s after launch) was never watched, so the iteration waited for the session bound (MEASURED: 570 s)
            if child_start is None:
                gone = time.time()
        if child is not None and (child_start is not None or gone is not None):
            if child_start is None or _proc_start(here(child)) != child_start:
                gone = gone or time.time()
                if time.time() - gone >= 3:
                    if log: log('test process %d exited before its suite ended' % child)
                    return stopped('exit')
        lines = [l for l in txt.splitlines() if l.startswith(("Test Case '", "Test Suite '"))]
        acts = ACTIVITY.findall(txt)
        cur = (len(acts), lines[-1] if lines else None)   # lab 3 v46: Swift Testing lines move the clock too
        if cur != last:
            last, last_t = cur, time.time()
        if test_hang and time.time() - last_t > test_hang:
            # an XCTest case started with no result, or (lab 3 v46) a Swift Testing test started with no result line: until
            # v46 a stalled Swift test was never stopped and the iteration waited for the session bound
            hung = cur[1] if cur[1] and "' started." in cur[1] and not SUITE_DONE.search(txt) else None
            open_st = st_open(txt) if st_incomplete(txt) else None   # a started Swift Testing run that went quiet
            if hung or open_st is not None:
                if log: log('test-hang-stop after %ds: %s' % (test_hang, hung or 'Swift Testing run, open: ' + (', '.join(open_st[:4]) or '-')))
                return stopped('test-hang')
        if launched and time.time() - launched > stall and not lines and not acts:
            _xct_stop(app_run); return 'stall'
        time.sleep(2)
    return 'bound'


def started(app_run):
    """the tests that a relaunch leaves out: every XCTest case that began, and the Swift tests that ended or, when it was the only one open, stopped the run"""
    txt = logs(app_run)
    run = swift_run(txt)
    still = run.open() if run else []
    return ['%s/%s' % (c, m) for c, m, r, _ in CASE.findall(txt) if r == 'started'] + [
        t.id for t in (run.tests.values() if run else ()) if t not in still or len(still) == 1]


def no_such_swift_test(summary: dict[str, Any], named: Iterable[str]) -> None:
    """A Swift test that --only names and that did not run is told as one that did not pass: nothing else would say that the name is wrong."""
    ran = [(str(t['class']), str(t['name'])) for t in summary['tests'] if t.get('framework')]
    ids = {without_module(f'{c}/{n}' if '.' in c else n) for c, n in ran} | {n for c, n in ran if c == 'SwiftTesting'}
    for name in dict.fromkeys(named):
        if name.endswith(')') and without_module(name) not in ids and name.rsplit('/', 1)[-1] not in {n for c, n in ran if c == 'SwiftTesting'}:
            cls, _, test = name.rpartition('/')
            summary['tests'].append({'class': cls or 'SwiftTesting', 'name': test, 'result': 'crashed', 'seconds': None, 'iteration': None, 'stop': None,
                                     'framework': 'swift-testing', 'failures': ['--only names this test, and the bundle has no Swift test of that name (Suite/test(label:), as the summary writes it)']})
            summary['run'], summary['crashed'] = summary['run'] + 1, summary['crashed'] + 1


def one_at_a_time(app_run) -> bool:
    """Swift tests run side by side. When a run stops with several of them open, any of them may be why: those left run once more, one after the other."""
    run = swift_run(logs(app_run))
    return bool(run and len(run.open()) > 1)


def started_all(iterations):
    """lab 2 C173: every test identifier that started in any of the iterations"""
    return [x for it in iterations if it.get('app_run') for x in started(it['app_run'])]


def xctest_failures(txt):
    """Pair each assertion with its enclosing test and current activity, when the console records one."""
    active, step = None, None
    for event in XCT_EVENT.finditer(txt):
        c, m, result, _, loc, failed_class, failed_method, message, activity = event.groups()
        if c:
            active = (c, m) if result == 'started' else None
            step = None
        elif activity:
            step = activity
        else:
            case = (failed_class, failed_method)
            yield case, '%s: %s' % (loc, message), step if case == active else None


class Swift:
    """The rows of the Swift tests over all starts of one run. A start that was cut short with several open says of none of them that it is to blame."""

    def __init__(self, seen: dict[Any, dict[str, Any]], counts: dict[str, int]) -> None:
        self.seen, self.counts = seen, counts
        self.cut: list[tuple[Mapping[str, Any], str, list[SwiftTest]]] = []

    def add(self, cls: str, name: str, row: dict[str, Any]) -> None:
        if (key := ('SwiftTesting', cls, name)) not in self.seen:
            self.seen[key] = row
            self.counts[row['result']] += 1

    def fault(self, cls: str, name: str, it: Mapping[str, Any], *why: str) -> None:
        """a row for what no test can answer for: it must not be a green run"""
        test = SwiftTest(cls, name)
        test.failures = list(why)
        self.add(cls, name, test.row(it, 'crashed'))

    def take(self, run: SwiftRun, it: Mapping[str, Any]) -> None:
        still, module = run.open(), run.module or 'SwiftTesting'
        for test in run.tests.values():
            if test not in still:
                self.add(test.cls, test.name, test.row(it, test.result))
        if len(still) == 1:
            self.add(still[0].cls, still[0].name, still[0].row(it, 'crashed'))
        elif still:
            self.cut.append((it, module, still))
        elif not run.finished() and it.get('stop') in ('exit', 'test-hang'):
            self.fault(module, '(between two Swift tests)', it, f"the run ended ({it['stop']}) while no Swift test was open")
        if run.outside:
            self.fault(module, '(outside every test)', it, *run.outside)
        if run.lost:
            self.fault(module, '(reports that cannot be read)', it, f'{run.lost} of the lines that tell of the Swift tests are broken: a failure may be among them')
        if run.refused:
            self.fault(module, '(the Swift tests did not run)', it, run.refused)

    def close(self, share: Mapping[str, int] | None) -> None:
        for it, module, still in self.cut:
            ends = [self.seen.get(('SwiftTesting', t.cls, t.name)) for t in still]
            for test, row in zip(still, ends, strict=True):
                if row is None:   # it was never reached again
                    self.add(test.cls, test.name, test.row(it, 'crashed'))
            if all(row and row['result'] != 'crashed' for row in ends):
                names = ', '.join(t.id for t in still[:12]) + (f' and {len(still) - 12} more' if len(still) > 12 else '')
                self.fault(module, '(the tests side by side)', it, f"the run ended ({it.get('stop')}) with {len(still)} Swift tests open, and one after the other each of them came to its end: {names}")
        if share and (few := share['mine'] - sum(len(k) == 3 and not k[2].startswith('(') for k in self.seen)) > 0:
            self.fault('SwiftTesting', '(tests without a result)', {'name': 'share', 'stop': None}, f"{few} of this device's {share['mine']} Swift tests have no result")


def aggregate(iterations):
    """iterations: [{'name', 'app_run', 'stop'}...] in order -> summary (lab 3 xct_agg semantics)."""
    seen, res = {}, {'passed': 0, 'failed': 0, 'skipped': 0, 'crashed': 0, 'expected_failure': 0}
    failures, steps, st_runs, nf, st_incomplete_its, twice = {}, {}, [], 0, [], False
    known_elsewhere: list[str] = []
    swift, share = Swift(seen, res), None
    for it in iterations:
        txt = logs(it['app_run']) if it.get('app_run') else ''
        done, secs, still = {}, {}, None
        for c, m, r, s in CASE.findall(txt):
            still = (c, m) if r == 'started' else None
            if r != 'started' and WORSE.index(r) >= WORSE.index(done.get((c, m), WORSE[0])):   # a test may run more than once in one start
                done[(c, m)] = r; secs[(c, m)] = float(s) if s else None
        if still in done and it.get('stop') != 'suite':   # it passed once and the app ended in it the next time
            done[still], secs[still] = 'crashed', None
        twice = twice or len(SUITE_BEGUN.findall(txt)) > 1 or len(ST_START.findall(txt)) > 1
        for case, message, step in xctest_failures(txt):
            failures.setdefault(case, []).append(message)
            steps.setdefault(case, step)
        for c, m, r, _ in CASE.findall(txt):
            if r != 'started' or (c, m) in seen:
                continue
            outcome = done.get((c, m), 'crashed')
            seen[(c, m)] = {'class': c, 'name': m, 'result': outcome, 'seconds': secs.get((c, m)), 'iteration': it['name'],
                            'stop': it.get('stop')}
            res[outcome] += 1
        st_runs += ST_RUN.findall(txt)
        if st_incomplete(txt):   # lab 3 v46: report a cut-off Swift Testing run instead of losing it silently
            st_incomplete_its.append(it['name'])
        nf += len(re.findall(r'darling: native-fault tid=', txt))
        run = swift_run(txt)
        if it.get('swift_part') and not (run and (run.share or run.refused)) and (run or ST_CASE.search(txt)):
            swift.fault('SwiftTesting', '(the Swift tests were not shared out)', it, 'every device ran all of them: this XCTest told nothing of its share')
        if run:
            twice, share = twice or run.begun > 1, share or run.share
            known_elsewhere += run.known_elsewhere
            swift.take(run, it)
            continue
        # Swift Testing results (no per-test start line without --verbose: a test counts when its result line appears)
        issues = {}
        for nm, loc, msg in ST_ISSUE.findall(txt):
            issues.setdefault(nm, []).append('%s: %s' % (loc, msg))
        # lab 3 v64 (L3-0355, build stream round 4 item 1): the console names a Swift Testing test by its function only, so
        # the same function in two suites gives two result lines with one name. The n-th line of a name in an iteration is
        # its own test case ("name #n" from the second); a relaunch that runs it again matches the same n and is not counted
        # twice. (The suite is not in these lines; naming by the full Swift Testing ID needs the event stream.)
        nth = {}
        for nm, n_cases, r, sec, known in ST_CASE.findall(txt):
            nth[nm] = nth.get(nm, 0) + 1
            k = ('SwiftTesting', nm, nth[nm])
            if k in seen:
                continue
            if r == 'passed' and known and not n_cases:
                r = 'expected_failure'
            seen[k] = {'class': 'SwiftTesting', 'name': nm if nth[nm] == 1 else '%s #%d' % (nm, nth[nm]), 'result': r,
                       'seconds': float(sec) if sec else None, 'iteration': it['name'], 'stop': it.get('stop'), 'framework': 'swift-testing'}
            if known:
                seen[k]['known_issues'] = int(known)
            if nm in issues:
                seen[k]['failures'] = issues[nm][:8]
            res[r] += 1
        # lab 3 v46: a Swift Testing test that started and has no result line (hung and stopped, or the process died) is crashed
        for nm in st_open(txt):
            nth[nm] = nth.get(nm, 0) + 1
            k = ('SwiftTesting', nm, nth[nm])
            if k in seen:
                continue
            seen[k] = {'class': 'SwiftTesting', 'name': nm if nth[nm] == 1 else '%s #%d' % (nm, nth[nm]), 'result': 'crashed',
                       'seconds': None, 'iteration': it['name'], 'stop': it.get('stop'), 'framework': 'swift-testing'}
            res['crashed'] += 1
    swift.close(share)
    for k, v in seen.items():
        if k in failures:
            v['failures'] = failures[k][:8]
            if steps[k]:
                v['failed_step'] = steps[k]
    return {'tests': list(seen.values()), 'run': len(seen), **res, 'iterations': len(iterations),
            'stops': [it.get('stop') for it in iterations], 'swift_testing_runs': st_runs, 'native_fault_lines': nf,
            # lab 3 v46: iterations whose Swift Testing run never printed its "Test run with N tests" line; the Swift tests
            # that did not start there are not counted anywhere (run is a lower bound)
            'swift_testing_incomplete': st_incomplete_its,
            **({'swift_testing_share': share} if share else {}),
            **({'known_issues_of': known_elsewhere} if known_elsewhere else {}),   # passed with a known issue, by the title that the console has: their rows say passed alone
            'started_twice': twice}   # one start of the app ran the tests twice


GOOD = ('passed', 'expected_failure')


def _name(row: Mapping[str, Any]) -> str:
    """a row's test as a list of tests names it"""
    cls, name = str(row['class']), str(row['name'])
    return name if row.get('framework') and '.' not in cls else f'{cls}/{name}'


def to_repeat(summary: Mapping[str, Any], same_name: Iterable[str] = ()) -> list[str]:
    """The names of the tests that did not pass and that a run can be asked for by name. SAME_NAME: classes of one name in two modules, of
    which XCTest would take one. What is left out stays as it is: red."""
    two = set(same_name)
    return [_name(t) for t in summary['tests'] if t['result'] in ('failed', 'crashed') and t.get('iteration') and
            ((t['class'] != 'SwiftTesting' and t['name'].endswith(')') and not t['name'].startswith('(')) if t.get('framework')
             else t['class'].rsplit('.', 1)[-1] not in two)]


def alone(names: Iterable[str]) -> list[str]:
    """the choice of tests that runs NAMES and no other: an XCTest class by its bare name, which for_xctest writes with its module too"""
    return [*(n if n.endswith(')') else without_module(n) for n in names), NO_SWIFT_TESTING]


def repeated(summary: dict[str, Any], names: Iterable[str], later: Mapping[str, Any]) -> None:
    """Puts what LATER, one more run of the tests NAMES, says into their rows. The first result is kept: a test that passes now is `flaky`, one
    that does not stays what it was. When that run had a fault that belongs to no test, none of its passes counts."""
    wanted, ran = set(names), {_name(t): t for t in later['tests']}
    fault = any(t.get('framework') and t['name'].startswith('(') for t in later['tests'])
    for row in summary['tests']:
        if (name := _name(row)) not in wanted:
            continue
        now = ran.get(name)
        tries = row.setdefault('tries', [_try(row)])
        tries.append(_try(now) if now else {'result': 'no-result', 'seconds': None})
        if now and now['result'] in GOOD and not fault:
            summary[row['result']] -= 1
            row['result'] = 'flaky'


def _try(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in ('result', 'seconds', 'iteration', 'stop', 'failures') if k in row}


def flaky(summary: Mapping[str, Any]) -> int:
    return sum(t['result'] == 'flaky' for t in summary['tests'])


def note_repeats(summary: dict[str, Any]) -> None:
    """the summary's note says what a repeat changed: a run that is green for it does not look like one that was green at once"""
    names = [_name(t) for t in summary['tests'] if t['result'] == 'flaky']
    said = []
    if names:
        said.append(f"{len(names)} flaky, failed at first and passed when run again: {', '.join(names[:10])}" + (f' and {len(names) - 10} more' if len(names) > 10 else ''))
    if why := summary.get('not_repeated'):
        said.append(f'the failed tests could not be run again: {why}')
    for one in said:
        summary['note'] = '. '.join(filter(None, (summary.get('note'), one[0].upper() + one[1:] if summary.get('note') else one)))


def test_session_after(
    plan: dict, chunk: list[str], new: list[str], new_st: set[str], open_cls: str | None,
    old: set[str], retries: int, retries_max: int, seconds: float = 0.0,
) -> tuple[str, int]:
    """lab 2 t64 (C173 follow-up): what a split run does after a session, with the relaunch rules of a one-session run:
    'next' (progress: the next session takes the next tests), 'skip-class' (lab 3 L3-0320: the host died in OPEN_CLS's
    setUp/tearDown, outside a test case: that class is skipped, the rest of the chunk is run next), 'retry' (lab 3 L3-0337: no
    test started; the same chunk again, up to --no-progress-retries times in a row) or 'drop' (no test started and no retry left:
    the chunk's tests are reported not started, so the run cannot loop). Returns (action, retries)."""
    plan['measured'].append((len(new), seconds))   # auto sizing (sessions that started no test do not count)
    if new or new_st:
        return 'next', max(0, retries_max)
    if open_cls and open_cls not in old:
        return 'skip-class', retries
    if retries > 0:
        return 'retry', retries - 1
    plan['dropped'] += [x for x in chunk if x not in plan['dropped']]
    return 'drop', retries


TEST_EVIDENCE_PICTURES = re.compile(r'failed-[0-9A-Za-z_.-]{1,130}\.(?:png|txt)')   # keep_screens
TEST_EVIDENCE_PROFILES = re.compile(r'coverage-[0-9]{1,3}\.profraw')   # keep_profiles
TEST_EVIDENCE_FILES = {'summary.json': 8 << 20, 'junit.xml': 8 << 20, 'test.log': 1 << 20}


def prepare_evidence_run(out: Path, replace: bool, fail: Callable[..., Exception]) -> None:
    if os.path.lexists(out):
        if out.is_symlink() or not out.is_dir():
            raise fail('usage', f'a test run named {out.stem} is already there', why='name-taken',
                       next=Step(hint='pick another --name, or omit --name'))
        if not replace:
            raise fail('usage', f'a test run named {out.stem} is already there ({out})', why='name-taken',
                       next=Step(hint='run it again with --replace, or pick another --name'))
        shutil.rmtree(out)
    out.mkdir(parents=True, mode=0o700)


def publish_test_evidence(cfg: "FC.Config", source: Path, dest: Path) -> None:
    """Copy the completed invocation's allowlisted files into its private output stage."""
    from frostline_scrub import gather_secrets, scrub_bytes

    if dest == source:
        return
    secrets = gather_secrets(cfg, None)
    kept = {p.name: SCREEN_MAX[p.suffix] for p in sorted(source.iterdir()) if TEST_EVIDENCE_PICTURES.fullmatch(p.name)}
    kept |= {p.name: PROFILES_MAX for p in source.iterdir() if TEST_EVIDENCE_PROFILES.fullmatch(p.name)}
    for name, cap in (TEST_EVIDENCE_FILES | kept).items():
        try:
            fd = os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                continue
            head = b''
            if info.st_size > cap:
                if name != 'test.log':
                    continue
                handle.seek(info.st_size - cap)
                head = f'[{info.st_size - cap} earlier bytes omitted]\n'.encode()
            body = handle.read(cap) if name.endswith(('.png', '.profraw')) else scrub_bytes(head + handle.read(cap), secrets, redact_ip_email=False)
        fd = os.open(dest / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(body)


def junit(summary, suite_name):
    tests = summary['tests']
    by = {}
    for t in tests:
        by.setdefault(t['class'], []).append(t)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<testsuites name=%s tests="%d" failures="%d" errors="%d" skipped="%d">' % (
               quoteattr(suite_name), len(tests), summary['failed'], summary['crashed'], summary['skipped'])]
    for c, ts in by.items():
        out.append('  <testsuite name=%s tests="%d" failures="%d" errors="%d" skipped="%d">' % (
            quoteattr(c), len(ts), sum(t['result'] == 'failed' for t in ts), sum(t['result'] == 'crashed' for t in ts),
            sum(t['result'] == 'skipped' for t in ts)))
        for t in ts:
            attrs = 'classname=%s name=%s' % (quoteattr(c), quoteattr(t['name']))
            if t.get('seconds') is not None:
                attrs += ' time="%.3f"' % t['seconds']
            if t['result'] == 'passed':
                out.append('    <testcase %s/>' % attrs)
            elif t['result'] == 'expected_failure':   # no JUnit verdict: a pass that says so
                out.append('    <testcase %s><system-out>expected failure: %d known issue(s)</system-out></testcase>' % (attrs, t.get('known_issues', 0)))
            elif t['result'] == 'flaky':   # Surefire's word for it: a pass, with each failure before it
                bad = [x for x in t['tries'] if x['result'] not in GOOD]
                said = ['\n'.join(x.get('failures') or [x['result']]) for x in bad]
                out.append(f'    <testcase {attrs}>' + ''.join(
                    f'<flakyFailure message={quoteattr(x.splitlines()[0][:300])}>{escape(x)}</flakyFailure>' for x in said) + '</testcase>')
            elif t['result'] == 'skipped':
                out.append('    <testcase %s><skipped%s/></testcase>' % (attrs, ' message=' + quoteattr(t['skipped_why'][:300]) if t.get('skipped_why') else ''))
            elif t['result'] == 'failed':
                msg = '\n'.join(t.get('failures') or ['failed'])
                out.append('    <testcase %s><failure message=%s>%s</failure></testcase>' % (attrs, quoteattr(msg.splitlines()[0][:300]), escape(msg)))
            elif t.get('framework') and t.get('failures'):   # what it said before it ended the process, or why a run without a culprit is not green
                said = '\n'.join(t['failures'])
                out.append(f'    <testcase {attrs}><error message={quoteattr(said.splitlines()[0][:300])}>{escape(said)}</error></testcase>')
            else:
                out.append('    <testcase %s><error message=%s>started in %s, no result line (the process exited, '
                           'hung or was stopped: %s)</error></testcase>' % (attrs, quoteattr('crashed'), escape(t['iteration']), escape(str(t.get('stop')))))
        out.append('  </testsuite>')
    out.append('</testsuites>')
    return '\n'.join(out) + '\n'
