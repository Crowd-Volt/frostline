"""What a run of tests leaves for other tools: a folder NAME.xcresult with the results, which swb/bin/xcresulttool reads.

Tools that start xcodebuild look for such a folder and ask `xcrun xcresulttool get test-results tests --path NAME.xcresult` what came out. The answer lies in it as one JSON file, in the
form of that answer (`xcresulttool help get test-results tests`). The folder itself is NOT Apple's format: Xcode does not open it, and Apple's xcresulttool does not read it.
Left out, since nobody here knows them: the phone, the configuration of a test plan, attachments, the arguments of a test's cases."""
import json
import os
import re
from pathlib import Path

FILE, FORM = 'frostline-results.json', 'frostline-results-1'
ABOUT = "The results of a run of tests with Frostline, in Frostline's own form. This is not Apple's .xcresult format: Xcode does not open it. Read it with the xcresulttool of Frostline's build tools."
WORDS = {'passed': 'Passed', 'flaky': 'Passed', 'skipped': 'Skipped', 'expected_failure': 'Expected Failure'}       # all others failed
SILENT = 'there is no result of this test, so nobody knows whether it passes'
OBJECTIVE = re.compile(r'@implementation\s+(\w+)|^\s*-\s*\(void\)\s*(test\w*)', re.M)


def write(path, outcomes):
    """Make the folder PATH with the results OUTCOMES, [(testrun.Bundle, [testrun.Result], [sentences])]. Returns PATH."""
    path = Path(path)
    path.mkdir(parents=True)                                                        # never over another one
    whole = path / (FILE + '.new')
    whole.write_text(json.dumps({'form': FORM, 'about': ABOUT, 'tests': tests(outcomes)}, indent=2, ensure_ascii=False) + '\n')
    whole.replace(path / FILE)
    return path


def tests(outcomes):
    """The answer of `xcresulttool get test-results tests`"""
    bundles = []
    for bundle, results, lacking in outcomes:
        old, tops = objective(bundle.sources), {}
        for one in results:
            target = one.test.target if bundle.package and one.test else bundle.name    # a package's bundle holds the tests of several targets
            place(tops.setdefault(target, node('UI test bundle' if bundle.kind == 'ui' else 'Unit test bundle', target)), one, old)
        if lacking:
            tops.setdefault(bundle.name, node('UI test bundle' if bundle.kind == 'ui' else 'Unit test bundle', bundle.name))['children'] += [node('Failure Message', text) for text in lacking]
        bundles += tops.values()
    plan = node('Test Plan', 'Tests', children=bundles)
    judged(plan)
    return {'devices': [], 'testNodes': [plan], 'testPlanConfigurations': []}


def node(kind, name, **more):
    return {'nodeType': kind, 'name': name, 'children': [], **more}


def place(top, one, old):
    """Put the Result ONE into TOP, the node of its bundle, below the suites that it is in"""
    suites, name = names(one, old)
    for at, suite in enumerate(suites):
        found = next((each for each in top['children'] if each['nodeType'] == 'Test Suite' and each['name'] == suite), None)
        if not found:
            found = node('Test Suite', suite, nodeIdentifier='/'.join(suites[:at + 1]))
            top['children'].append(found)
        top = found
    case = node('Test Case', name, nodeIdentifier='/'.join([*suites, name]), result=word(one.state), **lasted(one.seconds))
    if len(one.tries) > 1:
        case['children'] = [node('Repetition', 'Retry %d' % at if at else 'First Run', result=word(state), children=told(state, failures), **lasted(seconds)) for at, (state, seconds, failures) in enumerate(one.tries)]
    else:
        case['children'] = told(one.state, one.failures)
    top['children'].append(case)


def names(one, old):
    """([its suites, the outer one first], its name) as Xcode writes them: a method of Swift has brackets behind it, and one of Objective-C has none"""
    test = one.test
    if not test:                                                                    # it has a name for people, or it stands for a whole class
        return [], re.sub(r'^"(.*)"$', r'\1', one.name.partition('/')[2])
    if test.swift:
        return [*filter(None, test.suite.split('.'))], test.name
    suite = test.suite.rpartition('.')[2]
    return [suite], test.name + ('' if (suite, test.name) in old else '()')


def objective(sources):
    """{(class, method)} of the tests in SOURCES that are written in Objective-C"""
    found = set()
    for one in sources:
        if one.suffix in ('.m', '.mm') and one.is_file():
            suite = ''
            for each in OBJECTIVE.finditer(one.read_text(errors='replace')):
                suite = each[1] or suite
                found |= {(suite, each[2])} if each[2] else set()
    return found


def word(state):
    return WORDS.get(state, 'Failed')


def told(state, failures):
    """The nodes that say why a test did not pass, or was skipped"""
    if state not in ('skipped', 'expected_failure') and word(state) != 'Passed' and not failures:
        failures = [('', '', SILENT if state in ('missing', 'no-result') else 'it failed and did not say why')]
    return [node('Failure Message', '%s:%s: %s' % (os.path.basename(path), line, text), sourceLocation={'filePath': path, 'lineNumber': int(line)}) if path else node('Failure Message', text)
            for path, line, text in failures if word(state) != 'Passed']


def lasted(seconds):
    if seconds is None:
        return {}
    return {'durationInSeconds': seconds, 'duration': '%dm %ds' % divmod(round(seconds), 60) if seconds >= 60 else '%.3gs' % seconds}


def judged(top):
    """Fill in the result of TOP, and of all suites below it, from what is in them"""
    below = [one for one in top['children'] if one['nodeType'] != 'Failure Message']
    for one in below:
        if one['nodeType'] != 'Test Case':
            judged(one)
    seen = {one['result'] for one in below}
    top['result'] = 'Failed' if 'Failed' in seen or len(below) < len(top['children']) else 'Skipped' if seen == {'Skipped'} else 'Passed'


def failing(outcomes):
    """The tests that failed, as xcodebuild names them at its end: 'Suite.test()', and those of Swift Testing 'Suite/test()'"""
    found = []
    for bundle, results, _ in outcomes:
        old = objective(bundle.sources)
        for one in results:
            if not one.right and one.state != 'missing':
                suites, name = names(one, old)
                found.append(('/' if one.test and one.test.swift else '.').join([*suites, name]))
    return list(dict.fromkeys(found))
