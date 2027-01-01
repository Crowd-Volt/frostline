"""What the words behind `xcodebuild` ask for, and which of it these tools do.

read() takes a line apart. A word that is not known here ends it: a build that passes over a word would look like the one that was asked for and be another. What is known
and cannot be done is refused in one sentence that says what to do instead. What has no effect here is in Line.without, for one sentence too; words that ask for what these
tools do anyway (-skipMacroValidation: nothing is asked about macros) are taken in silence.

The names of the options are those of `xcodebuild -help` and of its man page; the statuses are those of sysexits(3), which xcodebuild uses."""
import re

USAGE, DATA, NO_INPUT, SOFTWARE = 64, 65, 66, 70
ON_A_MAC = 'do that on a Mac or on a macOS runner'
SIMULATOR, IPHONE = "-destination 'generic/platform=iOS Simulator'", "-destination 'generic/platform=iOS'"
AN_IPA = '`flb ipa PATH` makes an .ipa for a real iPhone, signed for nobody'
ACTIONS = ('build', 'clean', 'test', 'build-for-testing', 'test-without-building', 'archive')
TESTS = ('test', 'build-for-testing', 'test-without-building')
REFUSED_ACTIONS = {
    'install': 'install is not done alone here: archive does it and makes an .xcarchive of it. For the simulator use the action build and %s' % SIMULATOR,
    'installsrc': 'installsrc is not done here: copy the folder of the project',
    'analyze': 'analyze is not done here, because Xcode\'s analyzer is not a part of these tools: leave the action out, or ' + ON_A_MAC,
    'docbuild': 'docbuild is not done here, because docc is not a part of these tools: leave the step out, or ' + ON_A_MAC}

# ---- options with a word behind them
EXPORT = '-exportPath', '-exportOptionsPlist'                        # with -exportArchive
SIGNING = '-signingCertificate', '-signingPasswordFile', '-signingPasswordVariable', '-provisioningProfile'                     # our own, and with -exportArchive alone
TAKEN = {'-project', '-workspace', '-scheme', '-target', '-configuration', '-sdk', '-arch', '-destination', '-derivedDataPath', '-clonedSourcePackagesDirPath', '-xcconfig', '-jobs',
         '-testPlan', '-only-testing', '-skip-testing', '-only-test-configuration', '-skip-test-configuration', '-testProductsPath', '-xctestrun', '-toolchain', '-resultBundlePath',
         '-test-iterations', '-test-repetition-relaunch-enabled', '-downloadPlatform', '-downloadComponent', '-convert-project', '-archivePath', *EXPORT, *SIGNING}
SWITCHES = {'-enableCodeCoverage': 'the tests run and no line is counted: make products with build-for-testing and run them with frostline test xctest --enable-code-coverage', '-enableCodesizeProfile': 'no profile of the code size is made', '-enableAddressSanitizer': None, '-enableThreadSanitizer': None, '-enableUndefinedBehaviorSanitizer': None}      # YES or NO; None: refused
IDLE_VALUES = {'-resultStreamPath', '-resultBundleVersion', '-packageCachePath', '-packageAuthorizationProvider', '-defaultPackageRegistryURL', '-scmProvider', '-collect-test-diagnostics',
               '-test-timeouts-enabled', '-default-test-execution-time-allowance', '-maximum-test-execution-time-allowance',
               '-parallel-testing-enabled', '-parallel-testing-worker-count', '-maximum-parallel-testing-workers',
               '-maximum-concurrent-test-simulator-destinations', '-maximum-concurrent-test-device-destinations', '-testLanguage', '-testRegion', '-enablePerformanceTestsDiagnostics',
               '-test-enumeration-style', '-test-enumeration-format', '-test-enumeration-output-path',
               '-localizationPath', '-exportLanguage', '-defaultLanguage', '-importPath', '-buildVersion', '-architectureVariant',
               '-codesizeProfileOutputDir', '-packageDependencySCMToRegistryTransformation', '-platform', '-osVersion', '-modelCode', '-architecture'}
