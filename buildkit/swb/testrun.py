"""Runs built test bundles on a Frostline phone: the .xctestrun file that names them, one `frostline test xctest` for each, and what came out, test by test.

A run counts as right only when that is certain: it ended by itself, and every test that was chosen has a result."""
import copy
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import time
from pathlib import Path

import flb
import testfiles
import testlist
from listen import Fail

KIT = Path(__file__).resolve().parents[1]
PLATFORM, ROOT = '__PLATFORMS__/iPhoneSimulator.platform/Developer', '__TESTROOT__'
RIGHT = ('passed', 'skipped', 'expected_failure', 'flaky')           # flaky: it failed and passed when it ran again
PLACE = re.compile(r'(?P<path>[^\s:][^:\n]*\.\w+):(?P<line>\d+)(?::(?P<column>\d+))?: (?P<text>.*)', re.S)      # what XCTest and Swift Testing write before a failure
FATAL = re.compile(r'^(?P<path>[^\s:][^:\n]*\.swift):(?P<line>\d+): (?P<text>(?:Fatal error|Precondition failed|Assertion failed)\b.*)$', re.M)
ENDED = re.compile(r'^(?:\*\*\* Terminating app|dyld).*|^.*\bFatal error: .*', re.M)                    # what a program says last
NEXT = re.compile(r"^Test (?:Case '-\[\S+ \S+\]'|Suite '(?:All|Selected) tests') started", re.M)
OF_OTHERS = {'Pods', 'node_modules', 'build', 'DerivedData', 'Carthage'}
READS_ITS_SOURCE = re.compile(rb'#file(?:Path)?\b|\b__FILE__\b')
# "✘ Test adds(n:) recorded an issue with 1 argument n → 2 at Sums.swift:9:5: Expectation failed: ..." and the values below it
ISSUE = r'^\S+ Test %s recorded an issue(?: with \d+ arguments? (?P<given>.+?))? at (?P<place>[^\s:]+:\d+)(?::\d+)?: (?P<text>.*(?:\n↳ .*)*)'
FAILURES = 'libflbfailures.dylib'                                                  # testing/failures.m; it lies in the Frameworks of the app that the tests run in, or beside a bundle without one
NOT_IN_XML = re.compile('[^\t\n\r -\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')         # XML has no way to write these, as the colours of a terminal in a value
# what XCTest does by itself between the steps of a test
BY_ITSELF = re.compile(r'Start Test at |Set Up$|Tear Down$|Collecting debug information|Requesting snapshot|Capturing |Added attachment|Some attachments were deleted')


class Unproved(Fail):
    """Nothing is known about the tests: neither that they are right nor that they are wrong"""


class Bundle:
    """One test bundle. KIND: 'logic' (no app), 'hosted' (runs inside APP) or 'ui' (uses APP as a person does). FOLDER: the products that it lies in; SOURCES: the files it was made of;
    ROOT: the folder of the project"""
    def __init__(self, name, kind, path, folder, app=None, sources=(), module=None, root=None):
        self.name, self.kind, self.path, self.folder, self.app = name, kind, Path(path), Path(folder), app and Path(app)
        self.sources, self.module, self.root, self.places = [Path(one) for one in sources], module or re.sub(r'\W', '_', name), root, {}
        self.variables, self.arguments, self.tests, self.chosen, self.own_choice, self.shown = {}, [], [], None, False, []
        self.library = False                                                        # whether testing/failures.m lies with it
        self.package = False                                                        # a package's bundle holds the tests of several targets, and each is a module of its own
        self.targets = [name]                                                       # the targets whose tests it holds; those of a package, or None for all of them
        self.wanted, self.left_out = None, []                                       # what a scheme says: the tests that run (None: all), and those that do not

    @property
    def program(self):
        return self.path / plistlib.loads((self.path / 'Info.plist').read_bytes()).get('CFBundleExecutable', self.path.stem)

    def file(self, path):
        """The source that a program calls PATH, a file's name alone or 'Module/File.swift': one of the tests, or the only one of that name in the project. None when nobody can tell"""
        if path not in self.places:
            name = os.path.basename(path)
            found = [one for one in self.sources if one.name == name]
            for folder, below, files in os.walk(self.root) if self.root and not found else ():
                below[:] = [one for one in below if one not in OF_OTHERS and not one.startswith('.')]
                found += [Path(folder, name)] if name in files else []
            exact = [one for one in found if str(one).endswith('/' + path)]
            found = exact if len(exact) == 1 else found
            self.places[path] = str(found[0]) if len(found) == 1 else None
        return self.places[path]


