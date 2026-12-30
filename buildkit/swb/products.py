"""Tests that are built once and run many times, elsewhere too: `flb xcodebuild build-for-testing` and `test-without-building`.

What a build leaves is what Xcode leaves: Build/Products of the derived data, with the bundles in CONFIGURATION-iphonesimulator and beside that folder one .xctestrun file for the
scheme, or one for each of its test plans. A run needs that folder and nothing else, neither the project nor these tools: every path in the file counts from the file itself.
The form is version 2 of xcodebuild.xctestrun(5)."""
import copy
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import time
from pathlib import Path

import flb
import testlist
import testrun
from commands import test
from listen import Fail, say
from testrun import PLATFORM, ROOT, Unproved

HOST, LOGIC = '__TESTHOST__', '/Library/Xcode/Agents/xctest'
LIBRARIES = ('.framework', '.dylib')


# ---------------------------------------------------------------- the file
def file_name(scheme, plan, sdk):
    return '%s_iphonesimulator%s-arm64.xctestrun' % ('_'.join(filter(None, (scheme, plan))), sdk)


def files(folder, scheme, plan=None):
    """The .xctestrun files in FOLDER of SCHEME, or of its test plan PLAN, whichever SDK they were made with"""
    name = re.compile(re.escape('_'.join(filter(None, (scheme, plan)))) + r'_iphonesimulator[\d.]+-arm64\.xctestrun')
    return sorted(one for one in Path(folder).glob('*.xctestrun') if name.fullmatch(one.name))


def plain(one):
    """A test of Swift Testing as Xcode names it: 'Outer/Inner/test(label:)'"""
    return '/'.join([*filter(None, one.suite.split('.')), one.name])


def identifiers(bundle, words):
    """WORDS, 'Target/Suite/test' with what a person, a scheme or a test plan wrote, as an .xctestrun names tests: 'Suite', 'Suite/test' and for Swift Testing 'Suite/test(label:)'.
    A package's bundle has several modules, and the file has room for one: there each name has its module in front, and one of XCTest is there without it too.
    None when one of them means all of BUNDLE. No list of XCTest's tests is needed for that: the machine that builds may have no Frostline."""
    new, _ = testlist.swift_tests(bundle.program, bundle.name)
    classes = testlist.modules(bundle.program) if bundle.package else {}
    for one in new if bundle.package else ():
        one.target = one.module
    swift = (lambda one: one.identifier) if bundle.package else plain
    found = []

    def old(name):
        module = classes.get(name.partition('/')[0])
        return [name] + (['%s.%s' % (module, name)] if module else [])
    for word in words:
        target, _, rest = word.partition('/')
        mine = [one for one in new if testlist.means(word, one)]
        if not rest and not bundle.package:
            return None
        if not rest:                                                                # one of the targets in a package's bundle
            inside = [each for name, module in classes.items() if module == target for each in old(name)] + [swift(one) for one in mine]
            if not inside:
                raise Fail('%s: which tests are of the target %s cannot be told, as its classes are not of Swift. Name them: -only-testing:%s/CLASS' % (bundle.name, target, target))
            found += inside
        elif mine and any(testlist.same(one.name, rest.rpartition('/')[2], True) for one in mine):
            found += map(swift, mine)
        else:
            found += old(re.sub(r'\(\)$', '', rest))
    return list(dict.fromkeys(found))


def described(bundles, root, project, wish, scheme):
    """The .xctestrun for BUNDLES, which lie below ROOT"""
    made = testrun.described(bundles, root)
    for one, target in zip(bundles, made['TestConfigurations'][0]['TestTargets']):
        host, inside = target['TestHostPath'], target['TestBundlePath'].replace(HOST, target['TestHostPath'])
        target.update(DependentProductPaths=[*([host] if one.kind != 'logic' else []), inside, *filter(None, [target.get('UITargetAppPath')])],
                      SystemAttachmentLifetime='deleteOnSuccess', UserAttachmentLifetime='deleteOnSuccess')
        if one.kind == 'ui':
            del target['IsAppHostedTestBundle']                                     # Xcode 27 says it so
            target['IsXCTRunnerHostedTestBundle'] = True
            target.update(UITargetAppEnvironmentVariables=dict(one.variables), UITargetAppCommandLineArguments=list(one.arguments))
        if one.only is not None:
            target['OnlyTestIdentifiers'] = one.only
        if one.skip:
            target['SkipTestIdentifiers'] = one.skip
    made['ContainerInfo'] = {'ContainerName': project, 'SchemeName': scheme}
    made['TestConfigurations'][0]['Name'] = wish and wish.variant or 'Test Scheme Action'
    if wish and wish.plan:
        made['TestPlan'] = {'Name': wish.plan, 'IsDefault': wish.default}
    return made


