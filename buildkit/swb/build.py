#!/usr/bin/env -S python3 -I -B
"""Build targets of an Xcode project for the iOS simulator, or for a real iPhone when SDK is the iPhone's, with swift-build, the engine inside Xcode.

  build.py [OPTION]... PROJECT TARGET WORK CONFIGURATION [NAME=VALUE]...     (called by `bkit swb`, which sets SDK, SDK_VERSION and IOSSIM_RT)

  PROJECT is an .xcodeproj or an .xcworkspace. Each NAME=VALUE is a build setting that goes on top of all others, as on xcodebuild's command line. The options:
  --scheme            TARGET is the name of a scheme: all targets that it builds are built, and its scripts run before and after (schemes.py)
  --scripts SCHEME    without --scheme: the scripts of this scheme run before and after, and TARGET is a target all the same
  --for PURPOSE       with --scheme, which of its targets: Running (else), Testing, Profiling, Archiving or Analyzing
  --also TARGET       one more target, beside the first or beside those of the scheme
  --data FOLDER       the folder that is laid out as Xcode's DerivedData (WORK/dd)
  --packages FOLDER   where the checkouts of the Swift packages lie (WORK/packages/umbrella/.build)
  --xcconfig FILE     settings that go over the project's and below NAME=VALUE, as `xcodebuild -xcconfig`
  --jobs N            how many steps run at once (as many as there are processors)
  --locked            take the versions in the project's Package.resolved and no others, and stop when the project asks for others
  --archive PATH      build with Xcode's action install and make the .xcarchive PATH of it, with the scripts of the scheme's page Archive (archive.py)
  --only packages     fetch the Swift packages and stop; TARGET can be empty
  --only clean        delete what was built in --data, with the scripts of the scheme before and after
  --only settings     write the build settings of the targets as the last line of the output, {target: {name: value}}, and stop

  WORK/project.pif.json   the project in swift-build's format (project.py)
  WORK/product.json       {"name": "App.app", "targets": [...], "left": [...]}: what the target makes, or the app that the scheme starts; the targets that are built, by their
                          identifiers; and the names of those that are for another platform
  WORK/devroot            the "platform folder" that swift-build looks for: a description of our own beside a link to the SDK
  WORK/settings           the build settings that name this kit's tools; they are given on top of the project's
  WORK/dd/Build/Products  what was built; WORK/dd is laid out as Xcode's DerivedData folder, because scripts of projects rely on that

Standard output is swift-build's: one JSON object on each line."""
import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import re
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE, KIT = Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import kept  # noqa: E402
import left_out  # noqa: E402
import listen  # noqa: E402
import platforms  # noqa: E402
import previews  # noqa: E402
import store  # noqa: E402
import testfiles  # noqa: E402
from kotlin import phases  # noqa: E402
from listen import Fail  # noqa: E402

FRONTS, SWIFT = HERE / 'bin', KIT / 'swift/usr/bin'
# what a login session or a terminal sets and no build needs: swift-build plans everything anew when one variable of its environment changed
SESSION = re.compile(r'(SSH_|XDG_SESSION|TMUX|TERM|WINDOWID|COLORTERM|STY$|SHLVL$|OLDPWD$|PWD$|_$|DBUS_SESSION|INVOCATION_ID$|JOURNAL_STREAM$|LINES$|COLUMNS$|DISPLAY$|WAYLAND_|LS_COLORS$|LESS|MOTD_SHOWN$|SYSTEMD_EXEC_PID$|MEMORY_PRESSURE_|XDG_VTNR$|'
                     r'FLB?_STORE$|'                                     # store.py: whether there is a store changes no command
                     # the session of a coding agent
                     r'CLAUDE_PID$|CLAUDE_CODE_(SESSION_ID|CHILD_\w+|TASK_LIST_ID|MESSAGING_\w+)$|T3CODE_THREAD_ID$)')

# what Apple's clang does by itself, for the clang inside of the Swift compiler; bin/fl-clang says what each is
LIKE_APPLE = '-Xcc -fclang-abi-compat=4.0 -Xcc -fno-strict-return -Xcc -fno-assume-unique-vtables -Xcc -fno-sized-deallocation -Xcc -fcommon'
SETTING = re.compile(r'([^=\[]+(?:\[[^\]]*\])*)=(.*)', re.S)         # NAME=VALUE or NAME[sdk=iphonesimulator*]=VALUE

