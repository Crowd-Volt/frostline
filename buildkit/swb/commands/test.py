"""flb test: build the tests of a project or a package, run them on a Frostline phone, and say what failed first."""
import argparse
import hashlib
import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

import flb
from listen import Fail, run, say
from testrun import Unproved

HELP = """Tests inside of an app (XCTest, Swift Testing), tests without one, UI tests, and the tests of a Swift package.
An Xcode project's scheme says which of them run, in which configuration and with which variables; without a scheme it is all of them.

On standard output come the failures, each as FILE:LINE: error: TARGET/SUITE/TEST: what went wrong, then every test with its result, then the count.
Exit status: 0 every chosen test ran and none failed; 1 a test failed or ended the app, or the code does not compile; 3 nothing is proved: tests without a
result, none chosen, no phone, or no XCTest files."""
ADVICE = """this kit has no XCTest files. They are no part of the iOS SDK; Xcode has them beside it. Once, with the same Xcode.app or .xip that the SDK came from:
  toolchain/setup.sh --tests PATH          (PATH: Xcode.app, or its folder iPhoneSimulator.platform)
The phone needs them too: sudo bash /opt/frostline/install/install.sh --yes --xctest-platform PATH"""
UNPROVED = 3
MOST = 5                                                                           # failures of one test that are printed
NOT_FOR_A_RUN = ('.swiftmodule', '.a', '.o', '.dSYM', '.xctestrun', '.modulemap', '.swiftinterface')