class Result:
    """STATE: Frostline's word (passed, failed, skipped, crashed, expected_failure, flaky) or 'missing'. FAILURES: [(path, line, text)], a path or line is '' where none is known"""
    def __init__(self, name, state, seconds=None, failures=(), step='', test=None):
        self.name, self.state, self.seconds, self.failures, self.step, self.test, self.picture = name, state, seconds, list(failures), step, test, None
        self.tries = []                                                             # of a test that ran several times: [(state, seconds, failures)], the first run first

    @property
    def right(self):
        return self.state in RIGHT


# ---------------------------------------------------------------- what is run
def described(bundles, root, pictures=None):
    """The .xctestrun file for BUNDLES, as `xcodebuild build-for-testing` writes it. Paths count from ROOT, the folder that it will lie in. PICTURES: where a failed UI test
    puts the picture of the screen"""
    def inside(path):
        return '%s/%s' % (ROOT, os.path.relpath(path, root))
    targets = []
    for one in bundles:
        made = inside(one.folder)
        testing = {'DYLD_FRAMEWORK_PATH': '%s:%s/PackageFrameworks:%s/Library/Frameworks' % (made, made, PLATFORM), 'DYLD_LIBRARY_PATH': '%s:%s/usr/lib' % (made, PLATFORM),
                   '__XCODE_BUILT_PRODUCTS_DIR_PATHS': made, '__XPC_DYLD_FRAMEWORK_PATH': made, '__XPC_DYLD_LIBRARY_PATH': made}
        target = {'BlueprintName': one.name, 'ProductModuleName': one.module, 'CommandLineArguments': list(one.arguments), 'EnvironmentVariables': dict(one.variables),
                  'TestingEnvironmentVariables': testing}
        if one.chosen is not None:
            target.update(selection(one))
        if one.kind == 'logic':
            target.update(TestBundlePath=inside(one.path), TestHostPath=PLATFORM + '/Library/Xcode/Agents/xctest', CommandLineArguments=[])     # this program stops at one that it does not know
        else:
            host = one.path.parents[1]                                              # X.app/PlugIns/X.xctest
            target.update(IsAppHostedTestBundle=True, TestHostPath=inside(host), TestBundlePath='__TESTHOST__/PlugIns/' + one.path.name,
                          TestHostBundleIdentifier=plistlib.loads((host / 'Info.plist').read_bytes())['CFBundleIdentifier'])
        insert = [PLATFORM + '/usr/lib/libXCTestBundleInject.dylib'] if one.kind == 'hosted' else []
        if one.library:
            insert.append(made + '/' + FAILURES if one.kind == 'logic' else '__TESTHOST__/Frameworks/' + FAILURES)
        if insert:
            testing['DYLD_INSERT_LIBRARIES'] = ':'.join(insert)
        if one.kind == 'logic' and (one.path / 'Frameworks').is_dir():               # a package's libraries (products.py)
            for name in ('DYLD_FRAMEWORK_PATH', 'DYLD_LIBRARY_PATH'):
                testing[name] = '%s/Frameworks:%s' % (inside(one.path), testing[name])
        if one.kind == 'ui':
            target['IsUITestBundle'] = True
            if one.app:
                target['UITargetAppPath'] = inside(one.app)
            if pictures:
                testing['FLB_PICTURES'] = str(pictures)
        targets.append(target)
    return {'__xctestrun_metadata__': {'FormatVersion': 2}, 'ContainerInfo': {'ContainerName': 'flb', 'SchemeName': 'flb'},
            'TestConfigurations': [{'Name': 'flb', 'IsEnabled': True, 'TestTargets': targets}]}


def free(device):
    """Stop when the phone DEVICE runs already. Tests want one that starts anew, and at their end it goes down."""
    try:
        now = flb.frostline(device, 'status')
    except Fail as error:
        raise Unproved(str(error)) from error
    if now.get('state') in ('ready', 'relaunching') and now.get('session'):
        raise Unproved('the phone %s is running, and tests need one of their own. Take another name with --device, or end it: frostline --device %s down' % (device, device))


def down(device):
    subprocess.run([os.environ.get('FROSTLINE') or 'frostline', '--device', device, 'down', '--json'], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)


