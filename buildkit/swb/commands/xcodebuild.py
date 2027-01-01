"""flb xcodebuild WORDS...: a line of xcodebuild, as it stands in a script or in the file of a CI, done with these tools.

  flb xcodebuild -scheme App -destination 'generic/platform=iOS Simulator' -derivedDataPath build
  flb xcodebuild -workspace App.xcworkspace -scheme App -configuration Release -sdk iphonesimulator SETTING=value clean build
  flb xcodebuild build-for-testing -scheme App -sdk iphonesimulator -derivedDataPath build
  flb xcodebuild test-without-building -xctestrun build/Build/Products/App_iphonesimulator27.3-arm64.xctestrun
  flb xcodebuild archive -scheme App -destination generic/platform=iOS -archivePath build/App.xcarchive
  flb xcodebuild -exportArchive -archivePath build/App.xcarchive -exportOptionsPlist ExportOptions.plist -exportPath build/out

Actions: build (when none is named), clean, test; archive makes an .xcarchive of the scheme's app for a real iPhone, with its .dSYM, at -archivePath PATH; build-for-testing builds the app and all test targets of the scheme and writes an .xctestrun file, one for each test plan;
         test-without-building runs what it left, by the scheme or by -xctestrun FILE, on any machine that has these tools and Frostline
Which project:   -project FILE, -workspace FILE, else the one in this folder
What is built:   -scheme NAME, or -target NAME (more than once); -configuration NAME; NAME=VALUE and -xcconfig FILE for build settings
For what:        -sdk iphonesimulator, or -destination with platform=iOS Simulator; -sdk iphoneos or generic/platform=iOS for a real iPhone, when the kit has that SDK (docs/iphone.md)
Where it lies:   -derivedDataPath FOLDER (then the app is in FOLDER/Build/Products/CONFIGURATION-iphonesimulator, or -iphoneos), -clonedSourcePackagesDirPath FOLDER
Questions:       -list, -showBuildSettings, -showdestinations, -showsdks, -version (the first two and -showsdks with -json); -resolvePackageDependencies fetches the packages
                 -convert-project pbxproj puts the older format in the place of Xcode 27's project.xcproj
An .ipa:         -exportArchive makes one of an archive, with -archivePath, -exportOptionsPlist and -exportPath (docs/xcodebuild.md). Nothing is sent to Apple or asked there
                 It is signed when the line names your certificate, in words that Xcode does not have: -signingCertificate FILE.p12, -provisioningProfile FILE or FOLDER (more than once),
                 and for the password -signingPasswordFile FILE or -signingPasswordVariable NAME
Which tests:     -testPlan NAME, -only-testing:TARGET/SUITE/TEST, -skip-testing:..., -only-test-configuration NAME, -skip-test-configuration NAME
Results:         -resultBundlePath FOLDER.xcresult, else with -derivedDataPath a new one in Logs/Test there: the results of a run of tests in Frostline's own form, which the
                 xcresulttool of these tools reads. It is not Apple's format, and Xcode does not open it.
Also:            -quiet, -jobs N, -onlyUsePackageVersionsFromResolvedFile

What the line asks for and these tools cannot do ends it with one sentence that says what to do instead. A word that they do not know ends it too. What has no effect
here is said once. The warnings and errors of a build go to the standard output, as xcodebuild's do, and what flb itself says to the other one.
Statuses are those of xcodebuild: 0; 64 for a mistake in the line; 65 when the build failed; 66 when there is no such project; 70 for what cannot be done here."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import flb
import xcodeline
from commands import ipa
from listen import Fail, say
from xcodeline import DATA, NO_INPUT, SOFTWARE, USAGE, Refused


def add(commands):
    # no word of the line is one of flb's own: with another sign for options all of them come through as they are
    one = commands.add_parser('xcodebuild', add_help=False, prefix_chars='\0', help="do what a line of xcodebuild says: a project's own, with its options and settings")
    one.add_argument('words', nargs='*')
    one.set_defaults(call=run)


def run(options):
    try:
        return Call(xcodeline.Line(options.words)).run()
    except Refused as refused:
        print('xcodebuild: error: %s' % refused, file=sys.stderr)
        return refused.status


RUN = {'test', 'test-without-building'}                         # the actions that run tests


class Lined(flb.Project):
    """A project that is built as a line of xcodebuild says. What comes out need not be an app, and a question makes nothing."""
    def look(self, path, name, scheme):
        pass                                                    # the configuration of a line is known by now, and no phone is asked for

    def product(self, work, name):
        made = '--only' not in self.words and json.loads((work / 'product.json').read_text())['name']
        if not made:
            return None
        place = self.derived / 'Build/Products' / ('%s-%s' % (self.config, self.sdk)) / made
        if not place.exists():                                  # a setting of the line says another place, SYMROOT or CONFIGURATION_BUILD_DIR
            log = self.work / 'settings.log'
            flb.run([*self.command[:2], '--only', 'settings', *self.command[2:]], log, env=self.environment())
            values = next((one for one in self.values(log).values() if one.get('FULL_PRODUCT_NAME') == made), {})
            place = Path(values.get('TARGET_BUILD_DIR', place.parent)) / made
        if not place.exists():
            raise Fail('%s was built, but it is not at %s' % (name, place))
        return place

    def values(self, log):
        """{target: {setting: value}}, which build.py wrote into LOG as its last line"""
        made = json.loads((self.work / 'xcode/product.json').read_text())
        said = next((json.loads(line) for line in reversed(log.read_text().splitlines()) if line.startswith('{')), {})
        return {name: said[one] for one, name in zip(made['targets'], made['names']) if one in said}


class Phone(Lined, ipa.Iphone):
    """The same for a real iPhone"""
    def product(self, work, name):
        archive = self.words and '--archive' in self.words and Path(self.words[self.words.index('--archive') + 1])
        return archive or super().product(work, name)


def version(kind):
    """That of the SDK KIND of the kit, or None"""
    return (flb.read_json(flb.KIT / 'sdk' / kind / 'SDK/SDKSettings.json') or {}).get('Version')


class Call:
    def __init__(self, line):
        self.runs = 1                                           # how often a test that fails may run
        self.began = time.strftime('%Y.%m.%d_%H-%M-%S-%z')
        self.line, self.sdk, self.iphone = line, version('default') or '', version('iphone')

    def run(self):
        line, asked = self.line, self.line.question()
        if asked:
            return self.answer(asked)
        if line.has('-exportArchive'):
            return self.export()
        actions = line.actions or ['build']
        self.refuse()
        self.path = None if line.has('-xctestrun') else self.container()
        self.tests(actions)                                     # before anything is built
        self.runs = line.runs()
        if set(actions) & RUN:
            if line.phone():
                line.without.append('%s of -destination (Frostline chooses the phone that the tests run on)' % line.phone())
        elif line.has('-resultBundlePath'):
            line.without.append('-resultBundlePath (only a run of tests leaves results)')
        if line.has('-scheme', '-target') and all(line.has(one) for one in ('-scheme', '-target')):
            line.without.append('-target %s (the scheme says what is built)' % ' '.join(line.given['-target']))
        if line.without:
            say('no effect here: ' + ', '.join(line.without))
        failed = 0
        for action in actions:
            code = {'clean': self.clean, 'build': self.build, 'build-for-testing': self.build_for_testing, 'test-without-building': self.test_without_building, 'archive': self.archive}.get(action, self.test)()
            if code or not line.has('-quiet'):
                name = {'build-for-testing': 'TEST BUILD', 'test-without-building': 'TEST EXECUTE'}.get(action, action.upper())
                print('\n** %s %s **\n' % (name, 'FAILED' if code else 'SUCCEEDED'), flush=True)
            if code and action != 'clean':
                return code
            failed = failed or code                             # a clean whose scripts fail does not stop what comes after it, as with Xcode
        return failed

    def refuse(self):
        self.line.refuse(self.sdk, self.iphone)
        if self.line.iphone:
            try:
                ipa.ready()
            except Fail as failure:
                raise Refused(str(failure), SOFTWARE)

    # ------------------------------------------------------------ which project, which targets, where
    def container(self):
        """The project, the workspace or the folder of a package that the line means, as xcodebuild finds it"""
        line, here = self.line, Path.cwd()
        if line.has('-project') and line.has('-workspace'):
            raise Refused('the line names a project and a workspace: name one of them')
        for option in ('-project', '-workspace'):
            if line.has(option):
                path = Path(line.one(option))
                if not path.is_dir() or path.suffix != {'-project': '.xcodeproj'}.get(option, '.xcworkspace'):
                    raise Refused("'%s' does not exist" % path if not path.is_dir() else "'%s' is not what %s takes" % (path, option), NO_INPUT)
                return path.absolute()
        projects, workspaces = (sorted(here.glob(ending)) for ending in ('*.xcodeproj', '*.xcworkspace'))
        for option, found in (('-project', projects), ('-workspace', workspaces)):
            if len(found) > 1:
                raise Refused('the folder %s holds %s; name the one to build with %s' % (here, ', '.join(one.name for one in found), option), NO_INPUT)
            if found:
                return found[0]
        if (here / 'Package.swift').is_file():
            return here
        raise Refused('the folder %s does not contain an Xcode project, a workspace or a package' % here, NO_INPUT)

    def is_package(self):
        return self.path.suffix not in ('.xcodeproj', '.xcworkspace')

    def data(self):
        return Path(self.line.one('-derivedDataPath')).absolute() if self.line.has('-derivedDataPath') else None

    def options(self, *words):
        """What flb.Project gets for this line. WORDS are more words for swb/build.py."""
        line, scheme, targets = self.line, self.line.one('-scheme'), self.line.given.get('-target', [])
        schemes = flb.ours('schemes')
        try:
            if scheme:
                found, action = schemes.find(self.path, scheme), 'test' if set(line.actions) & set(xcodeline.TESTS) else 'archive' if 'archive' in line.actions else 'build'
                config = line.one('-configuration') or found.configuration(action)
            elif self.path.suffix == '.xcworkspace' and '--only' not in words:
                raise Refused('a workspace is built by a scheme: name one with -scheme. `flb xcodebuild -list -workspace %s` names them' % self.path.name)
            elif self.path.suffix == '.xcworkspace':
                config = 'Debug'
            else:
                known = schemes.about(self.path)
                config = line.one('-configuration') or known['default']
                targets = targets or known['targets'][:1]
            if '--only' not in words or line.has('-configuration'):
                schemes.has_configuration(self.path, config)
        except ValueError as error:
            raise Refused(str(error), DATA)
        words = [*words, *(['--packages', Path(line.one('-clonedSourcePackagesDirPath')).absolute()] if line.has('-clonedSourcePackagesDirPath') else [])]
        for one in (os.environ.get('XCODE_XCCONFIG_FILE'), *line.given.get('-xcconfig', [])):
            if one and not Path(one).is_file():
                raise Refused("'%s' does not exist" % one, NO_INPUT)
            words += ['--xcconfig', Path(one).absolute()] if one else []
        words += [word for one in ([] if scheme else targets[1:]) for word in ('--also', one)]
        words += ['--jobs', line.one('-jobs')] if line.has('-jobs') else []
        words += ['--locked'] * line.has('-onlyUsePackageVersionsFromResolvedFile', '-disableAutomaticPackageResolution')
        ours = {'SDKROOT', 'ONLY_ACTIVE_ARCH', 'CODE_SIGN_IDENTITY', 'ARCHS'}              # looked at in xcodeline.py, or the simulator's own
        settings = [one for one in line.settings if xcodeline.SETTING.fullmatch(one)[1] not in ours]
        return argparse.Namespace(path=str(self.path), scheme=scheme, target=None if scheme else targets[0] if targets else None, config=config, words=words, settings=settings, data=self.data(), flutter=None, entry=None,
                                  command='xcodebuild', ios=None,
                                  jobs=int(line.one('-jobs') or os.environ.get('FLB_JOBS') or 0))

    # ------------------------------------------------------------ actions
    def build(self, *words):
        if self.is_package():
            return self.package()
        flb.listen.told, flb.listen.steps = sys.stdout, not self.line.has('-quiet')
        try:
            project, app, seconds = flb.build(self.options(*words), Phone if self.line.iphone else Lined)
        except Fail as failure:
            say(str(failure))
            return DATA
        finally:
            flb.listen.told, flb.listen.steps = None, False
        app = self.place(app) if app and '--archive' not in words else app
        say('%s in %.1f s%s' % ({'packages': 'fetched', 'clean': 'deleted'}.get(words[-1] if words else None, 'built'), seconds, ': %s' % app if app else ''))
        return 0

    def archive(self):
        """Build what the scheme archives, make an .xcarchive of it, and say what a real iPhone would refuse in it"""
        if self.is_package():
            raise Refused('a Swift package without a project has no app to archive: `flb ipa` makes an .ipa of one that makes a program', SOFTWARE)
        archives = flb.ours('archive')
        try:
            place = archives.place(self.line.one('-archivePath') or Phone(str(self.path), self.options()).work / self.line.one('-scheme'))
        except archives.NoArchive as none:
            raise Refused(str(none))
        code = self.build('--for', 'Archiving', '--archive', place)
        if not code:
            for app in sorted((place / 'Products/Applications').glob('*.app')):
                for text in flb.ours('programs').wrong(app):
                    print('warning: ' + text)
        return code

    def export(self):
        """Make an .ipa of an archive, and say what an iPhone would refuse in it, and Apple's upload when it is for that"""
        line, exports, signing = self.line, flb.ours('export'), flb.ours('signing')
        line.export()
        try:
            options = exports.Options(line.one('-exportOptionsPlist'))
            line.without += [*options.without, *('%s (nothing is signed)' % key for key in exports.SIGNING if key in options.said and not line.has('-signingCertificate'))]
            if line.without:
                say('no effect here: ' + ', '.join(line.without))
            made = exports.export(line.one('-archivePath'), options, line.one('-exportPath'), ipa.pack, self.signer(signing, options) if line.has('-signingCertificate') else None)
        except (exports.NoExport, signing.NoSigning) as none:
            print('error: exportArchive: %s' % none, file=sys.stderr)
            if not line.has('-quiet'):
                print('\n** EXPORT FAILED **\n', flush=True)
            return SOFTWARE
        seen = ipa.look(made)
        for text in [*seen.phone, *(seen.store if options.method == 'app-store-connect' else ())]:
            print('warning: ' + text)
        if not seen.signed:
            say('%s is signed for nobody: an iPhone takes it only when it is signed again, with a certificate of Apple\'s and a profile for %s' % (made.name, ' and one for '.join(seen.identifiers)))
        print('Exported %s to: %s' % (made.stem, made.parent))
        if not line.has('-quiet'):
            print('\n** EXPORT SUCCEEDED **\n', flush=True)
        return 0

    def signer(self, signing, options):
        """What signs an app with the certificate that the line names"""
        line, secrets = self.line, [self.line.one('-signingCertificate'), self.line.one('-signingPasswordFile')]
        certificate = signing.Certificate(secrets[0], signing.password(secrets[1], line.one('-signingPasswordVariable')))
        for one in signing.careless(secrets):
            say('warning: others on this machine can read %s: chmod 600' % one)
        say('signs with %s, team %s, until %s' % (certificate.name, certificate.team, certificate.end.date()))
        return signing.Signer(flb.KIT / 'rcodesign/rcodesign', certificate, signing.profiles(line.given.get('-provisioningProfile', ())), options).sign

    def place(self, app):
        """Where the line wants what was built, APP. xcodebuild puts a target without a scheme into the folder of the project: there is a link then."""
        if self.line.has('-target') and not self.line.has('-scheme') and not self.data():
            folder = self.path.parent / 'build' / app.parent.name
            if folder.is_symlink() or not folder.exists():
                folder.parent.mkdir(exist_ok=True)
                folder.unlink(missing_ok=True)
                folder.symlink_to(app.parent)
                return folder / app.name
            say('warning: %s is there already and is no link of ours, so it stays as it is' % folder)
        return app

    def package(self):
        """A product of the Swift package in this folder"""
        line = self.line
        if not line.has('-scheme'):
            raise Refused('a Swift package is built by a scheme: name one of its products with -scheme')
        if line.has('-xcconfig', '-clonedSourcePackagesDirPath'):
            raise Refused('-xcconfig and -clonedSourcePackagesDirPath are not done for a Swift package without a project: leave them out', SOFTWARE)
        data = self.data() or flb.cache() / ('package-' + self.path.name)
        done = subprocess.run([flb.KIT / 'swb/bin/xcodebuild', 'build', '-scheme', line.one('-scheme'), '-sdk', 'iphoneos' if line.iphone else 'iphonesimulator', '-configuration', line.one('-configuration') or 'Debug', '-derivedDataPath', data, *line.settings])
        return DATA if done.returncode else 0

    def clean(self):
        """Delete what these tools built for this line, and nothing else. The scripts of a scheme run then too."""
        if self.is_package():
            shutil.rmtree(flb.cache() / ('package-' + self.path.name), ignore_errors=True)
            return 0
        options = self.options()
        scheme = options.scheme and flb.ours('schemes').find(self.path, options.scheme)
        if scheme and (scheme.actions('Pre') or scheme.actions('Post')):
            return self.build('--only', 'clean')
        project = (Phone if self.line.iphone else Lined)(str(self.path), options)
        project.lock()
        if not self.data() or (project.derived / 'made-by-flb').is_file():
            shutil.rmtree(project.derived / 'Build', ignore_errors=True)
        project.held.close()
        return 0

    # ------------------------------------------------------------ tests: swb/commands/test.py
    def tests(self, actions):
        """Refuse what a line with ACTIONS asks of tests and cannot get"""
        line, asked = self.line, [one for one in actions if one in xcodeline.TESTS]
        if set(actions) & RUN and line.has('-resultBundlePath') and os.path.lexists(line.one('-resultBundlePath')):
            raise Refused("-resultBundlePath '%s' is there already, and nothing is written over it: delete it or name another one" % line.one('-resultBundlePath'))
        if line.has('-testProductsPath'):
            raise Refused('-testProductsPath is not done here: build-for-testing puts the products into Build/Products below -derivedDataPath, and test-without-building takes the file there with -xctestrun', SOFTWARE)
        if line.has('-xctestrun'):
            if actions != ['test-without-building']:
                raise Refused('-xctestrun goes with the action test-without-building alone')
            if line.has('-project', '-workspace', '-scheme', '-testPlan', '-target', '-configuration', '-xcconfig'):
                raise Refused('-xctestrun names tests that are built already: leave out -project, -workspace, -scheme, -testPlan, -target, -configuration and -xcconfig')
            if not Path(line.one('-xctestrun')).is_file():
                raise Refused("'%s' does not exist" % line.one('-xctestrun'), NO_INPUT)
        elif asked and not line.has('-scheme') and (self.is_package() or asked != ['test']):
            raise Refused('%s needs a scheme: name it with -scheme' % next(one for one in asked if self.is_package() or one != 'test'))
        if asked and line.has('-only-test-configuration', '-skip-test-configuration') and not line.has('-scheme', '-xctestrun'):
            raise Refused('test configurations are those of a test plan: name the scheme with -scheme')
        if not asked or not self.path or not self.is_package():
            return
        if line.has('-xcconfig', '-clonedSourcePackagesDirPath', '-testPlan', '-only-test-configuration', '-skip-test-configuration'):
            raise Refused('-xcconfig, -clonedSourcePackagesDirPath, -testPlan and test configurations are not done for the tests of a Swift package without a project: leave them out', SOFTWARE)
        line.without += ['%s (the tests of a package take no build settings)' % one for one in line.settings]

    def for_tests(self):
        """The options of `flb test` for this line"""
        products, line = flb.ours('products'), self.line
        if self.path and not self.is_package():
            return products.options_of(line, self.path, self.options())
        options = products.options_of(line, self.path or Path(line.one('-xctestrun')).absolute(), argparse.Namespace(
            config=line.one('-configuration') or 'Debug', jobs=int(line.one('-jobs') or os.environ.get('FLB_JOBS') or 0), words=(), settings=(), data=self.data()))
        if self.path:
            schemes, options.targets = products.of_package(self.path)
            if options.scheme not in schemes:
                raise Refused('The package "%s" does not contain a scheme named "%s". These are there: %s' % (self.path.name, options.scheme, ', '.join(schemes)), DATA)
        return options

    def build_for_testing(self):
        flb.listen.told, flb.listen.steps = sys.stdout, not self.line.has('-quiet')
        try:
            flb.ours('products').build(self.for_tests())
        except Fail as failure:
            say(str(failure))
            return SOFTWARE if isinstance(failure, flb.ours('testrun').Unproved) else DATA
        finally:
            flb.listen.told, flb.listen.steps = None, False
        return 0

    def test_without_building(self):
        products = flb.ours('products')
        try:
            options = self.for_tests()
            options.runs = self.runs
            if self.path:
                project = flb.Project(self.path, options)
                options.path = str(self.path)
                return self.ended(products.run_built(options, None if self.is_package() else (self.path, options.config), project.derived), options)
            return self.ended(products.run_built(options), options)
        except Fail as failure:
            say(str(failure))
            return SOFTWARE if isinstance(failure, flb.ours('testrun').Unproved) else DATA

    def ended(self, code, options):
        """The status of the line after `flb test` with OPTIONS ended with CODE. What ran is left as results for others to read, and the tests that failed are named as xcodebuild names them."""
        results, outcomes = flb.ours('results'), options.outcomes
        if any(some for _, some, _ in outcomes):
            try:
                if folder := self.bundle():
                    say("the results: %s (Frostline's own form for xcresulttool, not Apple's: Xcode does not open it)" % results.write(folder, outcomes))
            except OSError as error:                            # a line whose results are not there does not succeed
                say('the results could not be written: %s' % error)
                code = code or flb.ours('commands.test').UNPROVED
            if wrong := results.failing(outcomes):
                print('\nFailing tests:\n%s' % ''.join('\t%s\n' % one for one in wrong), end='', flush=True)
        return {0: 0, 1: DATA}.get(code, SOFTWARE)

    def bundle(self):
        """Where the results go, or None: what the line says, else where Xcode puts them in the folder that the line names"""
        line = self.line
        if line.has('-resultBundlePath'):
            return Path(line.one('-resultBundlePath')).absolute()
        name = line.one('-scheme') or (line.has('-xctestrun') and Path(line.one('-xctestrun')).name.partition('_')[0]) or (self.path and self.path.stem)
        if not self.data():
            return None
        places = (self.data() / 'Logs/Test' / ('Test-%s-%s%s.xcresult' % (name, self.began, more)) for more in ('', *('-%d' % at for at in range(2, 1000))))
        return next(one for one in places if not one.exists())      # two runs can begin in one second

    def test(self):
        if self.is_package():
            options = self.for_tests()
            options.scheme, options.runs = None, self.runs      # the package itself, all its tests
            return self.ended(flb.ours('commands.test').test(options), options)
        line, given = self.line, self.options()
        words = [given.path, '--config', given.config, '--jobs', str(given.jobs)]
        for option, ours in (('-scheme', '--scheme'), ('-testPlan', '--plan'), ('-only-testing', '--only'), ('-skip-testing', '--skip')):
            for one in line.given.get(option, []):
                words += [ours, one]
        options = flb.ours('commands.test').parsed(words)
        options.words, options.settings, options.data, options.runs = given.words, given.settings, given.data, self.runs
        options.configurations = tuple(line.given.get('-only-test-configuration', ())), tuple(line.given.get('-skip-test-configuration', ()))
        try:
            code = options.call(options) or 0
        except Fail as failure:
            say(str(failure))
            return DATA
        return self.ended(code, options)

    # ------------------------------------------------------------ questions
    def answer(self, asked):
        line = self.line
        if asked in ('-help', '-usage'):
            print(__doc__)
            return 0
        if asked == '-version':
            return self.version(line.rest)
        if asked == '-showsdks':
            rows = [{'canonicalName': name + sdk, 'displayName': title + sdk, 'platform': name, 'sdkVersion': sdk}
                    for name, title, sdk in (('iphoneos', 'iOS ', self.iphone), ('iphonesimulator', 'Simulator - iOS ', self.sdk)) if sdk]
            print(json.dumps(rows, indent=2) if line.has('-json') else '\n'.join('%s SDKs:\n\t%s          \t-sdk %s\n' % (
                'iOS' if row['platform'] == 'iphoneos' else 'iOS Simulator', row['displayName'], row['canonicalName']) for row in rows))
            return 0
        if asked in xcodeline.SETUP or asked.startswith('-download'):
            wanted = line.one(asked)
            if asked == '-downloadPlatform' and wanted.lower() not in ('ios', 'ios simulator'):
                raise Refused('-downloadPlatform %s: these tools build for the iOS simulator only: %s' % (wanted, xcodeline.ON_A_MAC), SOFTWARE)
            say('nothing to do for %s: these tools come whole with toolchain/setup.sh, with the simulator SDK %s that it was given' % (' '.join(filter(None, (asked, wanted))), self.sdk))
            return 0
        self.path = self.container()
        if asked == '-convert-project':
            return self.convert(line.one(asked))
        if asked == '-list':
            if self.is_package():
                raise Refused("-list for a Swift package is not answered here: `swift package describe` names its products, and each is a scheme", SOFTWARE)
            try:
                known = flb.ours('schemes').about(self.path)
            except ValueError as error:
                raise Refused(str(error), DATA)
            print(flb.ours('schemes').as_json(known) if line.has('-json') else flb.ours('schemes').as_text(known))
            return 0
        if asked == '-showdestinations':
            if not line.has('-scheme'):
                raise Refused('-showdestinations needs a scheme: name it with -scheme')
            print('\n\n\tAvailable destinations for the "%s" scheme:\n\t\t{ platform:iOS Simulator, id:dvtdevice-DVTiOSDeviceSimulatorPlaceholder-iphonesimulator:placeholder, name:Any iOS Simulator Device }%s' % (
                line.one('-scheme'), '\n\t\t{ platform:iOS, id:dvtdevice-DVTiPhonePlaceholder-iphoneos:placeholder, name:Any iOS Device }' if self.iphone else ''))
            return 0
        if self.is_package():
            raise Refused('%s for a Swift package without a project is not done here: a build fetches what it needs' % asked, SOFTWARE)
        if asked == '-resolvePackageDependencies':
            return self.resolve()
        return self.show_settings()

    def convert(self, form):
        """Put project.pbxproj in the place of project.xcproj, for the tools that know only the older one, CocoaPods among them"""
        if form not in ('pbxproj', 'xcproj'):
            raise Refused("-convert-project %s: the formats are 'pbxproj' and 'xcproj'" % form)
        if self.path.suffix != '.xcodeproj':
            raise Refused('-convert-project is for one project: name it with -project')
        if form == 'xcproj':
            raise Refused('-convert-project xcproj is not done here, and not needed: only Xcode writes that format, and these tools read both', SOFTWARE)
        newer, older = self.path / 'project.xcproj', self.path / 'project.pbxproj'
        if not older.is_file():
            try:
                text = flb.ours('pbx').older(newer)
            except (OSError, ValueError) as error:
                raise Refused('%s cannot be converted: %s' % (newer, error), DATA)
            whole = older.with_name('.project.pbxproj.new')
            whole.write_text(text)
            whole.replace(older)
            newer.unlink()
        say('the project is in %s' % older)
        return 0

    def version(self, words):
        if words[:1] != ['-sdk']:
            return subprocess.run([flb.KIT / 'swb/bin/xcodebuild', '-version']).returncode
        kinds = {'iphonesimulator': ('default', self.sdk, 'iPhoneSimulator', 'Simulator - iOS'), 'iphoneos': ('iphone', self.iphone, 'iPhoneOS', 'iOS')}
        name = next((one for one, (_, sdk, *_) in kinds.items() if sdk and words[1:2] in ([one], [one + sdk])), None)
        if not name:
            raise Refused('-version -sdk %s: the SDK here is %s' % (' '.join(words[1:2]), ' and '.join(one + sdk for one, (_, sdk, *_) in kinds.items() if sdk)), SOFTWARE)
        folder, sdk, file, title = kinds[name]
        place = (flb.KIT / 'sdk' / folder / 'SDK').resolve()
        known = {'SDKVersion': sdk, 'Path': str(place), 'PlatformVersion': sdk, 'PlatformPath': str(place.parents[2])}
        if words[2:] and words[2] not in known:
            raise Refused('-version -sdk %s %s: these can be asked: %s' % (words[1], words[2], ', '.join(known)), SOFTWARE)
        print(known[words[2]] if words[2:] else '%s%s.sdk - %s %s (%s%s)\n%s\n' % (file, sdk, title, sdk, name, sdk, '\n'.join('%s: %s' % one for one in known.items())))
        return 0

    def resolve(self):
        code = self.build('--only', 'packages')
        if not code:
            project = Lined(str(self.path), self.options())
            state = flb.read_json(project.work / 'xcode/packages/umbrella/.build/workspace-state.json') or {'object': {'dependencies': []}}
            rows = [(one['packageRef']['name'], one['packageRef']['location'], one['state'].get('checkoutState', {})) for one in state['object']['dependencies']]
            print('Resolved source packages:' if rows else 'There are no packages to fetch')
            for name, place, at in rows:
                print('  %s: %s @ %s' % (name, place, at.get('version') or at.get('branch') or at.get('revision', 'local')[:7]))
        return code

    def settings(self):
        """{target: {name: value}} for what the line builds"""
        try:
            project, _, _ = flb.build(self.options('--only', 'settings'), Phone if self.line.iphone else Lined)
        except Fail as failure:
            raise Refused(str(failure), DATA)
        return project.values(project.work / 'build.log')

    def show_settings(self):
        if not self.line.has('-sdk', '-destination') and self.line.value('SDKROOT') is None and 'archive' not in self.line.actions:      # a question builds nothing for the wrong device, and tools ask it before they choose one
            say('the line names neither -sdk nor -destination: these are the settings for the iOS simulator; add -sdk iphoneos for a real iPhone')
            self.line.given['-sdk'] = ['iphonesimulator']
        self.refuse()
        found, action = self.settings(), (self.line.actions or ['build'])[0]
        if self.line.has('-json'):
            print(json.dumps([{'action': action, 'buildSettings': values, 'target': name} for name, values in found.items()], indent=2, sort_keys=True, ensure_ascii=False))
        else:
            for name, values in found.items():
                print('Build settings for action %s and target %s:\n%s' % (action, '"%s"' % name if ' ' in name else name, ''.join('    %s = %s\n' % one for one in sorted(values.items()))))
        return 0