class Tests(flb.Project):
    """The project as flb builds it, with its test bundles in the place of the app. build() gives [testrun.Bundle]."""
    done = 'built'

    def __init__(self, path, options):
        super().__init__(path, options)
        self.config, self.wish = options.config or 'Debug', None
        if self.kind == 'swift':
            raise Fail('%s is a folder of Swift files, and only an Xcode project or a Swift package has tests' % path)

    # ------------------------------------------------------------ an Xcode project or workspace
    def xcode(self, path=None):
        path, project, plans = path or self.root, flb.ours('project'), flb.ours('testplan')
        try:
            there = {}
            for one in project.tests(str(path), self.config):
                there.setdefault(one['name'], one)
            known = [*there, *plans.targets(path)]
            local = project.package_tests(str(path)) if not known or any(one not in known for one in self.said()) else {}
            named = self.named([*known, *local])
            wish = self.wish = self.chosen_wish(path, named)
        except ValueError as error:
            raise Fail(str(error)) from error
        for note in wish.notes if wish else ():
            say(note)
        if wish and not self.options.config:
            self.config = wish.configuration
        wanted = named or ([name for name, _ in wish.targets] if wish else list(there or local))
        wanted = [name for name in wanted if name not in (self.options.skip or ())]              # not built either
        if not wanted and (named or wish or there or local):
            raise Unproved('no test is chosen')
        folders = dict(local, **dict((*wish.off, *wish.targets)) if wish else {})
        mine = [name for name in wanted if name in there]
        packages = {}
        for name in wanted:
            if name not in there and (folders.get(name) or Path()).joinpath('Package.swift').is_file():
                packages.setdefault(folders[name], []).append(name)
            elif name not in there:
                say('warning: %s is not tested: it is no test target for iOS in %s' % (name, path.name))
        if not mine and not packages:
            raise Unproved('%s has no tests for iOS%s' % (path.name, '' if there or not wish else ' in the scheme ' + wish.name))
        bundles = self.targets(path, [there[name] for name in mine]) if mine else []
        for one in bundles:
            self.asked(one, [one.name], path)
        for one in self.package_tests(packages, path) if packages else ():
            self.asked(one, one.wanted, path)
            bundles.append(one)
        return bundles

    def chosen_wish(self, path, named):
        """What the scheme says (testplan.Wish), or None"""
        return flb.ours('testplan').choose(path, named, self.options.scheme, self.options.plan, self.options.configurations)

    def said(self):
        return [one.split('/')[0] for one in (*filter(None, [self.options.target]), *(self.options.only or ()))]

    def named(self, targets):
        """The test targets that the person names, with --target or in front of a test"""
        said = [one.split('/')[0] for one in self.options.only or ()]
        found = list(dict.fromkeys([*filter(None, [self.options.target]), *(one for one in said if one in targets)]))
        if self.options.target and self.options.target not in targets:
            raise Fail('there is no test target %s; there are: %s' % (self.options.target, ', '.join(dict.fromkeys(targets)) or 'none'))
        return found if self.options.target or found and all(one in targets for one in said) else []

    def asked(self, bundle, targets, path):
        """Give BUNDLE, which holds the tests of TARGETS, what the scheme says about them"""
        if not self.wish:
            return
        plans, values = flb.ours('testplan'), {'SRCROOT': str(path.parent), 'PROJECT_DIR': str(path.parent), 'SOURCE_ROOT': str(path.parent), 'CONFIGURATION': self.config}
        bundle.variables = {name: plans.expanded(value, values) for name, value in self.wish.variables.items()}
        bundle.arguments = [word for one in self.wish.arguments for word in words_of(plans.expanded(one, values))]
        if bundle.arguments and bundle.kind == 'logic':
            say('warning: %s runs without an app, and without the arguments that the scheme %s gives: %s' % (bundle.name, self.wish.name, ' '.join(bundle.arguments)))
        bundle.wanted = [word for target in targets for word in (['%s/%s' % (target, one) for one in self.wish.only[target]] if target in self.wish.only else [target])]
        bundle.left_out = ['%s/%s' % (target, one) for target in targets for one in self.wish.leave.get(target, ())]
        if bundle.kind == 'ui' and (bundle.variables or bundle.arguments):
            say('warning: %s: the variables and arguments of the scheme %s reach the tests, and on a Frostline phone not the app that they start; `launchEnvironment` and `launchArguments` in the test do' % (bundle.name, self.wish.name))

    def targets(self, path, found):
        """Build the test targets FOUND (project.tests) together with the apps that they need: one build, which `flb run` goes on from"""
        self.test_files()
        names = [*dict.fromkeys(one['app'] for one in found if one['app']), *(one['name'] for one in found)]
        work = self.work / 'xcode'
        self.look(path, names[0], False)
        more, data = flb.ours('pods.npm').settings() if self.kind == 'javascript' else [], ['--data', self.derived] if vars(self.options).get('data') else []
        app = next((one['app'] for one in found if one['app']), None)
        by, first, others = (['--scheme', '--for', 'Testing'], self.options.scheme, names) if self.by_scheme(path) else (self.scripts(path, app), names[0], names[1:])
        run([flb.BKIT, 'swb', *by, *data, *self.words, *(word for name in others for word in ('--also', name)), path, first, work, self.config, *more, *self.settings], self.work / 'build.log', env=self.environment())
        folder, bundles = self.derived / 'Build/Products' / (self.config + '-iphonesimulator'), []
        for one in found:
            # CocoaPods' script for frameworks leaves an empty folder of that name beside the app, on a Mac too
            places = [each for each in (folder / one['product'], *sorted(folder.glob('*.app/PlugIns/' + one['product']))) if (each / 'Info.plist').is_file()]
            if one['kind'] == 'ui':
                places = [each for each in places if each.parents[1].name.endswith('-Runner.app')]
            if len(places) != 1:
                raise Fail('%s was built, but its bundle %s is %s' % (one['name'], one['product'], 'not there' if not places else 'there twice: ' + ', '.join(map(str, places))))
            inside = places[0].parents[1] if places[0].parent.name == 'PlugIns' else None
            app = self.app_of(folder, one['app']) if one['kind'] == 'ui' else inside
            bundles.append(flb.ours('testrun').Bundle(one['name'], one['kind'] if one['kind'] == 'ui' else 'hosted' if inside else 'logic', places[0], folder, app, one['sources'], root=path.parent))
        return bundles

    def by_scheme(self, path):
        """Whether the scheme that the person named builds the tests, with all that it builds for them: when it has scripts of its own, which can make files that the tests need"""
        scheme = flb.ours('schemes').find(path, self.options.scheme) if self.options.scheme else None
        return bool(scheme and not self.options.no_scripts and (scheme.actions('Pre') or scheme.actions('Post')))

    def scripts(self, path, app):
        """The words with which the scripts run that a scheme has for a build: the scheme that says what is tested, or when that has none, the one by which APP would be built"""
        schemes = flb.ours('schemes')
        if self.options.no_scripts:
            return []
        name = self.options.scheme or self.wish and self.wish.name
        taken = schemes.find(path, name) if name else None
        if not (taken and schemes.scripts(taken)):
            taken = schemes.with_scripts(path, app, self.config)[0] if app and not self.options.scheme else None
        if not taken:
            return []
        schemes.once('flb: the scripts that the scheme %s has for a build run with this one' % taken.name)
        return ['--scripts', taken.name]

    @staticmethod
    def app_of(folder, target):
        """The app that the target TARGET made. Its name can differ from the target's, and it is the one that is no runner."""
        if (folder / ('%s.app' % target)).is_dir():
            return folder / ('%s.app' % target)
        apps = [one for one in sorted(folder.glob('*.app')) if not one.name.endswith('-Runner.app')]
        if len(apps) != 1 and target:
            raise Fail('which app does the target %s make? There are %s' % (target, ', '.join(one.name for one in apps) or 'none'))
        return apps[0] if apps else None

    def javascript(self):
        """An app that has no JavaScript inside takes it from Metro in its tests too, and those that wait for the screen fail without a word about that"""
        bundles = super().javascript()
        if self.config == 'Debug' and not self.options.list and any(one.kind != 'logic' for one in bundles):
            try:
                flb.metro(8081)
            except Fail as error:
                say('warning: the app will have no JavaScript. %s' % error)
        return bundles

    # ------------------------------------------------------------ a Swift package
    def package(self):
        return self.package_tests({self.root: [self.options.target] if self.options.target else None})

    def package_tests(self, wanted, project=None):
        """The tests of packages, one bundle for each: SwiftPM builds all test targets of a package into one program. WANTED: {folder: the targets whose tests run, or None for all}.
        PROJECT: the project or workspace that they belong to. Then they are built together, and with the versions of other packages that the project's lock file names."""
        files, folders = self.test_files(), list(wanted)
        work, mode = self.work / 'package-tests', 'release' if self.config.lower().startswith('release') else 'debug'
        work.mkdir(parents=True, exist_ok=True)
        compiler = ['-F%s/Library/Frameworks' % files, '-I%s/usr/lib' % files]
        linker = ['-F%s/Library/Frameworks' % files, '-F%s/Library/PrivateFrameworks' % files, '-L%s/usr/lib' % files, '-lXCTestSwiftSupport', self.beside(work), self.older_ios(work)]
        # by the toolset, which SwiftPM uses for iOS alone: the package's macros and plugins are programs of this machine
        flags = [word for option, words in (('--target-swiftc', compiler), ('--target-linker', linker)) for one in words for word in (option, one)]
        environment = dict(self.environment(), SWIFT_EXEC_MANIFEST=str(flb.KIT / 'swb/manifest-swiftc'))
        together = ['--multiroot-data-file', self.together(work, folders, project)] if project else []
        run([flb.BKIT, 'spm', '--build-tests', '-c', mode, *together, '--package-path', folders[0], '--scratch-path', work / 'build', '-j', self.jobs, *flags], self.work / 'build.log', env=environment)
        places, bundles = [one for one in (work / 'build').glob('arm64-apple-ios*-simulator/' + mode) if one.parent.is_dir() and not one.parent.is_symlink()], []
        shutil.rmtree(work / 'products', ignore_errors=True)
        for root, names in wanted.items():
            manifest = (root / 'Package.swift').read_text(errors='replace')
            name = (re.search(r'\bPackage\(\s*name:\s*"([^"]+)"', manifest) or [None, root.name])[1]
            # Those of other packages lie there from earlier builds, and one of a package that has lost its tests since
            found = {one.name: one for place in places for one in place.glob('*.xctest') if not one.is_symlink() and 'testTarget' in manifest}
            made = [found[name + 'PackageTests.xctest']] if name + 'PackageTests.xctest' in found else list(found.values()) if len(wanted) == 1 else []
            if len(made) != 1:
                raise Unproved('the package %s has no tests' % name) if not made else Fail('SwiftPM made several test bundles: %s' % ', '.join(map(str, made)))
            folder = work / 'products' / root.name / (mode + '-iphonesimulator')
            bundle = flb.ours('testrun').Bundle(name, 'logic', self.flat(made[0], folder), folder, sources=[one for one in sorted(root.rglob('*')) if one.suffix in ('.swift', '.m', '.mm') and '.build' not in one.parts], root=root)
            bundle.package, bundle.wanted, bundle.targets = True, names, names
            for one in made[0].parent.glob('*.bundle'):                             # Bundle.module looks for them where SwiftPM made them, and the phone shows that folder with nothing else in it
                shutil.copytree(one, folder.parent / 'resources' / one.name, symlinks=True)
                bundle.shown = ['%s=%s' % (folder.parent / 'resources', made[0].parent)]
            bundles.append(bundle)
        return bundles

    @staticmethod
    def together(work, folders, project):
        """A workspace of FOLDERS for SwiftPM, with a copy of the lock file of PROJECT. The project itself is not changed."""
        made, inside = work / 'packages.xcworkspace', 'xcshareddata/swiftpm/Package.resolved'
        (made / inside).parent.mkdir(parents=True, exist_ok=True)
        (made / 'contents.xcworkspacedata').write_text('<?xml version="1.0" encoding="UTF-8"?>\n<Workspace version="1.0">\n%s</Workspace>\n'
                                                       % ''.join('<FileRef location=%s></FileRef>\n' % quoteattr('absolute:%s' % one) for one in folders))
        locks = [one for one in (project / inside, project / 'project.xcworkspace' / inside, *sorted(project.parent.glob('*.xcworkspace/' + inside))) if one.is_file()]
        shutil.copyfile(locks[0], made / inside) if locks else (made / inside).unlink(missing_ok=True)
        return made

    @staticmethod
    def flat(made, folder):
        """The bundle MADE by SwiftPM, which has the shape of the Mac's, in the shape of iOS, with the package's libraries and resources beside it as Xcode lays them"""
        name, bundle = made.stem, folder / made.name
        bundle.mkdir(parents=True)
        shutil.copy2(next(one for one in (made / 'Contents/MacOS' / name, made / name) if one.is_file()), bundle / name)
        (bundle / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': name, 'CFBundleIdentifier': 'dev.example.' + re.sub(r'[^A-Za-z0-9.-]', '-', name), 'CFBundleName': name,
                                                            'CFBundlePackageType': 'BNDL', 'CFBundleSupportedPlatforms': ['iPhoneSimulator'], 'CFBundleVersion': '1', 'CFBundleShortVersionString': '1.0'}))
        for one in made.parent.iterdir():
            if one.suffix in ('.framework', '.bundle'):
                shutil.copytree(one, folder / one.name, symlinks=True)
            elif one.suffix == '.dylib':
                shutil.copy2(one, folder / one.name)
        return bundle

    def beside(self, work):
        """testing/resources.c as an object file: with it a package's tests find their resources beside themselves when they run elsewhere (products.py)"""
        source = flb.SWB / 'testing/resources.c'
        made = work / ('resources-%s.o' % hashlib.sha256(source.read_bytes()).hexdigest()[:16])
        if not made.is_file():
            run([flb.BKIT, 'clang', '-Wno-unused-command-line-argument', '-O2', '-c', source, '-o', made], self.work / 'build.log', env=dict(self.environment(), BKIT_TARGET='arm64-apple-ios13.0-simulator'))
        return made

    def older_ios(self, work):
        """swb/compat as a library: what Swift adds to programs for older versions of iOS. The engine's builds have one of their own (build.py)."""
        library, objects = work / 'libflswiftcompat.a', []
        if not library.is_file():
            for source in sorted((flb.SWB / 'compat').glob('*.c')):
                objects.append(work / (source.stem + '.o'))
                run([flb.BKIT, 'clang', '-Wno-unused-command-line-argument', '-O2', '-fblocks', '-c', source, '-o', objects[-1]], self.work / 'build.log', env=dict(self.environment(), BKIT_TARGET='arm64-apple-ios13.0-simulator'))
            subprocess.run([flb.KIT / 'swift/usr/bin/llvm-ar', 'rcs', library, *objects], check=True)
        return library

    def failures(self):
        """testing/failures.m as a library, made once for each version of it"""
        source = flb.SWB / 'testing/failures.m'
        library = self.work / 'helpers' / hashlib.sha256(source.read_bytes()).hexdigest()[:16] / flb.ours('testrun').FAILURES
        if not library.is_file():
            library.parent.mkdir(parents=True, exist_ok=True)
            run([flb.BKIT, 'clang', '-Wno-unused-command-line-argument', '-fobjc-arc', '-dynamiclib', '-framework', 'Foundation', '-install_name', '@rpath/' + library.name, source, '-o', library], self.work / 'helpers.log',
                env=dict(self.environment(), BKIT_TARGET='arm64-apple-ios13.0-simulator'))
        return library

    # ------------------------------------------------------------ XCTest
    def test_files(self):
        """The folder with XCTest, Swift Testing and what UI tests need"""
        files = flb.ours('testfiles')
        folder = files.of_kit(flb.KIT)
        if not folder:
            raise Unproved(ADVICE)
        lacks = files.missing(folder)
        if lacks:
            raise Unproved('the XCTest files in %s are not complete: %s' % (folder, '; '.join('%s (for %s)' % (', '.join(paths), use) for use, paths in lacks.items())))
        of, sdk = files.version(folder), flb.sdk_version()
        if of and of.split('.')[:2] != sdk.split('.')[:2]:
            say('warning: the XCTest files are those of Xcode %s, and the SDK is that of iOS %s; take both from one Xcode' % (of, sdk))
        return folder