def deep(test):
    """Whether TEST is in a suite inside of a suite. In an app Frostline 4.12 passes over a name with more than one / in it, whether the test is to run or not"""
    return test.swift and '.' in test.suite


def selection(bundle):
    """What the .xctestrun file says about the chosen tests of BUNDLE: the ones that run, or where Frostline cannot take those names, the ones that do not. Then all deep ones run,
    and sorted_out() leaves out what nobody chose."""
    if bundle.kind == 'logic' or not any(map(deep, bundle.chosen)):
        return {'OnlyTestIdentifiers': [test.identifier for test in bundle.chosen]}
    return {'SkipTestIdentifiers': [test.identifier if test.swift else '%s.%s' % (bundle.module, test.identifier) for test in bundle.tests if test not in bundle.chosen and not deep(test)]}


class Phone:
    """`frostline test xctest` on the phone DEVICE for the bundles that lie in PRODUCTS. KEPT: where the results of each bundle go; NAME: what Frostline keeps them under, with the bundle's name and the time behind it; RUNS: how often a test that fails may run"""
    def __init__(self, device, name, products, kept, minutes, hang=None, runs=1):
        self.device, self.name, self.products, self.kept, self.minutes, self.hang, self.runs = device, name, Path(products), Path(kept), minutes, hang, runs
        self.file = self.products / 'flb.xctestrun'

    def describe(self, bundle):
        self.file.write_bytes(plistlib.dumps(described([bundle], self.products, self.folder(bundle) / 'pictures')))

    def folder(self, bundle):
        return self.kept / re.sub(r'[^\w.-]', '_', bundle.name)

    def ask(self, words, log=None, minutes=5):
        """The answer of Frostline, and all it said on the way (in LOG, when there is one)"""
        command = [os.environ.get('FROSTLINE') or 'frostline', '--device', self.device, 'test', 'xctest', *map(str, words), str(self.products), '--xctestrun', str(self.file), '--json']
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=60 * minutes)
        except FileNotFoundError:
            raise Unproved('Frostline is not installed here (no `frostline` on PATH)')
        except subprocess.TimeoutExpired as late:
            raise Unproved('`%s` gave no answer within %d minutes' % (' '.join(command), minutes)) from late
        if log:
            Path(log).write_text(done.stdout + done.stderr)
        for line in (*reversed(done.stdout.splitlines()), *reversed(done.stderr.splitlines())):
            if line.startswith('{'):
                try:
                    return json.loads(line)
                except ValueError:
                    pass
        last = [line for line in (done.stderr or done.stdout).splitlines() if line.strip()][-3:]
        return {'ok': False, 'message': '\n'.join(last) or 'exit status %d' % done.returncode}

    def names(self, bundle):
        """Fill in which tests BUNDLE has. No phone is needed for that."""
        said = self.ask(['--target', bundle.name, '--list'])
        if 'tests' not in said:
            raise Unproved('`frostline test xctest --list` could not read the tests of %s: %s' % (bundle.name, refusal(said)))
        found, bundle.own_choice = testlist.swift_tests(bundle.program, bundle.name)
        modules = testlist.modules(bundle.program) if bundle.package else {}
        old = [testlist.Test(modules.get(suite, bundle.name), suite, name) for suite, _, name in (one.rpartition('/') for one in said['tests'])]
        for one in found if bundle.package else ():
            one.target = one.module
        bundle.tests = [*old, *found]
        if said.get('swift_testing') and not found:
            raise Unproved('%s has tests of Swift Testing, but their names are not in its symbols, so nobody could tell whether all of them ran. Build it without STRIP_INSTALLED_PRODUCT' % bundle.name)

    def run(self, bundle):
        """[Result] of the tests of BUNDLE that are chosen, and the sentences that say what kept the run from being complete"""
        kept, end = self.folder(bundle), time.monotonic() + 60 * self.minutes
        shutil.rmtree(kept, ignore_errors=True)
        results, lacking = now, _ = self.once(bundle, kept, 60 * self.minutes)
        while bundle.kind == 'logic' and any(one.state in ('crashed', 'flaky') for one in now) and end - time.monotonic() > 10:
            rest = copy.copy(bundle)                                                # a program that ended in a test of Swift Testing is not started again by Frostline
            rest.chosen = [one.test for one in now if one.state == 'missing' and one.test]
            if not rest.chosen:
                break
            now, lacking = self.once(rest, kept / 'after-a-crash', int(end - time.monotonic()))
            results = [one for one in results if one.state != 'missing'] + now
            kept = kept / 'after-a-crash'
        if bundle.kind == 'logic' and self.runs > 1:
            self.again(bundle, results, end)
        return results, lacking

    def again(self, bundle, results, end):
        """Run the tests of BUNDLE, which has no app, that failed or crashed again, each alone in a program of its own, as often as RUNS says. In an app Frostline does it; `test xctest --headless` has no word for it."""
        for at, one in enumerate(results):
            if one.state not in ('failed', 'crashed') or not one.test:
                continue
            alone, tries = copy.copy(bundle), [(one.state, one.seconds, one.failures)]
            alone.chosen = [one.test]
            while len(tries) < self.runs and one.state != 'flaky' and end - time.monotonic() > 10:
                try:
                    now, _ = self.once(alone, self.folder(bundle) / 'again' / ('%d-%d' % (at + 1, len(tries) + 1)), int(end - time.monotonic()))
                except Unproved:                                                    # the first run stands: this one says nothing
                    break
                found = next((each for each in now if each.test is one.test), None)
                if not found:
                    break
                tries.append((found.state, found.seconds, found.failures))
                if found.state in ('passed', 'expected_failure'):
                    one.state = 'flaky'
            one.tries = tries if len(tries) > 1 else []

    def once(self, bundle, kept, seconds):
        kept.mkdir(parents=True)
        hang = self.hang or (600 if bundle.kind == 'ui' else 150)
        words = ['--target', bundle.name, '--junit', kept / 'junit.xml', '--test-hang', hang, *(word for one in bundle.shown for word in ('--same-path', one))]
        words += ['--retry-tests-on-failure', '--test-iterations', self.runs] if self.runs > 1 and bundle.kind != 'logic' else []
        if bundle.kind == 'logic':                                                  # the phone stays up after them, for the next of this kind
            only = [word for test in bundle.chosen or () for word in ('--only', test.identifier)]
            said = self.ask(['--headless', *words, *only, '--timeout', seconds, '--up=settings', *flb.KIND], kept / 'test.log', self.minutes + 15)
        else:
            pictures = kept / 'pictures'
            if bundle.kind == 'ui':
                pictures.mkdir()
                words += ['--same-path', pictures, '--same-path-rw']
            down(self.device)                                                       # each of these starts one anew
            name = re.sub(r'[^0-9A-Za-z.-]', '-', '%s%s-%s-%d' % (self.name, kept.name, time.strftime('%d%H%M%S', time.gmtime()), os.getpid()))      # Frostline takes no others here
            said = self.ask([*words, '--minutes', self.minutes, '--name', name, *flb.KIND], kept / 'frostline.log', 7 * self.minutes + 15)
            self.keep(said, kept, len(bundle.shown))
        found = read(kept)
        if found is None:                                                           # no phone, no test files, a file that it does not take: nothing ran
            log = (kept / 'test.log').read_text(errors='replace') if (kept / 'test.log').is_file() else ''
            raise Unproved('\n'.join(['nothing ran: ' + refusal(said, log), *dict.fromkeys(ENDED.findall(log))]))
        return sorted_out(bundle, found, said, kept)

    def keep(self, said, kept, at):
        """Take what Frostline kept of the run over into KEPT: the results, the pictures, and in test.log what the tests wrote, each start of the phone after the other"""
        folder = Path(said['test_dir']) if said.get('test_dir') else None
        if not folder or not (folder / 'summary.json').is_file():
            return
        shutil.copyfile(folder / 'summary.json', kept / 'summary.json')
        for one in sorted((folder / 'same-path' / str(at)).glob('*')):
            shutil.copyfile(one, kept / 'pictures' / one.name)
        starts = [one['name'] for one in json.loads((kept / 'summary.json').read_text()).get('iterations_detail') or ()]
        for file, of in (('test.log', ['--native']), ('app.log', ['--service', 'uitarget']))[:1 + (kept / 'pictures').is_dir()]:
            with open(kept / file, 'w') as log:
                for one in starts:
                    log.writelines(line + '\n' for line in flb.frostline(self.device, 'logs', '--run', one, *of, '--tail', 20000).get('lines') or ())