MARK = 'made-by-flb'                                                  # in a folder of the caller's: what lies in its Build is ours
# what an iPhone's platform has other than the simulator's, as Xcode's own description of it says
IPHONE_PROPERTIES = {'DEBUG_INFORMATION_FORMAT': 'dwarf-with-dsym', 'TARGETED_DEVICE_FAMILY': '1', 'PLIST_FILE_OUTPUT_FORMAT': 'binary', 'STRINGS_FILE_OUTPUT_ENCODING': 'binary',
                     'INFOPLIST_OUTPUT_FORMAT': 'binary', 'ARCHS': '$(ARCHS_STANDARD)', 'SDKROOT': 'iphoneos', 'CODE_SIGN_CONTEXT_CLASS': 'XCiPhoneOSCodeSignContext'}


def say(text):
    print('build: ' + text, file=sys.stderr, flush=True)


def write(path, data):
    """PATH with DATA, untouched when it is that already"""
    data = data if isinstance(data, bytes) else data.encode()
    if not path.is_file() or path.read_bytes() != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + '.part')
        part.write_bytes(data)
        part.replace(path)


def link(path, to):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_symlink() or os.readlink(path) != str(to):
        path.unlink(missing_ok=True)
        path.symlink_to(to)


def adds(value):
    """Whether VALUE of a setting is put behind what the project has, and not in its place"""
    return str(value).startswith('$(inherited)')


def plain_value(value):
    """VALUE of a setting as a line of an .xcconfig, where // begins a comment"""
    while '//' in value:
        value = value.replace('//', '/$()/')
    return value


def lines(settings):
    return ''.join('%s = %s\n' % one for one in settings)