def read(file, configurations=((), ())):
    """([testrun.Bundle], what is to be said of them) of the .xctestrun FILE, of Xcode's or of ours, version 1 or 2"""
    file = Path(file).absolute()
    try:
        said = plistlib.loads(file.read_bytes())
        if 'TestConfigurations' in said:
            every, (only, leave) = said['TestConfigurations'], configurations
            unknown = [one for one in (*only, *leave) if one not in [each.get('Name') for each in every]]
            chosen = [one for one in every if (one.get('Name') in only if only else one.get('IsEnabled', True)) and one.get('Name') not in leave]
            if unknown or not chosen:
                raise Fail('%s has no test configuration %s; it has %s' % (file.name, ', '.join(unknown) or 'that is left', ', '.join(str(one.get('Name')) for one in every) or 'none'))
            targets = chosen[0]['TestTargets']
            notes = ['%s has %d configurations; the tests run once, in the first one, %s' % (file.name, len(chosen), chosen[0].get('Name'))] if len(chosen) > 1 else []
        else:
            if any(configurations):
                raise Fail('%s has no test configurations' % file.name)
            targets, notes = [dict(one, BlueprintName=one.get('BlueprintName', name)) for name, one in said.items() if isinstance(one, dict) and 'TestBundlePath' in one], []
        return [bundle_of(one, file.parent) for one in targets], notes
    except (OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException) as error:
        raise Fail('%s cannot be read as an .xctestrun file: %s' % (file, error if isinstance(error, OSError) else repr(error))) from error


def bundle_of(target, root):
    """The testrun.Bundle that TARGET of an .xctestrun names"""
    def place(text):
        path = Path(text.replace(ROOT, str(root)).replace(HOST, host))
        if '..' in path.parts or not path.is_relative_to(root):
            raise Fail('%s of the test products lies outside of them' % text)
        if not (path / 'Info.plist').is_file():
            raise Fail('the test products are not complete: there is no %s' % path)
        return path
    host = target.get('TestHostPath', '')
    logic = host.endswith(LOGIC) or not host
    host = '' if logic else str(place(host))
    path = place(target['TestBundlePath'])
    kind = 'ui' if target.get('IsUITestBundle') else 'logic' if logic else 'hosted'
    app = place(target['UITargetAppPath']) if target.get('UITargetAppPath') else Path(host) if kind == 'hosted' else None
    one = testrun.Bundle(target['BlueprintName'], kind, path, path.parent if logic else Path(host).parent, app, module=target.get('ProductModuleName'))
    one.variables, one.arguments = dict(target.get('EnvironmentVariables') or {}), list(target.get('CommandLineArguments') or [])
    one.package = path.stem == one.name + 'PackageTests'
    one.wanted, one.left_out = target.get('OnlyTestIdentifiers'), list(target.get('SkipTestIdentifiers') or [])
    return one