def refusal(said, log=''):
    """Why Frostline ran nothing, and what it says to do. For tests without an app the reason stands in the LOG alone, and the answer says that there is none."""
    more, mine = said.get('next'), testfiles.of_kit(KIT)
    if lacks := re.search(r'^frostline test: (XCTest needs the Xcode XCTest files): (.+)$', log, re.M):
        said, more = {'message': lacks[1]}, lacks[2]
    if mine and (lacks or 'needs your Xcode\'s XCTest files' in str(said.get('message'))):
        more = 'This kit has them. Frostline takes them from a place that every account can read:\n  sudo cp -r %s /var/tmp/xctest && sudo bash /opt/frostline/install/install.sh --yes --xctest-platform /var/tmp/xctest' % mine
    return '%s%s' % (said.get('message') or said.get('error') or 'it gave no reason', '\n' + more if isinstance(more, str) else '')


# ---------------------------------------------------------------- what came out
def read(kept):
    """[{class, name, result, seconds, failures, failed_step}] as Frostline kept it, or None when there is nothing"""
    summary = kept / 'summary.json'
    if summary.is_file():
        return json.loads(summary.read_text()).get('tests') or None
    if not (kept / 'junit.xml').is_file():
        return None
    from xml.etree import ElementTree
    found = []
    for one in ElementTree.parse(kept / 'junit.xml').getroot().iter('testcase'):
        inside = {each.tag: each for each in one}
        state = next((word for tag, word in (('failure', 'failed'), ('error', 'crashed'), ('flakyFailure', 'flaky'), ('skipped', 'skipped'), ('system-out', 'expected_failure')) if tag in inside), 'passed')
        text = one.find({'failed': 'failure', 'flaky': 'flakyFailure'}[state]).text or '' if state in ('failed', 'flaky') else ''       # the first time, of several
        found.append({'class': one.get('classname'), 'name': one.get('name'), 'result': state, 'seconds': float(one.get('time') or 0), 'failures': apart(text)})
        if state == 'flaky':                                                        # one for each run that failed; the last one passed
            found[-1]['tries'] = [*({'result': 'failed', 'failures': apart(each.text or '')} for each in one.iter('flakyFailure')), {'result': 'passed'}]
    return found or None