class Build:
    def __init__(self, project, target, work, config, *more, scheme=False, scripts=None, purpose='Running', also=(), data=None, packages=None, xcconfigs=(), jobs=None, only=None, locked=False, archive=None):
        self.more = [SETTING.match(one).groups() for one in more]
        self.project, self.target, self.work, self.config = Path(project).resolve(), target, Path(work).resolve(), config
        self.scheme, self.scripts, self.purpose, self.also, self.packages, self.xcconfigs, self.jobs, self.only, self.locked = scheme, scripts, purpose, also, packages, xcconfigs, jobs, only, locked
        self.sdk, self.version = Path(os.environ['SDK']), os.environ['SDK_VERSION']
        self.derived = Path(data).resolve() if data else self.work / 'dd'
        self.devroot, self.data = self.work / 'devroot', self.derived / 'Build'
        self.archive, self.action = archive and Path(archive), 'install' if archive else 'build'         # Xcode archives what its action install makes
        if archive:                                             # in a folder of its own, as Xcode's: these products are stripped, and the others stay as they are
            self.data = self.data / 'Intermediates.noindex/ArchiveIntermediates' / target
        self.installed = self.data / 'InstallationBuildProductsLocation'
        self.on = platforms.of(self.sdk)
        self.platform = self.devroot / 'Platforms' / (self.on.folder + '.platform')
        self.tests = testfiles.of_kit(KIT, self.on.name + self.version)            # Xcode's own test files, when the kit has them
        self.env = {name: value for name, value in os.environ.items() if not SESSION.match(name)}
        self.env.update(
            PATH=os.pathsep.join([str(FRONTS), str(SWIFT), os.environ['PATH']]), FL_SDK=str(self.sdk), FL_DEVELOPER_DIR=str(self.devroot),
            XCODE_EXTRA_PLATFORM_FOLDERS=str(self.devroot / 'Platforms'),
            FL_SCRIPT_TOOLS=str(HERE / 'script-bin'),           # clang for the project's own scripts (engine patch 0031)
            FL_CLANG_NO_CPP_MODULES='1',                        # C++ reads headers as text (engine patch 0012, bin/fl-clang)
            SWIFT_DETERMINISTIC_HASHING='1',                    # for the engine alone (engine patch 0046)
            SPM_CUDA='0',                                       # packages.py says why
            FL_ON_PHONE=str(self.work.parents[1] / 'on-phone'),  # onphone.py; beside the folders of all projects
            FL_LEFT_OUT=str(self.work / 'left-out'),            # left_out.py
            PYTHONDONTWRITEBYTECODE='1')

    def run(self):
        self.work.mkdir(parents=True, exist_ok=True)
        with open(self.work / 'build.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ours = self.derived == self.work / 'dd' or (self.derived / MARK).is_file()      # a folder of the caller's can have a Build of another's
            if self.only != 'clean':
                self.env.update(phases.ready(self.project, self.target, self.env))      # nothing, unless a phase makes a framework of Kotlin
            self.forget_another_kit()
            self.platform_folder()
            self.helpers()
            if self.scheme or self.scripts:
                import schemes
                self.scripts = schemes.find(self.project, self.scripts or self.target)
                self.scheme = self.scheme and self.scripts
            scripts = self.scripts and self.only in (None, 'clean')
            well = not scripts or self.actions('Pre')           # before the project is read: they can make files of it
            if self.only == 'clean' and well and ours:
                shutil.rmtree(self.data, ignore_errors=True)
            if self.archive and self.only is None:
                shutil.rmtree(self.installed, ignore_errors=True)       # what an earlier build installed and this one does not would be archived too
            try:
                code = 1 if not well else 0 if self.only == 'clean' else self.read_project() or self.requests()
            finally:
                if os.environ.get('FL_ONE_BUILD') == '1':       # nobody builds here again, and the folder is given on: the plans stay with who builds
                    shutil.rmtree(self.data / 'Intermediates.noindex/XCBuildData', ignore_errors=True)
            if scripts and not self.actions('Post', built=not code):
                code = code or 1
            if self.archive and self.only is None and not code:
                code = self.archived()
            for one in left_out.told(self.work / 'left-out') if not code and self.only is None else ():
                print('warning: ' + one, flush=True)
            return code if code >= 0 else 128 - code

    def read_project(self):
        """Write down what is built, for the engine"""
        named = self.also if self.scheme else (self.target, *self.also)
        wanted = [*(self.scheme.entries(self.purpose) if self.scheme else ()), *({'identity': '', 'name': name, 'project': None} for name in named if name)]
        if self.scheme and not wanted:
            sys.exit('error: the scheme %s builds nothing for %s' % (self.target, self.purpose.lower()))
        write(self.work / 'wanted.json', json.dumps({'targets': wanted, 'main': self.scheme.runs() if self.scheme else self.target}))
        packages = Path(self.packages).resolve() if self.packages else None
        if packages:                                            # SwiftPM lays its folder out as Xcode does this one
            packages.mkdir(parents=True, exist_ok=True)
            if (self.work / 'packages/umbrella/.build').is_dir() and not (self.work / 'packages/umbrella/.build').is_symlink():
                shutil.rmtree(self.work / 'packages')
            link(self.work / 'packages/umbrella/.build', packages)
        done = subprocess.run([sys.executable, '-I', '-B', str(HERE / 'project.py'), str(self.project), str(self.work / 'project.pif.json'), '--packages', str(self.work / 'packages'), '--sdk', str(self.sdk),
                               '--devroot', str(self.devroot), '--wanted', str(self.work / 'wanted.json'), '--products', str(self.data / 'Products' / ('%s-%s' % (self.config, self.on.name))), *['--locked'] * self.locked,
                               *(['--ios', os.environ['FLB_IOS']] if os.environ.get('FLB_IOS') else [])], env=self.env, stdout=sys.stderr)
        self.source_packages()
        return done.returncode

    def requests(self):
        """Ask the engine for the targets, once or twice"""
        if self.only == 'packages':
            return 0
        settings, made = self.settings(), json.loads((self.work / 'product.json').read_text())
        targets = made['targets']
        if self.only == 'settings':
            code, said = self.engine(settings, targets, 'settings')
            return code
        before = made.get('before', 0) if self.scheme and not self.scheme.one_after_the_other() else 0
        with store.during(self.work, {'build': self.work, 'data': self.derived, 'project': self.project.parent}, KIT / 'swift/usr', say):
            if before:
                # Xcode builds these beside the app, and a script of the app can take what they made (plug-ins that it copies). They come before it in the list, so they are built first.
                code = self.build(settings, targets[:before])
                if code:
                    return code
            return self.build(settings, targets)

    def build(self, settings, targets):
        code, said = self.engine(settings, targets)
        if code and ('build system has crashed' in said or code < 0 or 'was modified during the build, which is not supported' in said):
            # The second: a plan that is older than a file it read. Only the plan is thrown away, nothing that was compiled.
            say('swift-build stopped; once more with a new plan')
            shutil.rmtree(self.data / 'Intermediates.noindex/XCBuildData', ignore_errors=True)
            code, said = self.engine(settings, targets)
        return code

    def archived(self):
        """Make the archive of what was installed, between the scripts of the scheme's page Archive. As with Xcode one of these that fails is told and changes nothing."""
        import archive
        self.archive_actions('Pre')                             # they can change the app
        try:
            for one in archive.make(self.installed, self.data / 'Products', self.archive, self.target):
                print('warning: ' + one, flush=True)
        except archive.NoArchive as none:
            print('error: %s' % none, flush=True)
            return 1
        self.archive_actions('Post', ARCHIVE_PATH=str(self.archive), ARCHIVE_PRODUCTS_PATH=str(self.archive / 'Products'), ARCHIVE_DSYMS_PATH=str(self.archive / 'dSYMs'))
        return 0

    # ------------------------------------------------------------ the scripts of a scheme
    def archive_actions(self, phase, **more):
        if self.scripts:
            self.scripts.run_actions(phase, self.settings_of, {**self.for_scripts(), **more}, self.work / 'actions', action=self.action, archive=True)

    def for_scripts(self):
        env = {**self.env, 'PATH': os.pathsep.join([str(HERE / 'script-bin'), self.env['PATH']]), 'BASH_ENV': str(HERE / 'pods/mac.bash')}
        return {**env, 'FL_BASH_ENV': os.environ['BASH_ENV']} if os.environ.get('BASH_ENV') else env

    def actions(self, phase, built=True):
        well = self.scripts.run_actions(phase, self.settings_of, self.for_scripts(), self.work / 'actions', built, 'clean' if self.only == 'clean' else self.action)
        if phase == 'Pre' and well and self.scripts.actions('Pre'):
            time.sleep(0.01)                                    # the clock of the files goes in steps: what a script wrote last is older than this file
            (self.work / 'actions').mkdir(parents=True, exist_ok=True)
            (self.work / 'actions/ended').touch()               # `flb dev` asks it what the scripts wrote and what somebody saved later
        return well

    def settings_of(self, project, identity, name):
        """The build settings of one target. Nothing but its settings is read: a script that asks for them can make the files that the rest of the project needs."""
        import project as reader
        reader.Converter.sdk = self.on.name
        folder = self.work / 'actions' / hashlib.sha256(('%s %s %s' % (project, identity, name)).encode()).hexdigest()[:12]
        try:
            objects, target = reader.alone(project or str(self.project), identity, name, os.environ.get('FLB_IOS') or None)
            write(folder / 'project.pif.json', json.dumps(objects))
            code, said = self.engine(self.settings(), [target], 'settings', folder)
        except ValueError as error:
            code, said = 1, str(error)
        if code:
            print('warning: the settings of the target %s could not be read, so the script runs without them: %s' % (name, said.strip()[-600:]), file=sys.stderr)
        return {} if code else next(iter(json.loads(said).values()))

    # ------------------------------------------------------------ what swift-build finds beside the project
    def forget_another_kit(self):
        """Objects that another compiler made do not stay: the Swift driver compares files, not compilers. A folder of the caller's has a mark of its own."""
        now, own = hashlib.sha256(((KIT / 'VERSION').read_text() if (KIT / 'VERSION').is_file() else str(KIT)).encode() + str(self.sdk).encode()).hexdigest(), self.derived == self.work / 'dd'
        for mark, folders in ((self.work / 'kit', [self.work / 'helpers', self.devroot, *[self.data] * own]), *[(self.derived / MARK, [self.data])] * (not own)):
            if mark.is_file() and mark.read_text() != now:
                say('another kit or SDK than last time: everything is compiled again')
                for made in folders:
                    shutil.rmtree(made, ignore_errors=True)
            write(mark, now)

    def platform_folder(self):
        """swift-build finds a platform by an Info.plist that comes with Xcode. This one is our own; the SDK in it is a link."""
        build = plistlib.loads((self.sdk / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())['ProductBuildVersion']
        for name in ('%s.sdk' % self.on.folder, '%s%s.sdk' % (self.on.folder, self.version)):
            link(self.platform / 'Developer/SDKs' / name, self.sdk)
        write(self.platform / 'version.plist', plistlib.dumps({'ProductBuildVersion': build}))
        write(self.platform / 'Info.plist', plistlib.dumps({
            'Type': 'Platform', 'Name': self.on.name, 'Identifier': 'com.apple.platform.' + self.on.name, 'Version': self.version, 'Description': self.on.calls,
            'FamilyName': 'iOS', 'FamilyDisplayName': 'iOS', 'FamilyIdentifier': self.on.family, 'FamilyPlatforms': {'Device': 'iphoneos', 'Simulator': 'iphonesimulator'},
            'IsDeploymentPlatform': True,
            'DefaultProperties': {'DEFAULT_COMPILER': 'com.apple.compilers.llvm.clang.1_0', 'DEPLOYMENT_TARGET_SETTING_NAME': 'IPHONEOS_DEPLOYMENT_TARGET',
                                  'COMPRESS_PNG_FILES': 'NO', 'STRIP_PNG_TEXT': 'NO', **(testfiles.SETTINGS if self.tests else {'NO_XCTEST': 'YES'}), **(IPHONE_PROPERTIES if self.on is platforms.IPHONE else {})},
            # what every product's Info.plist gets
            'AdditionalInfo': {'CFBundleSupportedPlatforms': [self.on.folder], 'DTPlatformName': self.on.name, 'DTPlatformVersion': self.version,
                               'DTPlatformBuild': '$(PLATFORM_PRODUCT_BUILD_VERSION)', 'DTSDKBuild': '$(SDK_PRODUCT_BUILD_VERSION)', 'DTSDKName': '$(SDK_NAME)', 'DTCompiler': '$(GCC_VERSION)',
                               'DTXcode': '$(XCODE_VERSION_ACTUAL)', 'DTXcodeBuild': '$(XCODE_PRODUCT_BUILD_VERSION)', 'MinimumOSVersion': '$($(DEPLOYMENT_TARGET_SETTING_NAME))'}}))
        for name in ('Library', 'usr/lib'):                                             # as in Xcode's own platform, where every build can see them
            if self.tests:
                link(self.platform / 'Developer' / name, self.tests / name)
            else:
                (self.platform / 'Developer' / name).unlink(missing_ok=True)
        link(self.platform / 'Developer/usr/bin/strip', FRONTS / 'mach-strip')          # by its place: `strip` on the PATH is this machine's

    def helpers(self):
        """Small libraries and programs that Xcode has and the open toolchain has not, compiled from our own sources with the user's SDK: the parts of Swift for
        older versions of iOS (compat/), and the empty program of a sticker pack (stubs/)"""
        clang = [str(SWIFT / 'clang'), '-target', 'arm64-apple-ios13.0' + self.on.end, '-isysroot', str(self.sdk)]
        library, stub = self.work / 'helpers/libflswiftcompat.a', self.platform / 'Library/Application Support/MessagesApplicationExtensionStub/MessagesApplicationExtensionStub'
        if not library.is_file():
            library.parent.mkdir(parents=True, exist_ok=True)
            objects = []
            for source in sorted((HERE / 'compat').glob('*.c')):
                objects.append(str(library.with_name(source.stem + '.o')))
                subprocess.run([*clang, '-O2', '-fblocks', '-c', str(source), '-o', objects[-1]], check=True)
            subprocess.run([str(SWIFT / 'llvm-ar'), 'rcs', str(library), *objects], check=True)
        if not stub.is_file():
            stub.parent.mkdir(parents=True, exist_ok=True)
            thin = self.work / 'helpers/stub'
            subprocess.run([*clang, '-fuse-ld=lld', '--ld-path=%s' % (FRONTS / 'ld64'), '-framework', 'Foundation', str(HERE / 'stubs/MessagesApplicationExtensionStub.c'), '-o', str(thin)], check=True)
            subprocess.run([str(FRONTS / 'lipo'), '-create', str(thin), '-output', str(stub)], check=True)

    def source_packages(self):
        """DerivedData/SourcePackages/checkouts: scripts of projects look for their packages there"""
        for name in ('checkouts', 'artifacts'):
            made, place = self.work / 'packages/umbrella/.build' / name, self.derived / 'SourcePackages' / name
            if made.is_dir() and made.resolve() != place.absolute():
                link(place, made)

    # ------------------------------------------------------------ settings
    def settings(self):
        """The file with the settings that differ from Xcode's. All that touch compiling are for the app's platform alone: macros and the programs of build plugins
        are made for this machine, with swift-build's own defaults."""
        project = self.work / 'project.pif.json'
        overlay = previews.overlay(previews.roots_of(json.loads(project.read_text())), self.work / 'previews') if project.is_file() and self.only is None else None
        resources = subprocess.run([str(SWIFT / 'clang'), '-print-resource-dir'], check=True, capture_output=True, text=True).stdout.strip()
        darwin, xcode = KIT / 'darwin-resource', self.xcode()
        plugins = ' '.join('-load-plugin-executable %s#%s' % (one, one.name) for one in sorted((KIT / 'macros/bin').glob('*Macros')))
        plain = {
            'SDKROOT': self.on.name,
            'SWIFT_EXEC': SWIFT / 'swiftc', 'ASSETCATALOG_EXEC': FRONTS / 'actool', 'IBC_EXEC': FRONTS / 'ibtool', 'CODESIGN': FRONTS / 'codesign',
            'FL_CPP_EXEC': SWIFT / 'clang',                     # the preprocessor for Info.plist files (engine patch 0032)
            'FL_DTRACE_EXEC': FRONTS / 'dtrace',                # for the .d files of a project (engine patch 0050)
            'CLANG_EXPLICIT_MODULES_LIBCLANG_PATH': KIT / 'swift/usr/lib/libclang.so',
            'FL_LINKER_clang': '--ld-path=%s' % (FRONTS / 'ld64'), 'FL_LINKER_swiftc': '-Xclang-linker --ld-path=%s' % (FRONTS / 'ld64'),
            'XCODE_VERSION_ACTUAL': xcode[0], 'XCODE_PRODUCT_BUILD_VERSION': xcode[1],
            **({'DSTROOT': self.installed} if self.archive else {}),
            'CODE_SIGNING_REQUIRED': 'NO', 'SWIFT_STDLIB_TOOL_STRIP_BITCODE': 'NO',
            'ENABLE_USER_SCRIPT_SANDBOXING': 'NO',              # there is no sandbox for scripts here (README.md says so)
            'DISABLE_TASK_SANDBOXING': 'YES',                   # nor for the engine's own steps: it would run Core ML's in `sandbox-exec` of the Mac
            'BASH_ENV': HERE / 'pods/mac.bash',                 # a setting reaches the scripts of a build in their environment
            **({'FL_BASH_ENV': os.environ['BASH_ENV']} if os.environ.get('BASH_ENV') else {}),
            'SWIFT_ENABLE_EXPLICIT_MODULES': 'NO',              # with them swift-build looks through all imports again in every build
            '__DIAGNOSE_INVALID_DEPLOYMENT_TARGET_AS_ERROR': 'NO',      # packages for older iOS than the SDK supports are built, with a warning
            # The SDK's C++ library says by #warning that it no longer supports iOS before 15. That stays a warning where a target makes errors of them.
            **{'FL_BEFORE_15_%d' % major: '-Wno-error=#warnings' for major in range(2, 15)},
            # XCTest finds the tests of Swift Testing through this library. For test bundles alone: a package with tests looks for XCTest in its library too
            # (ExpoModulesJSI), and an app that links this one does not start.
            'FL_TESTS_IN_xctest': '-lXCTestSwiftSupport',
            # XCTest names a private framework that the linker reads.
            'FL_TESTS_YES': '-Xlinker -F$(PLATFORM_DIR)/Developer/Library/PrivateFrameworks'}
        before_15 = '$(FL_BEFORE_15_$(IPHONEOS_DEPLOYMENT_TARGET:base:base))'       # twice: 13.4.1 has two dots
        other_case = '-idirafter "%s"' % (self.work / 'case-names')                 # case_names.py
        # The store of compiled files is for C++, and for C that imports no modules. Tests look for files beside __FILE__, which the store writes in another way.
        page = '"%s%s"' % (store.PAGE, self.work / 'store/page')
        plain.update(FL_STORE_C_=page, FL_STORE_C_NO=page, FL_STORE_IN_xctest='"%s%s"' % (store.PAGE, store.NONE))
        app = {
            'ARCHS': 'arm64', 'ONLY_ACTIVE_ARCH': 'YES', 'CODE_SIGN_IDENTITY': '-', 'ALTERNATE_LINKER': 'lld', 'MODULE_VERIFIER_KIND': 'builtin',
            'CC': KIT / 'c-family/bin/clang', 'CPLUSPLUS': KIT / 'c-family/bin/clang++',
            'OTHER_CFLAGS': '$(inherited) -resource-dir %s %s $(FL_STORE_C_$(CLANG_ENABLE_MODULES)) $(FL_STORE_IN_$(WRAPPER_EXTENSION)) %s' % (resources, other_case, before_15),
            'OTHER_CPLUSPLUSFLAGS': '$(inherited) %s $(FL_STORE_IN_$(WRAPPER_EXTENSION)) %s' % (page, before_15),
            # -fno-define-target-os-macros: Swift sees TARGET_OS_SIMULATOR and its like only when the SDK's header defines them, not when clang has them built in.
            'OTHER_SWIFT_FLAGS': '$(inherited) -resource-dir %s -Isystem %s -Xcc -idirafter -Xcc %s -Xcc -idirafter -Xcc "%s" -Xcc -fno-define-target-os-macros %s -runtime-compatibility-version none '
                                 '-Xfrontend -enable-cross-import-overlays %s%s' % (darwin, darwin / 'shims', KIT / 'swift/usr/include', self.work / 'case-names', LIKE_APPLE, plugins,
                                                                                    ' -vfsoverlay "%s"' % overlay if overlay else ''),
            # -L: libswiftCxx.a and libswiftCxxStdlib.a, which Swift that reads C++ asks for. -lc++: Apple's toolchain adds it to every program by itself
            'OTHER_LDFLAGS': '$(inherited) $(FL_LINKER_$(LINKER_DRIVER)) -Xlinker -fixup_chains -Xlinker -F%s -L%s %s %s -lc++ $(FL_TESTS_IN_$(WRAPPER_EXTENSION)) $(FL_TESTS_$(ENABLE_TESTING_SEARCH_PATHS))'
                             % (self.sdk / 'System/Library/SubFrameworks', darwin / self.on.name, os.environ['IOSSIM_RT'], self.work / 'helpers/libflswiftcompat.a'),
            'OTHER_LDRFLAGS': '$(inherited) $(FL_LINKER_$(LINKER_DRIVER))',
            # clang takes a prefix header that is compiled as a module of the same name for a module of C++20. Included as text it is the same code.
            'GCC_PRECOMPILE_PREFIX_HEADER': 'NO'}
        if self.on is platforms.IPHONE:
            app.update(self.for_an_iphone(app))
        # What the caller sets goes on top. But where ours are put behind the project's (flags for the compilers), his take the project's place and ours stay behind them.
        behind, on_top = [], []
        for name, value in self.more:
            ours = {**plain, **app}.get(name.partition('[')[0])
            if ours is not None and name.partition('[')[0] in app and not adds(ours):
                if value != ours:
                    print('warning: the setting %s=%s has no effect; these tools build with %s' % (name, value, ours), file=sys.stderr)
                continue
            if '\n' in value or '\r' in value:                  # a line of an .xcconfig cannot hold it, and what follows would be a setting of its own
                raise ValueError('the setting %s holds a line break, which these tools cannot give to the engine' % name)
            (behind if adds(ours) else on_top).append((name, plain_value(value)))
        given = {'commandLineConfigPath': self.settings_file(lines(plain.items()) + lines(('%s[sdk=%s*]' % (name, self.on.name), value) for name, value in app.items()) + lines(on_top))}
        if behind or self.xcconfigs:
            files = [Path(one).resolve() for one in self.xcconfigs]
            given['environmentConfigPath'] = self.settings_file(''.join('#include "%s"\n' % one for one in files) + lines(behind) + ''.join('// %s\n' % one for one in self.contents(files)))
        return given

    def for_an_iphone(self, app):
        """What of the settings APP is different for a real iPhone. The app is signed for nobody (ad hoc) and says in its signature what the project's entitlements claim, no more: that
        is for a machine that runs an iPhone's own software and takes such an app. Whoever has a certificate of Apple's signs it again."""
        return {
            # The linker takes the newer form of its tables by itself where every iOS that the app allows reads it (13.4).
            # Swift links the frameworks of packages without the name of the SDK, and the linker would then write the oldest iOS that the app allows as its version.
            'OTHER_LDFLAGS': app['OTHER_LDFLAGS'].replace(' -Xlinker -fixup_chains', ' $(FL_SDK_$(LINKER_DRIVER))'),
            'FL_SDK_swiftc': '-Xclang-linker -isysroot -Xclang-linker %s' % self.sdk, 'FL_SDK_clang': '',
            'AD_HOC_CODE_SIGNING_ALLOWED': 'YES', 'PROVISIONING_PROFILE_REQUIRED': 'NO', 'CODE_SIGN_STYLE': 'Manual', 'PROVISIONING_PROFILE_SPECIFIER': '', 'PROVISIONING_PROFILE': '',
            'PBXCP_BITCODE_STRIP_TOOL': FRONTS / 'bitcode_strip', 'CHMOD': FRONTS / 'bsd-chmod'}

    def settings_file(self, text):
        """The path of a file with TEXT. swift-build knows the file by its name and reads it once, so the name changes with the content."""
        path = self.work / 'settings' / (hashlib.sha256(text.encode()).hexdigest()[:16] + '.xcconfig')
        write(path, text)
        return str(path)

    def contents(self, files):
        """The sums of the .xcconfig FILES and of all that they include"""
        import project as reader
        read = []
        for one in files:
            reader.xcconfig(str(one), read=read)
        return ['%s %s' % (hashlib.sha256(Path(one).read_bytes()).hexdigest(), one) for one in read]

    def xcode(self):
        return platforms.xcode(self.version, KIT)

    # ------------------------------------------------------------ the engine
    def engine(self, settings, targets, what='build', folder=None):
        """(exit status, what it said) of a build of TARGETS, identifiers, or of a question for their settings (WHAT). FOLDER: where the project for it lies"""
        folder, scheme = folder or self.work, self.scheme or None
        parameters = {'action': self.action, 'configurationName': self.config, 'overrides': settings,
                      'activeRunDestination': {'platform': self.on.name, 'sdk': self.on.name, 'sdkVariant': None, 'targetArchitecture': 'arm64', 'supportedArchitectures': ['arm64'],
                                               'disableOnlyActiveArch': False, 'hostTargetedPlatform': None}}
        request = folder / 'request.json'
        write(request, json.dumps({
            'parameters': parameters, 'configuredTargets': [{'guid': one, 'parameters': parameters} for one in targets],
            'useParallelTargets': not (scheme and scheme.one_after_the_other()), 'useImplicitDependencies': scheme.implicit() if scheme else True,      # as an Xcode scheme does by default
            'dependencyScope': 'workspace', 'useDryRun': False, 'continueBuildingAfterErrors': False, 'hideShellScriptEnvironment': True, 'showNonLoggedProgress': True,
            'buildCommand': {'command': 'build', 'style': 'buildOnly', 'skipDependencies': False}, 'enableIndexBuildArena': False, 'useLegacyBuildLocations': False,
            **({'schedulerLaneWidthOverride': int(self.jobs)} if self.jobs else {})}))
        # The plans hold the environment of every script, with whatever secret is in it.
        plans = self.data / 'Intermediates.noindex/XCBuildData'
        plans.mkdir(parents=True, exist_ok=True)
        plans.chmod(0o700)
        command = [str(KIT / 'bin/swbuild'), 'build', str(folder / 'project.pif.json'), '--derivedDataPath', str(self.data), '--buildRequestFile', str(request)]
        if what == 'settings':
            done = subprocess.run([*command, '--showBuildSettings'], stdin=subprocess.DEVNULL, capture_output=True, env=self.env, text=True, errors='replace')
            said = kept.clean(next((line for line in reversed(done.stdout.splitlines()) if line.startswith('{')), ''))
            if folder is self.work:
                print(said)
            return (0, said) if said and not done.returncode else (done.returncode or 1, ''.join(kept.lines((done.stdout + done.stderr).splitlines(True))))
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        most = 65536 if hard == resource.RLIM_INFINITY else min(hard, 65536)
        if soft < most:                                         # it keeps the SDK's headers open, thousands of them
            resource.setrlimit(resource.RLIMIT_NOFILE, (most, hard))
        said, cycle, ended, killed, failed = [], None, listen.ended_for_memory(), False, False
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env, text=True, errors='replace') as child:
            for line in kept.lines(child.stdout):
                sys.stdout.write(line if line.endswith('\n') else line + '\n')      # its last one has no end, and a script of the scheme can speak next
                if '"error"' in line or 'crashed' in line or 'modified during' in line:
                    said.append(line)
                if 'Cycle in dependencies between targets' in line:
                    cycle = line
                step = '"kind":"taskComplete"' in line and '-version_details' not in line     # lld is asked for its version in a way that it refuses
                killed |= step and '"signalled":true' in line
                failed |= step and '"result":"failed"' in line or '"kind":"error"' in line
        sys.stdout.flush()
        if cycle and not child.returncode:                      # it names the circle and then ends as if all were well, with nothing built
            say('two targets need each other, so neither can be built first')
            return 1, ''.join(said)
        # When a step fails, the engine ends the others by force. A compiler that Linux ends for want of memory is the same to it: it goes on without what that one should
        # have made and notes the step as done, and the next build came out as good with the old code in it. So the notes go, and everything is looked at once more.
        if killed and (listen.ended_for_memory() > ended or not failed):
            print('\nerror: a program of this build was ended from outside before it was done. The next build looks at everything once more', file=sys.stderr, flush=True)   # the engine's last line has no end
            shutil.rmtree(plans, ignore_errors=True)
            return child.returncode or 1, ''.join(said)
        return child.returncode, ''.join(said)


def main():
    parser = argparse.ArgumentParser(usage=__doc__, allow_abbrev=False)
    parser.add_argument('--scheme', action='store_true')
    parser.add_argument('--scripts')
    parser.add_argument('--for', dest='purpose', default='Running', choices=('Running', 'Testing', 'Profiling', 'Archiving', 'Analyzing'))
    parser.add_argument('--also', action='append', default=[])
    parser.add_argument('--xcconfig', dest='xcconfigs', action='append', default=[])
    for name in ('--data', '--packages', '--jobs', '--archive'):
        parser.add_argument(name)
    parser.add_argument('--locked', action='store_true')
    parser.add_argument('--only', choices=('packages', 'settings', 'clean'))
    for name in ('project', 'target', 'work', 'config'):
        parser.add_argument(name)
    parser.add_argument('more', nargs='*', metavar='NAME=VALUE')
    given = vars(parser.parse_args())
    if not all(map(SETTING.match, given['more'])):
        parser.error('a build setting is NAME=VALUE')
    return Build(given.pop('project'), given.pop('target'), given.pop('work'), given.pop('config'), *given.pop('more'), **given).run()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Fail as failure:
        sys.exit('error: %s' % failure)
    except subprocess.CalledProcessError as failure:
        sys.exit(failure.returncode if failure.returncode > 0 else 1)
    except ValueError as failure:                               # a scheme or a project that cannot be read
        sys.exit('error: %s' % failure)