FULFILLED_VALUES = {'-packageFingerprintPolicy', '-packageSigningEntityPolicy', '-destination-timeout', '-authenticationKeyPath', '-authenticationKeyID', '-authenticationKeyIssuerID'}

# ---- options that stand alone
QUESTIONS = ('-version', '-list', '-showsdks', '-showdestinations', '-showBuildSettings', '-resolvePackageDependencies', '-help', '-usage')
FLAGS = {'-quiet', '-verbose', '-json', '-retry-tests-on-failure', '-disableAutomaticPackageResolution', '-onlyUsePackageVersionsFromResolvedFile', '-exportArchive', *QUESTIONS}
FULFILLED = {'-skipPackagePluginValidation', '-skipMacroValidation', '-skipPackageSignatureValidation', '-skipPackageUpdates', '-parallelizeTargets', '-hideShellScriptEnvironment',
             '-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', '-skipUnavailableActions'}
IDLE = {'-showBuildTimingSummary', '-disablePackageRepositoryCache', '-run-tests-until-failure', '-includeScreenshots', '-mergeImport'}
SETUP = {'-runFirstLaunch', '-checkFirstLaunchStatus', '-license', '-downloadAllPlatforms', '-prepareDeviceSupport'}
REFUSED = {
    '-exportNotarizedApp': '-exportNotarizedApp is for apps of a Mac: ' + ON_A_MAC,
    '-create-xcframework': '-create-xcframework is not done here: ' + ON_A_MAC,
    '-exportLocalizations': '-exportLocalizations is not done here: ' + ON_A_MAC, '-importLocalizations': '-importLocalizations is not done here: ' + ON_A_MAC,
    '-alltargets': '-alltargets is not done here: name the targets with -target, or a scheme that builds them with -scheme',
    '-dry-run': '-dry-run is not done here: -showBuildSettings says what a build would take', '-n': '-n is not done here: -showBuildSettings says what a build would take',
    '-showTestPlans': '-showTestPlans is not done here: the test plans are the files *.xctestplan of the project',
    '-showBuildSettingsForIndex': '-showBuildSettingsForIndex is not done here: -showBuildSettings -json gives the settings of each target',
    '-enumerate-tests': '-enumerate-tests is not done here', '-importPlatform': '-importPlatform is not done here: toolchain/setup.sh takes the SDK',
    '-importComponent': '-importComponent is not done here: toolchain/setup.sh installs all parts of these tools',
    '-find-executable': '-find-executable is not answered here: the tools lie in the folder that toolchain/setup.sh made, under other names than in Xcode',
    '-find-library': '-find-library is not answered here: the libraries lie in the folder that toolchain/setup.sh made',
    '-deleteComponent': '-deleteComponent is not done here: Xcode\'s components are not on this machine',
    '-showComponent': '-showComponent is not answered here: Xcode\'s components are not on this machine',
    '-checkForNewerComponents': '-checkForNewerComponents is not answered here: toolchain/setup.sh of a newer release brings what is newer'}
ASKS_APPLE = '-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', '-authenticationKeyPath', '-authenticationKeyID', '-authenticationKeyIssuerID'
KNOWN = {*TAKEN, *SWITCHES, *IDLE_VALUES, *FULFILLED_VALUES, *FLAGS, *FULFILLED, *IDLE, *SETUP, *REFUSED}
ONCE = {'-project', '-workspace', '-scheme', '-configuration', '-sdk', '-derivedDataPath', '-clonedSourcePackagesDirPath', '-jobs', '-testPlan', '-xctestrun', '-archivePath', *EXPORT, *SIGNING[:3]}
PLACES = ('DSTROOT', 'INSTALL_ROOT', 'SYMROOT', 'OBJROOT', 'CONFIGURATION_BUILD_DIR')            # of an archive, where the engine and archive.py have to agree
SETTING = re.compile(r'([A-Za-z_]\w*(?:\[[^\]=]*=?[^\]]*\])*)=(.*)', re.S)
DEFAULT = re.compile(r'-([A-Z]\w+)=(.*)', re.S)                     # a preference of Xcode's for this one call
RUNS = 3, 20                                                        # the most runs of a test that fails: Xcode's number without one, and the most that Frostline takes
JOBS = 'IDEBuildOperationMaxNumberOfConcurrentCompileTasks'