def apart(text):
    """The failures in the text of one test, each with the lines that belong to it"""
    found = []
    for line in text.splitlines():
        if PLACE.match(line) or not found:
            found.append(line)
        else:
            found[-1] += '\n' + line
    return [one for one in found if one.strip()]


def placed(text, bundle):
    """(path, line, message) of a failure. A place in no source of the project, as in Swift's own library, stands behind the message."""
    text = text.removeprefix('<unknown>:0: ')
    found = PLACE.match(text)
    if not found:
        return '', '', text
    path = found['path'] if os.path.isabs(found['path']) else bundle.file(found['path'])
    return (path, found['line'], found['text']) if path else ('', '', '%s (%s:%s)' % (found['text'], found['path'], found['line']))


def sorted_out(bundle, found, said, kept):
    """([Result], [what is missing]) for BUNDLE from Frostline's list FOUND and its answer SAID"""
    chosen = bundle.tests if bundle.chosen is None else bundle.chosen
    old, new, results, unnamed, log = {}, {}, [], 0, Log(bundle, kept)
    for test in chosen:
        (new if test.swift else old).setdefault(test.name if test.swift else (test.suite.rpartition('.')[2], test.name), []).append(test)
    others = {test.name for test in bundle.tests if deep(test)} - {test.name for test in chosen}
    deep_others = {(test.suite.replace('.', '/'), test.name) for test in bundle.tests if deep(test) and test not in chosen}
    for one in found:
        cls, name = one['class'], one['name']
        module, _, suite = cls.rpartition('.')
        bare = re.sub(r' #\d+$', '', name)
        is_swift = one.get('framework') == 'swift-testing' or suite == 'SwiftTesting' or bare.endswith(')') or (suite, name) not in old and bare in new
        if is_swift:
            if suite == 'SwiftTesting':                                             # older Frostline, or a free function without module
                smod, ssuite = '', ''
            elif '.' in cls:                                                        # Module.Suite or Module.Outer/Inner
                smod, _, ssuite = cls.partition('.')
            else:                                                                   # logic bundle without module (Suite or Outer/Inner), or Module of a free function
                smod, ssuite = cls, cls
            if (ssuite, bare) in deep_others if ssuite else bare in others:         # selection()
                continue
            alike = new.get(bare) or []
            if '.' in cls and suite != 'SwiftTesting':
                exact = [each for each in alike if each.suite.replace('.', '/') == ssuite and (not smod or each.module == smod or each.target == smod)]
                if not exact and ssuite:
                    exact = [each for each in alike if each.suite.replace('.', '/') == ssuite]
                if exact:
                    alike = exact
            elif suite != 'SwiftTesting':
                exact = [each for each in alike if each.suite.replace('.', '/') == cls]
                if not exact:
                    exact = [each for each in alike if not each.suite and (each.module == cls or each.target == cls)]
                if not exact:
                    exact = [each for each in alike if not each.suite]
                if exact:
                    alike = exact
            test = alike[0] if len({str(each) for each in alike}) == 1 else None    # older Frostline says a function's name without its suite
            if test:
                new[bare].remove(test)
                shown = str(test)
            elif alike:
                shown = ' or '.join(sorted({str(each) for each in alike}))
                new[bare].remove(alike[-1])
            else:
                if one['result'] == 'skipped' and not bare.endswith(')'):           # a whole Swift Testing suite left out
                    if suite == 'SwiftTesting':
                        whole = bare
                    elif '.' in cls:
                        whole = '/'.join(filter(None, (ssuite, bare)))
                    else:
                        whole = bare if cls in (bundle.module, bundle.name) else '%s/%s' % (cls, bare)
                    for key in list(new):
                        new[key] = [each for each in new[key] if each.suite.replace('.', '/') != whole and not each.suite.replace('.', '/').startswith(whole + '/')]
                    shown = '%s/%s' % (bundle.name, whole)
                else:
                    unnamed += 1                                                    # it has a name for people: @Test("...")
                    shown = '%s/%s' % (bundle.name, bare if suite == 'SwiftTesting' or '.' not in cls and cls in (bundle.module, bundle.name) else '/'.join(filter(None, (ssuite, bare))))
        else:
            alike = old.get((suite, name)) or []
            test = next((each for each in alike if each.target == module), alike[0] if alike else None)
            if test:
                alike.remove(test)
            shown = str(test or '%s/%s/%s' % (bundle.name, suite, name))
        failures, step = [], ''
        if one['result'] in ('failed', 'crashed', 'flaky'):
            failures, step = log.failures(one)
            failures = [each if each[0] else (*declared(bundle.sources, test.suite if test else suite, bare), each[2]) for each in failures]
        results.append(Result(shown, one['result'], one.get('seconds'), failures, step, test))
        results[-1].tries = [(each['result'], each.get('seconds'), [placed(text, bundle) for text in each.get('failures') or ()]) for each in one.get('tries') or ()]
    left = [test for tests in (*old.values(), *new.values()) for test in tests]
    swift_left = [test for test in left if test.swift]
    if unnamed and len(swift_left) <= unnamed:                                      # these are the ones with a name for people
        left = [test for test in left if not test.swift]
    lacking = []
    for name in said.get('skipped_classes') or ():
        suite = name.rpartition('.')[2]
        results.append(Result('%s/%s' % (bundle.name, suite), 'crashed', failures=log.outside(suite) or [(*declared(bundle.sources, suite), 'the program ended in this class outside of a test: look into its setUp and tearDown')]))
        left = [test for test in left if test.suite.rpartition('.')[2] != suite]
    ran = {test.test.suite for test in results if test.test}
    silent = [test for test in left if bundle.own_choice and not test.swift and test.suite not in ran]
    left = [test for test in left if test not in silent]
    if left:
        lacking.append('%d of its %d tests have no result: %s' % (len(left), len(chosen), ', '.join(map(str, left[:8])) + (' ...' if len(left) > 8 else '')))
        results += [Result(str(test), 'missing', test=test) for test in left]
    if silent:
        results += [Result(str(test), 'skipped', failures=[('', '', 'its class says itself which tests run, and left it out')], test=test) for test in silent]
    if not said.get('finished', said.get('ok') or not left and any(not one.right for one in results)):      # without an app its answer after a failure is no more than an exit status
        lacking.append('the run did not come to its end (%s)' % (', '.join(said.get('stops') or ()) or refusal(said)))
    for one in results:
        seen = sorted((kept / 'pictures').glob('%s-*.png' % '.'.join(one.name.split('/')[-2:]))) if one.state in ('failed', 'crashed') else []
        one.picture = seen[0] if seen else None
    return results, lacking


