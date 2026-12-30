"""What the Test action of an Xcode scheme and its test plan say: which targets are tested, in which configuration, with which variables and arguments, and which tests are left out.
What a name in them means is decided by testlist.py, which knows the tests."""
import json
import os
import re
from pathlib import Path

import schemes


class Unreadable(ValueError):
    pass


class Wish:
    """What is asked of a test run. TARGETS and OFF: [(name, the project or package folder it lies in)]; ONLY and LEAVE: {target: [names of tests]}"""
    def __init__(self, name):
        self.name, self.configuration, self.plan, self.variant, self.default = name, 'Debug', None, None, True       # VARIANT: which configuration of the plan; DEFAULT: whether it is the scheme's first plan
        self.targets, self.off, self.only, self.leave, self.variables, self.arguments, self.notes = [], [], {}, {}, {}, [], []

    def knows(self, target):
        return target in (name for name, _ in (*self.targets, *self.off))


def container(scheme, text):
    """Where TEXT, 'container:Some/Thing', leads: it counts from the folder that holds the project or the workspace of SCHEME"""
    kind, _, path = text.partition(':')
    return Path(os.path.normpath(path if kind == 'absolute' else os.path.join(scheme.beside, path)))


def enabled(one):
    return one.get('isEnabled', 'YES') != 'NO'


def plans(scheme):
    """{name: its element} of the test plans that SCHEME names"""
    return {Path(one.get('reference', '').partition(':')[2]).stem: one for one in scheme.xml.findall('TestAction/TestPlans/TestPlanReference')}


def of_scheme(scheme, plan=None, configurations=((), ())):
    """The Wish of SCHEME (schemes.Scheme, one that has a file). PLAN: the name of a test plan, when it is not the scheme's first choice. CONFIGURATIONS: the names of those of the plan
    that count, and of those that do not"""
    root, wish = scheme.xml, Wish(scheme.name)
    action = root.find('TestAction')
    if action is None:
        return wish
    wish.configuration = scheme.configuration('test')
    launch = root.find('LaunchAction')
    given = launch if launch is not None and action.get('shouldUseLaunchSchemeArgsEnv', 'YES') != 'NO' else action
    wish.variables = {one.get('key'): one.get('value', '') for one in given.findall('EnvironmentVariables/EnvironmentVariable') if enabled(one)}
    wish.arguments = [one.get('argument', '') for one in given.findall('CommandLineArguments/CommandLineArgument') if enabled(one)]
    for one in action.findall('Testables/TestableReference'):
        target = one.find('BuildableReference')
        if target is None:
            continue
        name = target.get('BlueprintName')
        (wish.off if one.get('skipped') == 'YES' else wish.targets).append((name, container(scheme, target.get('ReferencedContainer', ''))))
        for key, into in (('SkippedTests', wish.leave), ('SelectedTests', wish.only)):
            names = [test.get('Identifier') for test in one.findall(key + '/Test') if test.get('Identifier')]
            if names:
                into[name] = names
        if one.get('useTestSelectionWhitelist') == 'YES':                          # then what is not selected does not run
            wish.only.setdefault(name, [])
    known = plans(scheme)
    if plan and plan not in known:
        raise Unreadable('the scheme %s has no test plan %s%s' % (wish.name, plan, '; it has ' + ', '.join(known) if known else ''))
    first = next((name for name, one in known.items() if one.get('default') == 'YES'), None) or next(iter(known), None)
    chosen = plan or first
    if not chosen:
        if any(configurations):
            raise Unreadable('the scheme %s has no test plan, and only a test plan has test configurations' % wish.name)
        return wish
    wish.default = chosen == first
    return of_plan(scheme, container(scheme, known[chosen].get('reference', '')), wish, configurations)


def of_plan(scheme, file, wish, configurations=((), ())):
    """WISH with what the test plan FILE says in the place of the scheme's list of tests"""
    try:
        plan = json.loads(Path(file).read_text())
        options, every, (only, leave) = dict(plan.get('defaultOptions') or {}), plan.get('configurations') or [], configurations
        unknown = [one for one in (*only, *leave) if one not in [each.get('name') for each in every]]
        others = [one for one in every if (one.get('name') in only if only else one.get('enabled', True)) and one.get('name') not in leave]
        if others:                                                                 # its values win; variables are added one by one
            first = dict(others[0].get('options') or {})
            for key in ('environmentVariableEntries', 'commandLineArgumentEntries'):
                first[key] = [*(options.get(key) or []), *(first.get(key) or [])]
            options.update(first)
        if len(others) > 1:
            wish.notes.append('the test plan %s has %d configurations; the tests run once, in the first one, %s' % (Path(file).stem, len(others), others[0].get('name')))
        wish.variant = others[0].get('name') if others else None
        wish.plan, wish.targets, wish.off, wish.only, wish.leave = Path(file).stem, [], [], {}, {}
        wish.variables = dict(wish.variables, **{one['key']: one.get('value', '') for one in options.get('environmentVariableEntries') or [] if one.get('enabled', True)})
        wish.arguments = [*wish.arguments, *(one['argument'] for one in options.get('commandLineArgumentEntries') or [] if one.get('enabled', True))]
        for one in plan.get('testTargets') or []:
            name = one['target']['name']
            (wish.targets if one.get('enabled', True) else wish.off).append((name, container(scheme, one['target'].get('containerPath', ''))))
            for key, into in (('skippedTests', wish.leave), ('selectedTests', wish.only)):
                if one.get(key):
                    into[name] = names(one[key])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unreadable('the test plan %s cannot be read: %r' % (file, error)) from error
    if unknown or any(configurations) and not others:
        raise Unreadable('the test plan %s has no configuration %s; it has %s' % (Path(file).stem, ', '.join(unknown) or 'that is left', ', '.join(str(one.get('name')) for one in every) or 'none'))
    return wish