# ---------------------------------------------------------------- build
class Products(test.Tests):
    """The project of whose tests build() makes products. It gives the .xctestrun files."""
    def chosen_wish(self, path, named):
        """One for all test plans of the scheme, as their targets are built together. Each of them stands in self.plans."""
        plans, schemes, options = flb.ours('testplan'), flb.ours('schemes'), self.options
        self.plans, scheme = [], schemes.find(path, options.scheme)
        for one in [options.plan] if options.plan else [*(plans.plans(scheme) if scheme.file else ())] or [None]:
            wish = plans.choose(path, named, options.scheme, one, options.configurations)
            self.plans += [wish] if wish else []
        if not self.plans:
            return None
        whole = copy.copy(self.plans[0])
        whole.targets = list(dict.fromkeys(each for one in self.plans for each in one.targets))
        whole.off = [each for each in dict.fromkeys(each for one in self.plans for each in one.off) if each not in whole.targets]
        whole.notes = list(dict.fromkeys(each for one in self.plans for each in one.notes))
        whole.only, whole.leave, whole.variables, whole.arguments = {}, {}, {}, []       # each plan has its own: of_plan()
        return whole

    def by_scheme(self, path):
        return True                                                                 # with all that it builds for testing, as Xcode does

    def make(self):
        """Build, and write the files. They are taken away first: after a build that failed nobody runs the tests of an earlier one."""
        products, scheme = self.derived / 'Build/Products', self.options.scheme
        old = files(products, scheme, self.options.plan) if products.is_dir() else []
        if products.is_dir() and not self.options.plan and self.kind != 'package':
            found = flb.ours('schemes').find(self.root, scheme)
            old += [each for one in (flb.ours('testplan').plans(found) if found.file else ()) for each in files(products, scheme, one)]
        for one in old:
            one.unlink(missing_ok=True)
        self.plans = []
        bundles = self.build()
        folder = products / (self.config + '-iphonesimulator')
        bundles = [self.placed(one, folder) for one in bundles]
        made = []
        for wish in self.plans or [None]:
            mine = self.of_plan(bundles, wish)
            if not mine:
                say('warning: the test plan %s leaves no test over, so there is no file for it' % wish.plan if wish and wish.plan else 'warning: no test is left over')
                continue
            file = products / file_name(scheme, wish and wish.plan, flb.sdk_version())
            file.write_bytes(plistlib.dumps(described(mine, products, self.root.stem, wish, scheme)))
            made.append(file)
        if not made:
            raise Unproved('no test is chosen')
        for one in bundles:
            for place in testrun.reads_its_source(one.sources):
                say('warning: %s reads files beside its sources, in %s. Elsewhere it does not find them, on a Mac either' % (one.name, place))
        return made, bundles

    def placed(self, bundle, folder):
        """The BUNDLE of a package, which SwiftPM made, in FOLDER with the others. What it needs lies in it: two packages can have libraries of one name."""
        if not bundle.package:
            return bundle
        made = folder / bundle.path.name
        shutil.rmtree(made, ignore_errors=True)
        shutil.copytree(bundle.path, made, symlinks=True)
        for one in sorted(bundle.path.parent.iterdir()):
            if one != bundle.path:
                place = made / 'Frameworks' / one.name if one.suffix in LIBRARIES else made / one.name
                place.parent.mkdir(exist_ok=True)
                shutil.copytree(one, place, symlinks=True) if one.is_dir() else shutil.copy2(one, place)
        bundle.path, bundle.folder, bundle.shown = made, folder, []
        return bundle

    def of_plan(self, bundles, wish):
        """Copies of BUNDLES with what WISH, and the words of the person, say of each: which tests run, with which variables"""
        found, options, self.wish = [], self.options, wish
        for one in map(copy.copy, bundles):
            only = [word for word in options.only or () if self.of_bundle(word, one)]
            if options.only and not only:
                continue
            if wish:                                                                # a target that one plan leaves out can be there for another
                tested = [name for name in one.targets if wish.knows(name) if only or name in dict(wish.targets)]
                if not tested:
                    continue
                self.asked(one, tested, self.root)
            words = only or one.wanted
            one.only = None if words is None else identifiers(one, words)
            one.skip = identifiers(one, [*([] if only else one.left_out), *(word for word in options.skip or () if self.of_bundle(word, one))])
            deep = [each for each in [*(one.only or ()), *(one.skip or ())] if each.count('/') > 1]
            if deep:
                say('warning: %s: `frostline test xctest` does not find a test by its name when its suite is inside of another suite: %s. `flb xcodebuild test-without-building` does' % (one.name, ', '.join(deep)))
            if one.only != [] and one.skip is not None:                             # an empty list would mean that all of them run
                found.append(one)
        return found

    @staticmethod
    def of_bundle(word, bundle):
        target = word.partition('/')[0]
        return target == bundle.name or bundle.targets is None or target in bundle.targets