class Log:
    """What the tests wrote while they ran. Frostline's list has the first line of each failure; the steps, the lines behind it and the last words of a program are here."""
    def __init__(self, bundle, kept):
        self.bundle, self.lines = bundle, None
        self.text, self.app = ((kept / name).read_text(errors='replace') if (kept / name).is_file() else '' for name in ('test.log', 'app.log'))

    def of(self, one):
        """The part of the log in which the test ONE ran"""
        begin = max(self.text.rfind("Test Case '-[%s %s]' started" % (one['class'], one['name'])), self.text.rfind('Test %s started.' % re.sub(r' #\d+$', '', one['name'])))
        part = self.text[begin + 1:] if begin >= 0 else ''
        after = NEXT.search(part)
        return part[:after.start()] if after else part

    def failures(self, one):
        """([(path, line, message)], the last step before the first of them) of the test ONE, which did not pass"""
        part, found = self.of(one), []
        if one.get('framework') == 'swift-testing' or one['class'].endswith('SwiftTesting') or re.sub(r' #\d+$', '', one['name']).endswith(')'):
            found = self.issues(re.sub(r' #\d+$', '', one['name']))
        said = list(re.finditer(r'^(\S[^\n]*?:\d+): error: -\[%s %s\] : (.*(?:\n(?!    t = |Test (?:Case|Suite) \'|flb: |frostline|\S[^\n]*:\d+: (?:error|Fatal error|Precondition failed|Assertion failed)\b).*){0,15})' % (re.escape(one['class']), re.escape(one['name'])), part, re.M))
        for number, each in enumerate(said):
            path, line, text = placed('%s: %s' % each.groups(), self.bundle)
            behind = part[each.end():said[number + 1].start() if number + 1 < len(said) else len(part)]
            if not path:
                path, line = self.called(behind)
            if 'flb: the app is not running' in behind:
                last = FATAL.search(self.app)
                text += '\nThe app had ended by then' + (': ' + told(placed(last[0], self.bundle)) if last else '')
            found.append((path, line, text.rstrip()))
        found = found or [placed(text, self.bundle) for text in one.get('failures') or ()]
        if one['result'] == 'crashed':
            found += self.last_words(part, str(one.get('stop') or ''))
        found = list(dict.fromkeys(found))                                          # an expectation in a loop says the same many times
        steps = [text for text in re.findall(r'^    t = +[\d.]+s (\S.*)$', part[:said[0].start()] if said else part, re.M) if not BY_ITSELF.match(text)]
        return found, steps[-1] if steps else ''

    def issues(self, name):
        """The failures of the test NAME of Swift Testing, with the arguments of the case and the values that it saw. Tests run side by side, so their lines are mixed."""
        found = []
        for each in re.finditer(ISSUE % re.escape(name), self.text, re.M):
            text, *below = each['text'].split('\n↳ ')
            text += ' (with %s)' % each['given'] if each['given'] else ''
            below = [line for line in below if not (line.endswith(' → false') and line[:-len(' → false')] in text)]
            found.append(placed('%s: %s' % (each['place'], '\n'.join([text, *('  ' + line.strip() for line in below)])), self.bundle))
        return found

    def last_words(self, part, stop):
        for each in FATAL.finditer(part):
            return [placed('%s:%s: %s' % (each['path'], each['line'], each['text']), self.bundle)]
        for text in ENDED.findall(part):
            return [('', '', text)]
        return [('', '', 'this test said nothing in the time that it had, and was stopped' if 'hang' in stop else 'this test still ran when the time for all of them was up (--minutes), and was stopped' if stop == 'bound'
                 else 'the program ended in this test')]

    def outside(self, suite):
        """The last words of a program that ended in SUITE, but in no test of it"""
        part = self.text.rpartition("Test Suite '%s' started" % suite)[2]
        after = NEXT.search(part)
        found = FATAL.search(part[:after.start()] if after else part)
        return [placed('%s:%s: %s' % (found['path'], found['line'], found['text']), self.bundle)] if found else []

    def called(self, behind):
        """(path, line) of the call that failed, out of the addresses that testing/failures.m wrote BEHIND the failure"""
        found = re.search(r'^flb: calls of [^\n]*?:((?: 0x[0-9a-f]+)+)$', behind, re.M)
        if not found:
            return '', ''
        if self.lines is None:                                                      # the source lines are in the objects that the bundle was linked from
            self.lines = self.bundle.folder.parent / 'lines.dSYM'
            subprocess.run([KIT / 'darwin-tools/dsymutil', self.bundle.program, '-o', self.lines], capture_output=True)
        addresses = [hex(int(one, 16) - 1) for one in found[1].split()]              # where the call was, and not where it goes back to
        said = subprocess.run([KIT / 'swift/usr/bin/llvm-symbolizer', '--functions=none', '--no-inlines', '--obj=%s' % (self.lines / 'Contents/Resources/DWARF' / self.bundle.program.name), *addresses],
                              capture_output=True, text=True).stdout
        mine = {str(one) for one in self.bundle.sources}
        for path, line in re.findall(r'^(/.*):(\d+):\d+$', said, re.M):
            if path in mine and line != '0':
                return path, line
        return '', ''


