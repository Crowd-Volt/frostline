"""The tests of a built bundle by name, and which of them a person's words mean.

XCTest's tests stand in the bundle as classes and methods, and Frostline lists them. A test of Swift Testing is no more than a function; what tells it apart is what the macro
@Test leaves in the symbols of the program. So the list is of what was compiled: neither a comment nor an #if can fool it."""
import re
import subprocess
from pathlib import Path

SWIFT = Path(__file__).resolve().parents[1] / 'swift/usr/bin'
PRIVATE = re.compile(r'\((`[^`]+`|\w+) in _[0-9A-F]{32}\)')                      # (name in _HASH): a private name and its file
MADE = re.compile(r'(\$s\S+?fMp_)\S* in _')                                      # what the macro made for one function, in the names of what belongs to it
CALLS = re.compile(r'(?:static )?(?:(?:\w+|`[^`]+`|\(\w+ in _\w+\))\.)+\((\$s\S+?fMp_)\S+ in _\w+\)@Sendable \((.*)\) async throws -> \(\)')
OF = re.compile(r'peer macro @Test expansion #\d+ of (.+) in ([^ ]+)$')
OWN_CHOICE = re.compile(r'\.(?:defaultTestSuite|testInvocations)\b')               # a class that says itself which of its tests run


class Test:
    """SUITE is the class, or the type that holds the function: 'Outer.Inner', '' for a function that stands alone. NAME: 'testAdds' or 'adds(first:_:)'"""
    def __init__(self, target, suite, name, swift=False, module=''):
        self.target, self.suite, self.name, self.swift, self.module = target, suite, name, swift, module

    def __str__(self):
        return '/'.join(filter(None, (self.target, self.suite.replace('.', '/') if self.swift else self.suite, self.name)))

    @property
    def identifier(self):
        """As XCTest wants to have it said which tests run"""
        if not self.swift:
            return '%s/%s' % (self.suite, self.name)
        return '%s.%s/%s' % (self.module, self.suite.replace('.', '/'), self.name) if self.suite else '%s.%s' % (self.module, self.name)


def labels(text):
    """'first:_:' of the parameters '(first: Swift.Int, _: [Swift.String : Swift.Int])' as the demangler writes them, without the outer brackets"""
    parts, depth, begun = [], 0, 0
    for at, sign in enumerate(text):
        depth += (sign in '([<') - (sign in ')]' or sign == '>' and text[at - 1] != '-')
        if sign == ',' and not depth:
            parts.append(text[begun:at])
            begun = at + 1
    found = [re.match(r'\s*(`[^`]+`|\w+): ', one) for one in [*parts, text[begun:]] if one.strip()]
    return ''.join((one[1] if one else '_') + ':' for one in found)


def demangled(names):
    return subprocess.run([SWIFT / 'swift-demangle'], input='\n'.join(names), capture_output=True, text=True, check=True).stdout.splitlines()


def swift_tests(binary, target):
    """([Test], whether a class chooses its tests itself) of the program BINARY"""
    symbols = subprocess.run([SWIFT / 'llvm-nm', '-j', '--no-weak', binary], capture_output=True, text=True, check=True).stdout.splitlines()
    own = any(OWN_CHOICE.search(one) for one in demangled(one for one in symbols if 'defaultTestSuite' in one or 'testInvocations' in one)) or any(
        re.match(r'\+\[\w+ (defaultTestSuite|testInvocations)\]', one) for one in symbols)
    known = {}
    for one in demangled(one for one in symbols if 'fMp_' in one):
        called, made = CALLS.fullmatch(one), MADE.search(one)
        if made:
            known.setdefault(made[1], None)
        if called:
            known[called[1]] = labels(called[2])
    tests = []
    for one, words in zip(known.values(), demangled(known)):
        found = OF.fullmatch(PRIVATE.sub(r'\1', words))
        if found:
            module, _, suite = found[2].partition('.')
            tests.append(Test(target, suite, '%s(%s)' % (found[1], one or ''), True, module))
    return sorted(tests, key=lambda test: (test.suite, test.name)), own


def modules(binary):
    """{class: the module it is of} of the classes in BINARY that Swift made"""
    names, found = subprocess.run([SWIFT / 'llvm-nm', '-j', binary], capture_output=True, text=True, check=True).stdout, {}
    for size, rest in re.findall(r'^_OBJC_CLASS_\$__TtC(\d+)(\S+)$', names, re.M):
        name = re.match(r'(\d+)', rest[int(size):])
        if name:
            found[rest[int(size):][len(name[1]):]] = rest[:int(size)]
    return found


def words(text):
    """The parts of a test's name as somebody types it: 'Module.Suite/adds()' and 'Suite/adds'"""
    return [one for one in text.strip().split('/') if one]


def means(text, test):
    """Whether TEXT names TEST, or a group that it is in: Target, Target/Suite, Target/Suite/test, Suite, Suite/test or test, with or without (), and with the module before the suite"""
    path = [test.target, *filter(None, test.suite.split('.')), test.name]
    asked = words(text)
    apart = [part for one in asked for part in (one.split('.') if re.fullmatch(r'[\w.]+', one) else [one])]
    ways = [asked, apart, *([apart[1:]] if len(apart) > 1 and apart[0] == test.module else [])]
    return any(way and all(same(mine, theirs, begin + at == len(path) - 1) for at, (mine, theirs) in enumerate(zip(path[begin:], way)))
               for way in ways for begin in range(len(path) - len(way) + 1))


def same(mine, asked, is_test):
    return mine == asked or is_test and (mine == re.sub(r'\(\)$', '', asked) or mine.partition('(')[0] == asked)


def chosen(tests, only=None, leave=()):
    """(the tests that run, the words of ONLY and of LEAVE that name none). ONLY: None for all"""
    left = [test for test in tests if (only is None or any(means(one, test) for one in only)) and not any(means(one, test) for one in leave)]
    return left, [one for one in only or () if not any(means(one, test) for test in tests)], [one for one in leave if not any(means(one, test) for test in tests)]


def near(text, tests, most=5):
    """Names that look like TEXT, for somebody who mistyped it"""
    import difflib
    last = words(text)[-1] if words(text) else text
    names = {}
    for test in tests:
        for one in (test.name, test.suite, test.target):
            names.setdefault(one, test)
    return [str(names[one]) for one in difflib.get_close_matches(last, [one for one in names if one], most, 0.5)]
