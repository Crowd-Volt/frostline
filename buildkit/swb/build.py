#!/usr/bin/env -S python3 -I -B
"""Build one target of an Xcode project for the iOS simulator with swift-build, the engine inside Xcode.

  build.py PROJECT TARGET WORK CONFIGURATION [NAME=VALUE]...     (called by `bkit swb`, which sets SDK, SDK_VERSION and IOSSIM_RT)

  PROJECT is an .xcodeproj or an .xcworkspace. Each NAME=VALUE is a build setting that goes on top of all others, as on xcodebuild's command line.

  WORK/project.pif.json   the project in swift-build's format (project.py)
  WORK/product.json       {"name": "App.app"}, what the target makes
  WORK/devroot            the "platform folder" that swift-build looks for: a description of our own beside a link to the SDK
  WORK/settings           the build settings that name this kit's tools; they are given on top of the project's
  WORK/dd/Build/Products  what was built; WORK/dd is laid out as Xcode's DerivedData folder, because scripts of projects rely on that

Standard output is swift-build's: one JSON object on each line."""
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
from pathlib import Path

HERE, KIT = Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import listen  # noqa: E402

FRONTS, SWIFT = HERE / 'bin', KIT / 'swift/usr/bin'
# what a login session or a terminal sets and no build needs: swift-build plans everything anew when one variable of its environment changed
SESSION = re.compile(r'(SSH_|XDG_SESSION|TMUX|TERM|WINDOWID|COLORTERM|STY$|SHLVL$|OLDPWD$|PWD$|_$|DBUS_SESSION|INVOCATION_ID$|JOURNAL_STREAM$|LINES$|COLUMNS$|DISPLAY$|WAYLAND_|LS_COLORS$|LESS|MOTD_SHOWN$|SYSTEMD_EXEC_PID$|MEMORY_PRESSURE_|XDG_VTNR$|'
                     # the session of a coding agent
                     r'CLAUDE_PID$|CLAUDE_CODE_(SESSION_ID|CHILD_\w+|TASK_LIST_ID|MESSAGING_\w+)$|T3CODE_THREAD_ID$)')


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