class Refused(Exception):
    def __init__(self, text, status=USAGE):
        super().__init__(text)
        self.status = status


class Line:
    """The words of one line. .actions in their order, .given {option: [values]}, .settings ['NAME=VALUE'], .without what has no effect here"""
    def __init__(self, words):
        self.actions, self.given, self.settings, self.without, self.iphone = [], {}, [], [], False
        rest = iter(words)
        for word in rest:
            option, colon, value = word.partition(':')
            if colon and option in ('-only-testing', '-skip-testing'):
                self.given.setdefault(option, []).append(value)
            elif word in TAKEN or word in SWITCHES or word in IDLE_VALUES or word in FULFILLED_VALUES:
                value = next(rest, None)
                if value is None or (value in KNOWN and value.startswith('-')):
                    raise Refused("the option '%s' needs a word behind it" % word)
                if word in ONCE and word in self.given and self.given[word] != [value]:
                    raise Refused("the option '%s' may stand in a line once: %s, %s" % (word, self.given[word][0], value))
                self.given.setdefault(word, []).append(value)
                if word in IDLE_VALUES:
                    self.without.append('%s %s' % (word, value))
            elif word in REFUSED:
                raise Refused(REFUSED[word], SOFTWARE)
            elif word in FLAGS or word in SETUP or word in FULFILLED or word in IDLE:
                self.given.setdefault(word, []).append('')
                if word in IDLE:
                    self.without.append(word)
                if word in ('-version', '-license'):                # `-version -sdk iphonesimulator Path`, `-license accept`
                    self.rest = list(rest)
            elif SETTING.fullmatch(word):
                self.settings.append(word)
            elif DEFAULT.fullmatch(word):
                name, value = DEFAULT.fullmatch(word).groups()
                self.given.setdefault('-jobs', []).append(value) if name == JOBS else self.without.append(word)
            elif word in ACTIONS or word in REFUSED_ACTIONS:
                self.actions.append(word)
            elif word.startswith('-'):
                raise Refused("invalid option '%s': these tools do not know it, so nothing was done. `flb xcodebuild -help` names those that they know" % word)
            else:
                raise Refused("Unknown build action '%s'. The actions are %s" % (word, ', '.join(ACTIONS)), DATA)

    def one(self, option):
        """The value of OPTION, or None"""
        return self.given[option][-1] if option in self.given else None

    def has(self, *options):
        return any(one in self.given for one in options)

    def value(self, setting):
        """The value of the build SETTING on the line, without the quotes that some shells leave in it"""
        found = [SETTING.fullmatch(one)[2].strip('"\' ') for one in self.settings if SETTING.fullmatch(one)[1] == setting]
        return found[-1] if found else None

    def runs(self):
        """How often a test that fails may run in all: 1, or with -retry-tests-on-failure what -test-iterations says. What else the line says of running tests again goes to .without."""
        said, again = self.one('-test-iterations'), self.has('-retry-tests-on-failure')
        if said is not None and not (said.isascii() and said.isdigit() and int(said)):
            raise Refused("-test-iterations '%s': it takes a number from 1 on" % said)
        if again and self.has('-run-tests-until-failure'):
            raise Refused('-retry-tests-on-failure and -run-tests-until-failure do not go together: leave one of them out')
        if said and not again:
            self.without.append('-test-iterations %s (without -retry-tests-on-failure each test runs once)' % said)
        if again and int(said or 0) > RUNS[1]:
            self.without.append('-test-iterations %s (a test runs %d times at most)' % (said, RUNS[1]))
        if self.has('-test-repetition-relaunch-enabled') and not (again and self.one('-test-repetition-relaunch-enabled').upper() == 'YES'):
            self.without.append('-test-repetition-relaunch-enabled %s%s' % (self.one('-test-repetition-relaunch-enabled'), ' (a test that runs again has a fresh start of the app)' if again else ''))
        return min(int(said or RUNS[0]), RUNS[1]) if again else 1

    def question(self):
        """The first option that asks something and builds nothing"""
        return next((one for one in (*QUESTIONS, *sorted(SETUP), '-downloadPlatform', '-downloadComponent', '-convert-project') if one in self.given), None)

    def phone(self):
        """What the line says of the phone that tests run on, 'name=iPhone 16,OS=27.2', or ''"""
        return ','.join(part.strip() for one in self.given.get('-destination', []) for part in one.split(',') if part.strip().partition('=')[0] in ('name', 'id', 'OS'))

    def refuse(self, version, iphone=None):
        """Raise for what cannot be built here. VERSION is that of the simulator's SDK, IPHONE that of an iPhone's, None when the kit has none."""
        for action in self.actions:
            if action in REFUSED_ACTIONS:
                raise Refused(REFUSED_ACTIONS[action], SOFTWARE)
        for option, idle in SWITCHES.items():
            if (self.one(option) or 'NO').upper() == 'YES':
                if idle is None:
                    raise Refused('%s YES is not done here, because the simulator has no library for it: leave the option out, or %s' % (option, ON_A_MAC), SOFTWARE)
                if option == '-enableCodeCoverage' and 'build-for-testing' in self.actions:      # what Xcode sets then: a map of the lines, and counters
                    if self.value('CLANG_COVERAGE_MAPPING') is None:
                        self.settings.append('CLANG_COVERAGE_MAPPING=YES')
                    continue
                self.without.append('%s YES (%s)' % (option, idle))
        if self.one('-toolchain') not in (None, 'XcodeDefault', 'com.apple.dt.toolchain.XcodeDefault'):
            raise Refused('-toolchain %s: these tools build with the Swift that toolchain/setup.sh installed and no other: leave the option out' % self.one('-toolchain'), SOFTWARE)
        self.platform(version, iphone)
        self.processor()
        self.archive()

    def export(self):
        """Raise when a line with -exportArchive lacks something, or says more than that"""
        lacks = [one for one in ('-archivePath', *EXPORT) if not self.has(one)]
        if self.actions:
            raise Refused('-exportArchive takes an archive that is there already, and the line has the action %s too: write two lines' % self.actions[0])
        if lacks:
            raise Refused('-exportArchive needs %s' % ' and '.join(lacks))
        if self.has(*SIGNING[1:]) and not self.has(SIGNING[0]):
            raise Refused('%s says something about a certificate, and the line names none: name its .p12 file with -signingCertificate' % next(one for one in SIGNING if self.has(one)))
        more = sorted({one for one in self.given if one not in ('-exportArchive', '-archivePath', '-quiet', '-verbose', *EXPORT, *SIGNING)} - FULFILLED)
        self.without += ['%s (it is for a build)' % one if one not in ASKS_APPLE else '%s (nothing is asked at Apple)' % one for one in more] + ['%s (it is for a build)' % one for one in self.settings]
        self.without += ['%s (nothing is asked at Apple)' % one for one in ASKS_APPLE if one in self.given and one in FULFILLED]

    def archive(self):
        """What a line has to say and may not say when it makes an archive"""
        if 'archive' in self.actions:
            if not self.has('-scheme'):
                raise Refused('archive needs a scheme, which says what is archived: name it with -scheme')
            for name in PLACES:
                if self.value(name) is not None:
                    raise Refused('%s=%s: an archive is put together in a folder of its own: leave the setting out, and say with -archivePath where the archive goes' % (name, self.value(name)), SOFTWARE)
        elif self.has('-archivePath'):
            self.without.append('-archivePath %s (nothing is archived)' % self.one('-archivePath'))
        self.without += ['%s %s (there is no -exportArchive in the line)' % (one, self.one(one)) for one in EXPORT if self.has(one)]
        if self.has(*SIGNING):
            raise Refused('%s goes with -exportArchive alone: nothing is signed with a certificate while a project is built, because its scripts run then' % next(one for one in SIGNING if self.has(one)))

    def platform(self, version, iphone=None):
        """Find out what the line builds for. .iphone is True for a real iPhone; an archive is for nothing else."""
        archive, sdk, asked = 'archive' in self.actions, self.one('-sdk') or self.value('SDKROOT'), []             # asked: [(word of the line, whether it means an iPhone)]
        if sdk:
            name = re.sub(r'.*/([^/]+)\.sdk/?$', r'\1', sdk).lower()
            real = name.startswith('iphoneos')
            if not real and not name.startswith('iphonesimulator'):
                raise Refused('-sdk %s: these tools build for the iOS simulator and for a real iPhone only: write -sdk iphonesimulator, or %s' % (sdk, ON_A_MAC), SOFTWARE)
            kind, there = ('iphoneos', iphone) if real else ('iphonesimulator', version)
            if there and name not in (kind, kind + there):
                raise Refused('-sdk %s: the SDK here is %s%s: write -sdk %s, or run toolchain/setup.sh with the other SDK' % (sdk, kind, there, kind), SOFTWARE)
            asked.append(('-sdk ' + sdk, real))
        for one in self.given.get('-destination', []):
            words = dict(part.strip().partition('=')[::2] for part in one.split(','))
            platform = words.get('generic/platform') or words.get('platform')
            if not platform and not ('id' in words or 'name' in words):
                raise Refused("-destination '%s' names no platform: write %s" % (one, SIMULATOR), SOFTWARE)
            if platform and platform.lower() not in ('ios simulator', 'ios'):
                raise Refused("-destination '%s': these tools build for the iOS simulator and for a real iPhone only: write %s, or %s" % (one, SIMULATOR, ON_A_MAC), SOFTWARE)
            if words.get('arch', 'arm64') != 'arm64':
                raise Refused("-destination '%s': these tools build for arm64 only: leave arch= out" % one, SOFTWARE)
            asked.append(("-destination '%s'" % one, (platform or '').lower() == 'ios' or archive and not platform))
        if len({real for _, real in asked}) > 1:
            raise Refused('%s and %s are two platforms, and a line builds for one of them: leave one out' % tuple(next(word for word, real in asked if real is kind) for kind in (True, False)), SOFTWARE)
        if not asked and not archive and not self.has('-xctestrun'):                # the products say what they are for
            raise Refused('the line names neither -sdk nor -destination, so xcodebuild builds it for a real iPhone: add -sdk iphonesimulator for the simulator, or -sdk iphoneos when a real iPhone is meant. ' + AN_IPA, SOFTWARE)
        self.iphone = asked[0][1] if asked else archive
        if archive and not self.iphone:
            raise Refused('%s: an archive is made for a real iPhone here: write %s, or use the action build for the simulator' % (asked[0][0], IPHONE), SOFTWARE)
        if self.iphone and set(self.actions) & set(TESTS):
            raise Refused('tests run on a simulated phone here and not on a real iPhone: write %s' % SIMULATOR, SOFTWARE)

    def processor(self):
        archs = [self.one('-arch')] if self.has('-arch') else (self.value('ARCHS') or 'arm64').split()
        if 'arm64' not in archs and '$(ARCHS_STANDARD)' not in archs:
            raise Refused('%s: these tools build for arm64 only, which is what an iPhone and the simulator on an Apple computer have: write ARCHS=arm64 or nothing'
                          % ('-arch ' + self.one('-arch') if self.has('-arch') else 'ARCHS=' + self.value('ARCHS')), SOFTWARE)
        for name in ('EXCLUDED_ARCHS', 'EXCLUDED_ARCHS[sdk=%s*]' % ('iphoneos' if self.iphone else 'iphonesimulator')):
            if 'arm64' in (self.value(name) or '').split():
                raise Refused('%s=%s leaves out arm64, and these tools build for nothing else: leave the setting out' % (name, self.value(name)), SOFTWARE)