def words_of(text):
    """An argument of a scheme can hold several words, as in a shell"""
    try:
        return shlex.split(text)
    except ValueError:
        return [text]


# ---------------------------------------------------------------- choose, run, tell
def choose(bundles, options):
    """Fill in Bundle.chosen: None is all. Raises when a word of the person names no test."""
    lists = flb.ours('testlist')
    known = [test for one in bundles for test in one.tests]
    unknown = [word for word in options.only or () if not any(lists.means(word, test) for test in known)]
    if unknown:
        near = [name for word in unknown for name in lists.near(word, known)]
        raise Unproved('no test is called %s%s. `flb test --list` shows all %d' % (', '.join(unknown), '. Near to it: ' + ', '.join(dict.fromkeys(near)) if near else '', len(known)))
    for one in bundles:
        mine = [word for word in options.only or () if any(lists.means(word, test) for test in one.tests)] if options.only else None
        # A scheme that leaves a test out does not keep a person from asking for it.
        chosen, _, _ = lists.chosen(one.tests, mine if options.only else one.wanted, options.skip or () if options.only else [*one.left_out, *(options.skip or ())])
        one.chosen = None if len(chosen) == len(one.tests) else chosen


def lean(bundle, folder, library):
    """Give BUNDLE a folder with only the products that its run needs, as links: Frostline copies all that lies in it, and a big app's folder has gigabytes of what only a linker reads.
    LIBRARY: testing/failures.m, which goes with it"""
    shutil.rmtree(folder, ignore_errors=True)
    made = folder / bundle.folder.name
    made.mkdir(parents=True)

    def linked(source, target):
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)
    inside = bundle.path.parents[1] if bundle.kind != 'logic' else bundle.path
    beside = [one for one in bundle.folder.iterdir() if one.suffix in ('.framework', '.dylib', '.bundle') or one.name == 'PackageFrameworks']
    for one in dict.fromkeys([inside, *([bundle.app] if bundle.app else []), *beside]):
        if one.is_dir():
            shutil.copytree(one, made / one.name, symlinks=True, copy_function=linked, ignore=lambda _, names: [name for name in names if name.endswith(NOT_FOR_A_RUN)])
        else:
            linked(one, made / one.name)
    place = made if bundle.kind == 'logic' else made / inside.name / 'Frameworks'
    place.mkdir(exist_ok=True)
    shutil.copy2(library, place)
    bundle.library = True
    bundle.path, bundle.app, bundle.folder = made / bundle.path.relative_to(bundle.folder), bundle.app and made / bundle.app.name, made
    return bundle