# ---------------------------------------------------------------- run
class Built(test.Tests):
    """Products in the place of a project: nothing is built, and the project need not be there. PROJECT: (its path, its configuration) when it is; then a failure can name its source."""
    done, kind, scheme, place = 'read', 'built', None, None

    def __init__(self, file, options, project=None):
        self.file, self.options, self.project, self.jobs = Path(file).resolve(), options, project, options.jobs or 1
        self.root = self.path = self.file.parent
        self.work = flb.cache() / ('built-%s-%s' % (re.sub(r'[^A-Za-z0-9_.-]', '-', self.file.stem), hashlib.sha256(str(self.file).encode()).hexdigest()[:8]))

    def build(self):
        self.lock()
        bundles, notes = read(self.file, self.options.configurations)
        for one in notes:
            say(one)
        if not bundles:
            raise Unproved('%s names no test target' % self.file)
        if self.project:
            path, config = self.project
            known = {one['name']: one['sources'] for one in flb.ours('project').tests(str(path), config)}
            for one in bundles:
                one.sources, one.root = [Path(each) for each in known.get(one.name, ())], path.parent
        return bundles


# ---------------------------------------------------------------- the actions of a line of xcodebuild (commands/xcodebuild.py)
def options_of(line, path, given):
    """The options of `flb test` for LINE, whose other words are in GIVEN"""
    words = test.parsed([path])
    words.scheme, words.plan, words.only, words.skip = line.one('-scheme'), line.one('-testPlan'), line.given.get('-only-testing'), line.given.get('-skip-testing')
    words.configurations = tuple(line.given.get('-only-test-configuration', ())), tuple(line.given.get('-skip-test-configuration', ()))
    words.config, words.jobs, words.words, words.settings, words.data, words.targets = given.config, given.jobs, given.words, given.settings, given.data, None
    return words


def build(options):
    """build-for-testing. Returns when the products are there."""
    began, project = time.monotonic(), flb.checked(Products(options.path, options))
    known = options.targets or [*dict.fromkeys([*(one['name'] for one in flb.ours('project').tests(str(project.root), project.config)), *flb.ours('testplan').targets(project.root),
                                                    *flb.ours('project').package_tests(str(project.root))])]
    for word in (*(options.only or ()), *(options.skip or ())):
        if word.partition('/')[0] not in known:                                     # xcodebuild wants the target first, and here nobody can look for a test by its name alone
            raise Fail('%s: there is no test target %s; there are: %s' % (word, word.partition('/')[0], ', '.join(known)))
    made, bundles = project.make()
    say('built for testing in %.1f s: %s' % (time.monotonic() - began, ', '.join(sorted(one.name for one in bundles))))
    for one in made:
        say('test products: %s' % one)


def found(options, derived, scheme):
    """The .xctestrun of an earlier build-for-testing in DERIVED"""
    folder, plan = derived / 'Build/Products', options.plan
    here = files(folder, scheme, plan)
    if not here and not plan and Path(options.path).suffix in ('.xcodeproj', '.xcworkspace'):
        one = flb.ours('schemes').find(options.path, scheme)
        plans = flb.ours('testplan').plans(one) if one.file else {}
        first = next((name for name, each in plans.items() if each.get('default') == 'YES'), None) or next(iter(plans), None)
        here = files(folder, scheme, first) if first else []
    if not here:
        raise Unproved('there are no test products of the scheme %s%s in %s: run build-for-testing first, with the same words, or name the file with -xctestrun' % (scheme, ', test plan ' + plan if plan else '', folder))
    return max(here, key=lambda one: one.stat().st_mtime)


def run_built(options, project=None, derived=None):
    """test-without-building, for the file OPTIONS.path or for what lies in DERIVED. Returns the exit status of `flb test`."""
    file = Path(options.path) if derived is None else found(options, derived, options.scheme)
    say('the tests of %s' % file)
    return test.tested(options, Built(file, options, project))


def of_package(folder):
    """(what Xcode calls the schemes of the Swift package in FOLDER: the package, all of it, and its products; its test targets)"""
    done = subprocess.run([flb.KIT / 'swift/usr/bin/swift', 'package', '--package-path', folder, '--scratch-path', flb.cache() / ('package-' + folder.name) / 'described', 'dump-package'], stdout=subprocess.PIPE,
                          env=dict(flb.Project.base, SWIFT_EXEC_MANIFEST=str(flb.KIT / 'swb/manifest-swiftc')))
    if done.returncode:
        raise Fail('Swift could not read %s/Package.swift' % folder)
    said = json.loads(done.stdout)
    return list(dict.fromkeys([said['name'], said['name'] + '-Package', *(one['name'] for one in said['products'])])), [one['name'] for one in said['targets'] if one['type'] == 'test']