def declared(sources, suite, name=''):
    """(path, line) of the test NAME of SUITE, or of the class itself, as far as one place in SOURCES can be told. For a failure that comes without a place."""
    kind, found = re.compile(r'(?:\b(?:class|struct|actor|enum|extension)|@implementation)\s+(?:\w+\.)*%s\b' % re.escape(suite.rpartition('.')[2])), []
    test = re.compile(r'(?:\bfunc\s+|-\s*\(void\)\s*)%s\b' % re.escape(re.sub(r'\(.*', '', name)))
    for one in sources:
        text = one.read_text(errors='replace') if one.suffix in ('.swift', '.m', '.mm') and one.is_file() else ''
        if kind.search(text) or not suite:
            found += [(str(one), str(text.count('\n', 0, each.start()) + 1)) for each in (test if name else kind).finditer(text)]
    return found[0] if len(found) == 1 else ('', '')


def reads_its_source(sources):
    """The folders of the test files in SOURCES that ask for their own path, as snapshot tests do to find their pictures. They are shown on the phone at the same path."""
    folders = sorted({one.parent for one in sources if one.is_file() and READS_ITS_SOURCE.search(one.read_bytes())})
    return [one for one in folders if not any(other in one.parents for other in folders)]


def seen(folder, copies):
    """What makes Frostline show FOLDER at its own path. It refuses one with a link that leads out of it, and then no test runs: a copy in COPIES goes in its place, with the files themselves."""
    here = folder.resolve()
    links = [one for one in folder.rglob('*') if one.is_symlink() and (os.path.isabs(os.readlink(one)) or here not in one.resolve().parents)]
    if not links:
        return str(folder)
    copy = copies / hashlib.sha256(str(folder).encode()).hexdigest()[:16]
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(folder, copy, symlinks=True)
    for one in links:
        mine = copy / one.relative_to(folder)
        mine.unlink()
        if one.is_file():
            shutil.copy2(one, mine)
        elif one.is_dir() and one.resolve() not in (here, *here.parents):          # one that leads back up has no end
            shutil.copytree(one, mine, ignore=lambda where, names: [name for name in names if os.path.islink(os.path.join(where, name))])
    return '%s=%s' % (copy, folder)