class Build:
    def __init__(self, project, target, work, config, *more):
        self.more = [one.partition('=')[::2] for one in more]
        self.project, self.target, self.work, self.config = Path(project).resolve(), target, Path(work).resolve(), config
        self.sdk, self.version = Path(os.environ['SDK']), os.environ['SDK_VERSION']
        self.devroot, self.data = self.work / 'devroot', self.work / 'dd/Build'
        self.platform = self.devroot / 'Platforms/iPhoneSimulator.platform'
        self.env = {name: value for name, value in os.environ.items() if not SESSION.match(name)}
        self.env.update(
            PATH=os.pathsep.join([str(FRONTS), str(SWIFT), os.environ['PATH']]), FL_SDK=str(self.sdk), FL_DEVELOPER_DIR=str(self.devroot),
            XCODE_EXTRA_PLATFORM_FOLDERS=str(self.devroot / 'Platforms'),
            SWBUILD_IMPLICIT_DEPENDENCIES='1',                  # as an Xcode scheme does by default (engine patch 0006)
            FL_SCRIPT_TOOLS=str(HERE / 'script-bin'),           # clang for the project's own scripts (engine patch 0031)
            FL_CLANG_NO_CPP_MODULES='1',                        # C++ reads headers as text (engine patch 0012, bin/fl-clang)
            SWIFT_DETERMINISTIC_HASHING='1',                    # for the engine alone (engine patch 0046)
            SPM_CUDA='0',                                       # packages.py says why
            PYTHONDONTWRITEBYTECODE='1')

    def run(self):
        self.work.mkdir(parents=True, exist_ok=True)
        with open(self.work / 'build.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.forget_another_kit()
            self.platform_folder()
            self.helpers()
            subprocess.run([sys.executable, '-I', '-B', str(HERE / 'project.py'), str(self.project), str(self.work / 'project.pif.json'), '--packages', str(self.work / 'packages'),
                            '--sdk', str(self.sdk), '--devroot', str(self.devroot), '--target', self.target, '--products', str(self.data / 'Products' / (self.config + '-iphonesimulator')),
                            *(['--ios', os.environ['FLB_IOS']] if os.environ.get('FLB_IOS') else [])], check=True, env=self.env, stdout=sys.stderr)
            self.source_packages()
            settings = self.settings()
            code, said = self.engine(settings)
            if code and ('build system has crashed' in said or code < 0 or 'was modified during the build, which is not supported' in said):
                # The second: a plan that is older than a file it read. Only the plan is thrown away, nothing that was compiled.
                say('swift-build stopped; once more with a new plan')
                shutil.rmtree(self.data / 'Intermediates.noindex/XCBuildData', ignore_errors=True)
                code, said = self.engine(settings)
            return code if code >= 0 else 128 - code

    # ------------------------------------------------------------ what swift-build finds beside the project
    def forget_another_kit(self):
        """Objects that another compiler made do not stay: the Swift driver compares files, not compilers."""
        mark, now = self.work / 'kit', hashlib.sha256(((KIT / 'VERSION').read_text() if (KIT / 'VERSION').is_file() else str(KIT)).encode() + str(self.sdk).encode()).hexdigest()
        if mark.is_file() and mark.read_text() != now:
            say('another kit or SDK than last time: everything is compiled again')
            for made in (self.data, self.work / 'helpers', self.devroot):
                shutil.rmtree(made, ignore_errors=True)
        write(mark, now)

    def platform_folder(self):
        """swift-build finds a platform by an Info.plist that comes with Xcode. This one is our own; the SDK in it is a link."""
        build = plistlib.loads((self.sdk / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())['ProductBuildVersion']
        for name in ('iPhoneSimulator.sdk', 'iPhoneSimulator%s.sdk' % self.version):
            link(self.platform / 'Developer/SDKs' / name, self.sdk)
        write(self.platform / 'version.plist', plistlib.dumps({'ProductBuildVersion': build}))
        write(self.platform / 'Info.plist', plistlib.dumps({
            'Type': 'Platform', 'Name': 'iphonesimulator', 'Identifier': 'com.apple.platform.iphonesimulator', 'Version': self.version, 'Description': 'iOS Simulator',
            'FamilyName': 'iOS', 'FamilyDisplayName': 'iOS', 'FamilyIdentifier': 'ios', 'FamilyPlatforms': {'Device': 'iphoneos', 'Simulator': 'iphonesimulator'},
            'IsDeploymentPlatform': True,
            'DefaultProperties': {'DEFAULT_COMPILER': 'com.apple.compilers.llvm.clang.1_0', 'DEPLOYMENT_TARGET_SETTING_NAME': 'IPHONEOS_DEPLOYMENT_TARGET',
                                  'COMPRESS_PNG_FILES': 'NO', 'STRIP_PNG_TEXT': 'NO', 'NO_XCTEST': 'YES'},
            # what every product's Info.plist gets
            'AdditionalInfo': {'CFBundleSupportedPlatforms': ['iPhoneSimulator'], 'DTPlatformName': 'iphonesimulator', 'DTPlatformVersion': self.version,
                               'DTPlatformBuild': '$(PLATFORM_PRODUCT_BUILD_VERSION)', 'DTSDKBuild': '$(SDK_PRODUCT_BUILD_VERSION)', 'DTSDKName': '$(SDK_NAME)', 'DTCompiler': '$(GCC_VERSION)',
                               'DTXcode': '$(XCODE_VERSION_ACTUAL)', 'DTXcodeBuild': '$(XCODE_PRODUCT_BUILD_VERSION)', 'MinimumOSVersion': '$($(DEPLOYMENT_TARGET_SETTING_NAME))'}}))
        link(self.platform / 'Developer/usr/bin/strip', FRONTS / 'mach-strip')          # by its place: `strip` on the PATH is this machine's

    def helpers(self):
        """Small libraries and programs that Xcode has and the open toolchain has not, compiled from our own sources with the user's SDK: the parts of Swift for
        older versions of iOS (compat/), and the empty program of a sticker pack (stubs/)"""
        clang = [str(SWIFT / 'clang'), '-target', 'arm64-apple-ios13.0-simulator', '-isysroot', str(self.sdk)]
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
            if (self.work / 'packages/umbrella/.build' / name).is_dir():
                link(self.work / 'dd/SourcePackages' / name, self.work / 'packages/umbrella/.build' / name)

    # ------------------------------------------------------------ settings
    def settings(self):
        """The file with the settings that differ from Xcode's. All that touch compiling are for the simulator alone: macros and the programs of build plugins
        are made for this machine, with swift-build's own defaults."""
        resources = subprocess.run([str(SWIFT / 'clang'), '-print-resource-dir'], check=True, capture_output=True, text=True).stdout.strip()
        darwin, xcode = KIT / 'darwin-resource', self.xcode()
        plugins = ' '.join('-load-plugin-executable %s#%s' % (one, one.name) for one in sorted((KIT / 'macros/bin').glob('*Macros')))
        plain = {
            'SDKROOT': 'iphonesimulator',
            'SWIFT_EXEC': SWIFT / 'swiftc', 'ASSETCATALOG_EXEC': FRONTS / 'actool', 'IBC_EXEC': FRONTS / 'ibtool', 'CODESIGN': FRONTS / 'codesign',
            'FL_CPP_EXEC': SWIFT / 'clang',                     # the preprocessor for Info.plist files (engine patch 0032)
            'CLANG_EXPLICIT_MODULES_LIBCLANG_PATH': KIT / 'swift/usr/lib/libclang.so',
            'FL_LINKER_clang': '--ld-path=%s' % (FRONTS / 'ld64'), 'FL_LINKER_swiftc': '-Xclang-linker --ld-path=%s' % (FRONTS / 'ld64'),
            'XCODE_VERSION_ACTUAL': xcode[0], 'XCODE_PRODUCT_BUILD_VERSION': xcode[1],
            'CODE_SIGNING_REQUIRED': 'NO', 'SWIFT_STDLIB_TOOL_STRIP_BITCODE': 'NO',
            'ENABLE_USER_SCRIPT_SANDBOXING': 'NO', 'DISABLE_TASK_SANDBOXING': 'YES',    # a Mac's program makes the sandbox, and there is none here (README.md says so)
            'BASH_ENV': HERE / 'pods/mac.bash',                 # a setting reaches the scripts of a build in their environment
            **({'FL_BASH_ENV': os.environ['BASH_ENV']} if os.environ.get('BASH_ENV') else {}),
            'SWIFT_ENABLE_EXPLICIT_MODULES': 'NO',              # with them swift-build looks through all imports again in every build
            '__DIAGNOSE_INVALID_DEPLOYMENT_TARGET_AS_ERROR': 'NO',      # packages for older iOS than the SDK supports are built, with a warning
            # The SDK's C++ library says by #warning that it no longer supports iOS before 15. That stays a warning where a target makes errors of them.
            **{'FL_BEFORE_15_%d' % major: '-Wno-error=#warnings' for major in range(2, 15)}}
        before_15 = '$(FL_BEFORE_15_$(IPHONEOS_DEPLOYMENT_TARGET:base:base))'       # twice: 13.4.1 has two dots
        other_case = '-idirafter "%s"' % (self.work / 'case-names')                 # case_names.py
        simulator = {
            'ARCHS': 'arm64', 'ONLY_ACTIVE_ARCH': 'YES', 'CODE_SIGN_IDENTITY': '-', 'ALTERNATE_LINKER': 'lld', 'MODULE_VERIFIER_KIND': 'builtin',
            'CC': KIT / 'c-family/bin/clang', 'CPLUSPLUS': KIT / 'c-family/bin/clang++',
            'OTHER_CFLAGS': '$(inherited) -resource-dir %s %s %s' % (resources, other_case, before_15),
            'OTHER_CPLUSPLUSFLAGS': '$(inherited) %s' % before_15,
            # -fno-define-target-os-macros: Swift sees TARGET_OS_SIMULATOR and its like only when the SDK's header defines them, not when clang has them built in.
            'OTHER_SWIFT_FLAGS': '$(inherited) -resource-dir %s -Isystem %s -Xcc -idirafter -Xcc %s -Xcc -idirafter -Xcc "%s" -Xcc -fno-define-target-os-macros -runtime-compatibility-version none '
                                 '-Xfrontend -enable-cross-import-overlays %s' % (darwin, darwin / 'shims', KIT / 'swift/usr/include', self.work / 'case-names', plugins),
            # -L: libswiftCxx.a and libswiftCxxStdlib.a, which Swift that reads C++ asks for. -lc++: Apple's toolchain adds it to every program by itself
            'OTHER_LDFLAGS': '$(inherited) $(FL_LINKER_$(LINKER_DRIVER)) -Xlinker -fixup_chains -Xlinker -F%s -L%s %s %s -lc++'
                             % (self.sdk / 'System/Library/SubFrameworks', darwin / 'iphonesimulator', os.environ['IOSSIM_RT'], self.work / 'helpers/libflswiftcompat.a'),
            'OTHER_LDRFLAGS': '$(inherited) $(FL_LINKER_$(LINKER_DRIVER))',
            # clang takes a prefix header that is compiled as a module of the same name for a module of C++20. Included as text it is the same code.
            'GCC_PRECOMPILE_PREFIX_HEADER': 'NO'}
        text = ''.join('%s = %s\n' % one for one in plain.items()) + ''.join('%s[sdk=iphonesimulator*] = %s\n' % one for one in simulator.items()) + ''.join('%s = %s\n' % one for one in self.more)
        # swift-build knows the file by its name and reads it once, so the name changes with the content.
        path = self.work / 'settings' / (hashlib.sha256(text.encode()).hexdigest()[:16] + '.xcconfig')
        write(path, text)
        return path

    def xcode(self):
        """(version, build) of the Xcode that the SDK comes in, as an app's Info.plist names it"""
        known = dict(re.findall(r'([0-9.]+)=(\S+)', (KIT / 'sdks.txt').read_text())) if (KIT / 'sdks.txt').is_file() else {}
        numbers = (self.version.split('.') + ['0', '0'])[:3]
        version, _, build = known.get(self.version, '').partition(':')
        return version or '%s%s%s' % tuple(numbers), build

    # ------------------------------------------------------------ the engine
    def engine(self, settings):
        """(exit status, what it said)"""
        parameters = self.work / 'parameters.json'
        write(parameters, json.dumps({
            'action': 'build', 'configurationName': self.config, 'overrides': {'commandLineConfigPath': str(settings)},
            'activeRunDestination': {'platform': 'iphonesimulator', 'sdk': 'iphonesimulator', 'sdkVariant': None, 'targetArchitecture': 'arm64', 'supportedArchitectures': ['arm64'],
                                     'disableOnlyActiveArch': False, 'hostTargetedPlatform': None}}))
        # The plans hold the environment of every script, with whatever secret is in it.
        plans = self.data / 'Intermediates.noindex/XCBuildData'
        plans.mkdir(parents=True, exist_ok=True)
        plans.chmod(0o700)
        command = [str(KIT / 'bin/swbuild'), 'build', str(self.work / 'project.pif.json'), '--target', self.target, '--configuration', self.config,
                   '--derivedDataPath', str(self.data), '--buildParametersFile', str(parameters)]
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        most = 65536 if hard == resource.RLIM_INFINITY else min(hard, 65536)
        if soft < most:                                         # it keeps the SDK's headers open, thousands of them
            resource.setrlimit(resource.RLIMIT_NOFILE, (most, hard))
        said, cycle, ended, killed, failed = [], None, listen.ended_for_memory(), False, False
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env, text=True, errors='replace') as child:
            for line in child.stdout:
                sys.stdout.write(line)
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


if __name__ == '__main__':
    if len(sys.argv) < 5 or not all('=' in one for one in sys.argv[5:]):
        sys.exit(__doc__)
    try:
        sys.exit(Build(*sys.argv[1:]).run())
    except subprocess.CalledProcessError as failure:
        sys.exit(failure.returncode if failure.returncode > 0 else 1)