def failed(one):
    return not one.right and one.state != 'missing'


def short(text, lines=12, signs=400):
    """TEXT as far as a screen takes it. A value in it can be a whole document."""
    kept = [line if len(line) <= signs else '%s ... (%d characters more)' % (line[:signs], len(line) - signs) for line in text.splitlines()]
    return '\n'.join(kept if len(kept) <= lines else [*kept[:lines], '  ... (%d lines more)' % (len(kept) - lines)])


def tell_failures(bundle, results, lacking, kept):
    """What went wrong in one bundle, on standard output, as soon as it is known. KEPT, the folder with its results, has all that is too long for that."""
    for one in filter(failed, results):
        for path, line, text in one.failures[:MOST] or [('', '', 'it failed and did not say why')]:
            print('%serror: %s: %s' % ('%s:%s: ' % (path, line) if path else '', one.name, short(text)))
        if len(one.failures) > MOST:                                                # as an expectation in a loop does
            print('  and %d more in this test: %s' % (len(one.failures) - MOST, kept))
        if one.step:
            print('  after the step: %s' % one.step)
        if one.picture:
            print('  the screen at that moment: %s' % one.picture)
    for one in results:
        if one.state == 'flaky':
            path, line, text = (one.failures or [('', '', 'it did not say why')])[0]
            print('%swarning: %s: failed at first and passed when it ran again: %s' % ('%s:%s: ' % (path, line) if path else '', one.name, short(text)))
    for sentence in lacking:
        print('error: %s: %s' % (bundle.name, sentence))
    sys.stdout.flush()