def junit(outcomes):
    """JUnit's XML for [(Bundle, [Result], [sentences])]"""
    from xml.etree import ElementTree
    top = ElementTree.Element('testsuites')
    for bundle, results, lacking in outcomes:
        suite = ElementTree.SubElement(top, 'testsuite', name=bundle.name, tests=str(len(results)), failures=str(sum(one.state == 'failed' for one in results)),
                                       errors=str(sum(one.state in ('crashed', 'missing') for one in results) or int(bool(lacking))), skipped=str(sum(one.state == 'skipped' for one in results)))
        for one in results:
            place, _, name = one.name.rpartition('/')
            case = ElementTree.SubElement(suite, 'testcase', classname=place.replace('/', '.'), name=name, time='%.3f' % (one.seconds or 0))
            text = '\n'.join(told(each) for each in one.failures) or one.state
            if not one.right:
                ElementTree.SubElement(case, 'failure' if one.state == 'failed' else 'error', message=text.splitlines()[0][:300]).text = text
            elif one.state == 'flaky':                                              # Surefire's word
                ElementTree.SubElement(case, 'flakyFailure', message=text.splitlines()[0][:300]).text = text
            elif one.state == 'skipped':
                ElementTree.SubElement(case, 'skipped')
        if lacking:
            ElementTree.SubElement(suite, 'system-err').text = '\n'.join(lacking)
    ElementTree.indent(top)
    return NOT_IN_XML.sub('\N{REPLACEMENT CHARACTER}', ElementTree.tostring(top, encoding='unicode', xml_declaration=True)) + '\n'


def told(failure):
    path, line, text = failure
    return '%s%s' % ('%s:%s: ' % (path, line) if path else '', text)