def names(chosen):
    """The names in a plan's selection: a list of 'Class/method()', or since Xcode 16 {"suites": [{"name": ..., "testFunctions": [...]}], "testFunctions": [...]}. A form that is
    neither is an error: a test that should have been left out would run, or the other way round."""
    if isinstance(chosen, list) and all(isinstance(one, str) for one in chosen):
        return chosen
    if not isinstance(chosen, dict) or set(chosen) - {'suites', 'testFunctions', 'xctestClasses'}:
        raise ValueError('an unknown form of a selection')
    found = list(chosen.get('testFunctions') or [])
    for key, functions in (('suites', 'testFunctions'), ('xctestClasses', 'xctestMethods')):
        waiting = [('', one) for one in chosen.get(key) or []]
        while waiting:
            above, one = waiting.pop(0)
            if set(one) - {'name', functions, 'suites'}:
                raise ValueError('an unknown form of a suite')
            suite, inner = above + one['name'], one.get('suites') or []
            found += ['%s/%s' % (suite, name) for name in one.get(functions) or []] or ([] if inner else [suite])
            waiting += [(suite + '/', each) for each in inner]
    return found


def readable(path, plan=None):
    """([Wish] of the schemes of PATH that can be read, or of those that have the test plan PLAN, {the name of another: what is wrong with it})"""
    found, wrong = [], {}
    for name, file in schemes.files(path).items():
        try:
            scheme = schemes.Scheme(name, path, file)
            if not plan or plan in plans(scheme):
                found.append(of_scheme(scheme, plan))
        except ValueError as error:                                                 # what is wrong with one is no matter to who tests another
            wrong[name] = 'the scheme %s is passed over: %s' % (name, error)
    return found, wrong


def targets(path):
    """The names of all targets that a scheme of PATH tests, those of packages too"""
    return list(dict.fromkeys(name for wish in readable(path)[0] for name, _ in (*wish.targets, *wish.off)))


def choose(path, wanted, scheme=None, plan=None, configurations=((), ())):
    """The Wish for the test targets WANTED (none: the ones that the scheme names) of the project or workspace PATH. When no SCHEME is named: the only one that tests them, or the
    one with the project's name, or the one that tests most. None when no scheme tests anything."""
    if scheme:
        chosen = schemes.find(path, scheme)                                         # one that Xcode makes by itself names no tests
        if not chosen.file and (plan or any(configurations)):
            raise Unreadable('the scheme %s has no file in the project, so it has no test plan either' % scheme)
        return of_scheme(chosen, plan, configurations) if chosen.file else None
    project, (wishes, wrong) = Path(path).stem, readable(path, plan)
    if plan and not wishes:
        raise Unreadable('\n'.join(['no scheme has the test plan %s' % plan, *wrong.values()]))
    if project in wrong and not wanted:                                            # this one would count, and other tests than its own would pass for them
        raise Unreadable(wrong[project].replace('is passed over', 'has the name of the project and is of no use. --scheme takes another one'))
    fit = [one for one in wishes if one.targets and all(one.knows(target) for target in wanted)]
    if not fit:
        if wrong and not wanted:                                                    # one of them may be the one that counts
            raise Unreadable('\n'.join(wrong.values()))
        return None
    best = next((one for one in fit if one.name == project), None) or max(fit, key=lambda one: len(one.targets))
    best.notes += wrong.values()
    others = [one.name for one in fit if one is not best]
    if others and not wanted:
        best.notes.append('the scheme %s says what is tested. --scheme takes another one: %s' % (best.name, ', '.join(others)))
    configurations = {one.configuration for one in fit}
    if wanted and len(configurations) > 1:                                         # a UI suite can need a configuration of its own
        best.notes.append('built as %s, as the scheme %s says; others that test this say %s (--scheme, --config)' % (best.configuration, best.name, ', '.join(sorted(configurations - {best.configuration}))))
    return best


def expanded(text, values):
    """TEXT with the build settings $(NAME) that VALUES has, as Xcode puts them into a scheme's variables and arguments"""
    return re.sub(r'\$\((\w+)\)|\$\{(\w+)\}', lambda found: values.get(found[1] or found[2], found[0]), text)