def tell(outcomes, seconds, asked):
    """After the failures each test, then the count, on standard output. Returns the exit status."""
    told = flb.ours('testrun').told
    results = [one for _, some, _ in outcomes for one in some]
    wrong, lacking = any(map(failed, results)), any(sentences for _, _, sentences in outcomes)
    if wrong or lacking:
        print()
    for one in results:
        again = ', it ran %d times and never passed' % len(one.tries) if failed(one) and len(one.tries) > 1 else ''
        print('%-8s %s%s%s%s' % ({'missing': 'no result', 'expected_failure': 'passed'}.get(one.state, one.state), one.name, ' (%.3f s)' % one.seconds if one.seconds is not None else '', again,
                               ' (a failure that it expects)' if one.state == 'expected_failure' else ': ' + told(one.failures[0]) if one.state == 'skipped' and one.failures else ''))
    count = {state: sum(one.state == state for one in results) for state in ('failed', 'crashed', 'flaky', 'skipped', 'missing')}
    right = sum(one.right and one.state not in ('skipped', 'flaky') for one in results)
    words = ['%d passed' % right, *('%d %s' % (many, {'missing': 'without a result'}.get(state, state)) for state, many in count.items() if many)]
    print('%d test%s%s: %s, in %.1f s' % (len(results), '' if len(results) == 1 else 's', asked, ', '.join(words), seconds), flush=True)
    return 1 if wrong else UNPROVED if lacking or not (right or count['flaky']) else 0


def test(options):
    for one in (signal.SIGTERM, signal.SIGHUP):                                    # as Ctrl-C does: the phone of the tests ends too
        signal.signal(one, lambda number, _: sys.exit(128 + number))
    try:
        return tested(options)
    except Unproved as error:
        say(str(error))
        return UNPROVED


def tested(options, project=None):
    """PROJECT: Tests, or what stands in its place when the bundles are there already (swb/products.py)"""
    began = time.monotonic()
    project, runs = flb.checked(project or Tests(options.path, options)), flb.ours('testrun')
    if options.junit and not Path(options.junit).resolve().parent.is_dir():          # said now, and not after all tests have run
        raise Fail('--junit: there is no folder %s' % Path(options.junit).resolve().parent)
    if not options.list:
        runs.free(options.device)
    bundles = project.build()
    built = time.monotonic() - began
    say('%s in %.1f s: %s' % (project.done, built, ', '.join('%s (%s)' % (one.name, {'ui': 'UI tests', 'hosted': 'in ' + (one.app.name if one.app else 'an app'), 'logic': 'without an app'}[one.kind]) for one in bundles)))
    kept, phones = project.work / 'tests', {}
    for one in bundles:
        one.shown += [runs.seen(each, kept / 'shown') for each in runs.reads_its_source(one.sources)]
        phones[one.name] = phone = runs.Phone(options.device, 'flb-%s-' % project.work.name, kept / 'products' / re.sub(r'[^\w.-]', '_', one.name), kept / 'results', options.minutes, options.hang, options.runs)
        phone.describe(lean(one, phone.products, project.failures()))
        phone.names(one)
    choose(bundles, options)
    chosen = [one for one in bundles if one.chosen != [] and one.tests]
    if options.list:
        for one in chosen:
            print('\n'.join(map(str, one.tests if one.chosen is None else one.chosen)))
        return 0
    if not chosen:
        raise Unproved('no test is chosen' if any(one.tests for one in bundles) else 'there is no test in %s. One is a function with @Test before it, or in a class of XCTestCase a method whose name begins with test' % ', '.join(one.name for one in bundles))
    outcomes, began = [], time.monotonic()
    try:
        for one in sorted(chosen, key=lambda each: ('logic', 'hosted', 'ui').index(each.kind)):
            phone, start = phones[one.name], time.monotonic()
            phone.describe(one)
            try:
                results, lacking = phone.run(one)
            except Fail as error:                                                   # the others are run all the same
                results, lacking = [], [str(error)]
            outcomes.append((one, results, lacking))
            tell_failures(one, results, lacking, phone.folder(one))
            say('%s: %d of %d right in %.1f s' % (one.name, sum(each.right for each in results), len(results), time.monotonic() - start))
    finally:
        runs.down(options.device)
    options.outcomes = outcomes                                                     # for what `flb xcodebuild` leaves of a run (results.py)
    if options.junit:
        Path(options.junit).write_text(runs.junit(outcomes))
    many = sum(len(one.tests) for one in bundles)
    ran = sum(len(one.tests if one.chosen is None else one.chosen) for one in chosen)
    code = tell(outcomes, time.monotonic() - began, '' if ran == many else ' of %d' % many)
    say('what the phone said, test by test: %s' % (kept / 'results'))
    return code


def parsed(words):
    """The options that `flb test WORDS` has, for another command: flb itself reads the words of the one command alone that it was called with"""
    parser = argparse.ArgumentParser(prog='flb')
    add(parser.add_subparsers())
    return parser.parse_args(['test', *map(str, words)])


def add(commands):
    one = flb.project_words(commands.add_parser('test', help='build the tests and run them on a phone', description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter))
    one.set_defaults(call=test, config=None, configurations=((), ()), runs=1, outcomes=[])
    one.add_argument('--only', action='append', metavar='NAME', help='run only these: TARGET, TARGET/SUITE, TARGET/SUITE/TEST, or a suite or a test by its name alone; may be given several times')
    one.add_argument('--skip', action='append', metavar='NAME', help='leave these out, named in the same way')
    one.add_argument('--no-scripts', action='store_true', help='without the scripts that the scheme has for a build')
    one.add_argument('--plan', help='the test plan, when the scheme has several')
    one.add_argument('--list', action='store_true', help='build, say which tests would run, and run none')
    one.add_argument('--junit', metavar='FILE', help='write the results as JUnit\'s XML too')
    one.add_argument('--minutes', type=int, default=30, help='the most that one test bundle may take (30)')
    one.add_argument('--hang', type=int, metavar='SECONDS', help='stop a test that says nothing for so long (150, UI tests 600)')
    flb.phone_words(one, 'flb-test')
