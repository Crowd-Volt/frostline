"""A Flutter app, made ready for swift-build: what `flutter build ios` does before it calls Xcode.

  1. The release of Flutter that the project was made with (releases.py), in a folder of flb's own (sdk.py).
  2. `flutter pub get`: the Dart packages, and the files that the Xcode project reads: Generated.xcconfig, the list of plugins, a Podfile when a plugin needs one.
  3. The changes that this release makes to a project of an older one, in the project itself, as on a Mac.
  4. The script that Flutter's scheme runs before a build. It lays Flutter.framework where the plugins' Swift packages look for it.

After that it is an Xcode project like others, with pods or without. Its script phases call Flutter, which compiles the Dart code to a kernel file: that is a Debug
app, which is what Flutter makes for a simulator on a Mac too."""
import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import advice
import not_there
import pbx
import project
import schemes
from flutter import generated, releases, sdk
from listen import Fail, say

KIT = Path(__file__).resolve().parents[2]
APPLICATION = 'com.apple.product-type.application'
GENERATED = ('Generated.xcconfig', 'flutter_export_environment.sh')
NO_PACKAGE = re.compile(r'could not find package (\S+) at "([^"]+)"')
OWN_PACKAGE = re.compile(r"""^  (\w+):[ \t]*(?:#.*)?\n    +path:[ \t]*["']?([^\s"'#]+)""", re.M)      # path: below git: is a folder of that repository, and stands deeper
OLD_DART = re.compile(r'The current Dart SDK version is (\d+\.\d+\.\d+)\S*\n(?:.*\n)*?.*requires SDK version (?:\^|>=)(\d+\.\d+\.\d+)[\s,<]')
NO_FILE = re.compile(r"Error when reading '([^']+\.dart)': No such file or directory")
NO_ARM64 = re.compile(r'^(.*\bEXCLUDED_ARCHS\[sdk=iphonesimulator\*\]=.*?) arm64\b', re.M)
NO_FLAVOR = re.compile(r'\breportFlavorNotFoundAndExit\b|\bspecify a --flavor option\b')
NO_PLUGIN = re.compile(r"/GeneratedPluginRegistrant\.(?:m|swift):\d+:\d+: error: (?:module '\w+' not found|no such module '\w+'|'[^'\n]+' file not found)")
NO_ASSET = re.compile(r'No file or variants found for asset: (\S+?)\.?(?:\\n|\s|$)')
OWN_ERROR = re.compile(r'^ *(?:.*: )?lib/\S+\.dart:\d+:\d+: Error: ', re.M)
MIRROR = re.compile(r'https://(?:pub\.flutter-io\.cn|mirrors\.tuna\.tsinghua\.edu\.cn/dart-pub|mirror\.sjtu\.edu\.cn/dart-pub)/?')     # those that Flutter's own page names
OF_A_MIRROR = re.compile(r'(?m)^( +url: "?)%s("?)$' % MIRROR.pattern)


class App:
    def __init__(self, root, work, cache, option=None, entry=None, config='Debug', scheme=None):
        """ROOT: the folder with pubspec.yaml. WORK: this project's folder in flb's cache. CACHE: where the releases of Flutter lie. OPTION: the release that the person named.
        SCHEME: the one to build by. For Flutter each that is not called Runner is a flavor."""
        self.flavor = scheme if (scheme or 'runner').lower() != 'runner' else None
        self.root, self.ios, self.work, self.cache, self.option, self.entry, self.config = Path(root), Path(root) / 'ios', Path(work), Path(cache), option, entry, config
        self.version, self.why = (option, 'asked for') if option else releases.choose(self.root)
        self.log = self.work / 'flutter.log'

    def ready(self, products):
        """Steps 1 to 4. PRODUCTS: where swift-build puts what it makes. Returns the environment for the build."""
        say('Flutter %s: %s' % (self.version, self.why))
        with sdk.ready(self.cache, self.version, self.log) as (self.sdk, env):
            env.update(zip(('FLB_XCODE_VERSION', 'FLB_XCODE_BUILD'), xcode()))
            tool = sdk.tool(self.cache, self.sdk.root, env, self.log)
            self.pub_get(tool, env)
            self.made_by_generators()
            self.update(tool, env)
        self.raise_the_packages()
        self.enter()
        env = sdk.environment(self.sdk.root)
        self.before_the_build(products, env)
        return env

    # ------------------------------------------------------------ flutter pub get
    def pub_get(self, tool, env):
        podfile = self.ios / 'Podfile'
        own = os.path.lexists(podfile)
        # Plugins are copied into these folders, and `flutter build ios` makes them before it gets there. rsync makes one missing folder, not two.
        for system in ('ios', 'macos'):
            if (self.root / system).is_dir():
                (self.root / 'build' / system / 'SourcePackages').mkdir(parents=True, exist_ok=True)
        if not shutil.which('sysctl', path=env['PATH']):
            raise Fail("Flutter's tool asks sysctl about this machine, and there is none; `sudo apt-get install procps` brings it")
        self.forget_the_packages_of_another()
        self.lock_of_a_mirror(env)
        try:
            with self.written_again():
                sdk.call('`flutter pub get`', [*tool, 'pub', 'get'], self.log, env=env, cwd=self.root)
        except Fail as failure:
            text = self.why_no_packages(releases.read(self.log))
            if text:
                raise failure.more(text) from failure
            raise
        root = re.search(r'(?m)^FLUTTER_ROOT=(.*)$', releases.read(self.ios / 'Flutter' / GENERATED[0]))
        if root and Path(root[1]) != self.sdk.root:             # the build and the Podfile would take that one
            raise Fail('%s names another Flutter, %s, after `flutter pub get` with the one in %s' % (self.ios / 'Flutter' / GENERATED[0], root[1], self.sdk.root))
        if not own:
            self.podfile_for_swift(podfile)
        self.settings_of_the_pods(podfile)

    def settings_of_the_pods(self, podfile):
        """The line with which the app gets the settings of its pods, as Flutter's own tool writes it. When all plugins are Swift packages and the project still has a Podfile, that one waits
        for a Podfile.lock: `flutter build ios` then fails in the first build and works in the second."""
        for name in ('Debug', 'Release') if podfile.is_file() else ():
            path = self.ios / 'Flutter' / (name + '.xcconfig')
            if path.is_file() and 'Pods/Target Support Files/Pods-' not in path.read_text(errors='surrogateescape'):
                path = path.resolve()
                fresh = path.with_name('.%s.new' % path.name)           # a file of the project: whoever stops the build here keeps it whole
                fresh.write_bytes(b'#include? "Pods/Target Support Files/Pods-Runner/Pods-Runner.%s.xcconfig"\n' % name.lower().encode() + path.read_bytes())
                shutil.copymode(path, fresh)
                os.replace(fresh, path)

    def why_no_packages(self, said):
        """What to do when `flutter pub get` SAID why it stopped, or None"""
        missing, old = NO_PACKAGE.search(said), OLD_DART.search(said)
        # Without a network pub stops before it looks at the project's own folders.
        gone = [missing.groups()] if missing else [one for one in OWN_PACKAGE.findall(releases.read(self.root / 'pubspec.yaml')) if not (self.root / one[1] / 'pubspec.yaml').is_file()]
        text = (not_there.no_package(self.root, gone[0][0], self.root / gone[0][1]) if gone else None) or advice.no_network(self.root, said, said)
        if text:
            return text
        fits = sorted((one for one, facts in releases.held()['releases'].items() if old and releases.numbers(facts['dart']) >= releases.numbers(old[2])), key=releases.numbers)
        return 'Flutter %s has Dart %s, and a package of the project needs %s. --flutter %s takes the first release that has it' % (self.version, old[1], old[2], fits[0]) if fits else None

    def after(self, said, log):
        """What to do when the build SAID its errors and stopped, or None. LOG: all that was said"""
        gone = NO_FILE.findall(log)
        if any(Path(one).name == 'firebase_options.dart' for one in gone):
            return '%s belongs to a Firebase project, and the one of the author is not in the repository. `flutterfire configure` makes the file for a project of yours' % gone[0]
        podfile = self.ios / 'Podfile'
        if NO_PLUGIN.search(said) and podfile.is_file() and 'flutter' not in podfile.read_text(errors='replace').lower():
            return ("%s does not install Flutter's plug-ins, so Xcode stops here too. If nothing in it is yours, delete it: the next build writes Flutter's own. Else take the lines with "
                    'flutter_root, podhelper and flutter_install_all_ios_pods out of the Podfile of a new app (`flutter create`)' % podfile)
        text = not_there.missing(self.root, [self.root / one for one in gone + NO_ASSET.findall(said)])
        if text or not OWN_ERROR.search(said):
            return text
        return "The errors stand in the app's own Dart code, and Flutter %s refuses it on a Mac too. If the app was written for another release, --flutter X.Y.Z takes that one" % self.version

    def forget_the_packages_of_another(self):
        """The list of packages names the folder of the Flutter that made it, a user's own for instance. pub does not always see that the folder is another one now. The list of
        another project, in a folder above this one, stays."""
        for folder in releases.where_pub_writes(self.root):
            listed = folder / '.dart_tool/package_config.json'
            if listed.is_file():
                try:
                    found = {one.get('name'): one.get('rootUri') for one in json.loads(listed.read_text())['packages']}
                except (ValueError, KeyError, TypeError, AttributeError):
                    found = {'flutter': None}
                if 'flutter' in found and found['flutter'] != (self.sdk.root / 'packages/flutter').as_uri():
                    listed.unlink()
                return

    def lock_of_a_mirror(self, env):
        """In China pub reads a mirror of pub.dev (PUB_HOSTED_URL), and pubspec.lock then names that address. Where the variable is not set, pub takes each of these packages for
        another one and its newest version in the place of the locked one. So the address changes before, as pub changes it anyway, and the versions and their sums stay."""
        for folder in releases.where_pub_writes(self.root):
            path = folder / 'pubspec.lock'
            text = releases.read(path)
            if text and not env.get('PUB_HOSTED_URL') and not MIRROR.search(releases.read(self.root / 'pubspec.yaml')):
                changed = OF_A_MIRROR.sub(r'\1https://pub.dev\2', text)
                if changed != text:
                    path.write_text(changed)
                    say('pubspec.lock names a mirror of pub.dev, and here pub reads pub.dev itself: the address was changed in it, and the versions stay')
                return

    @contextlib.contextmanager
    def written_again(self):
        """Flutter writes GENERATED, the settings with its own folder, the app's version and the file it begins with, in every `flutter build ios`, but in `pub get` only
        when they are older than itself. So they go before that. What comes back with the same words keeps its time, and all of it comes back when nothing was written.
        Once the pods are there, releases before 3.41 ask xcodebuild whether one of them leaves arm64 out for the simulator. Nothing answers that here, and then they leave arm64
        out for the whole app: the second build of an app with pods had nothing in it. A phone here has no other processor. A pod without a part for it is named (advice.py)."""
        paths = [self.ios / 'Flutter' / name for name in GENERATED]
        before = {path: (path.read_bytes(), path.stat()) for path in paths if path.is_file()}
        for path in before:
            path.unlink()
        try:
            yield
        finally:
            for path in paths:
                text = releases.read(path)
                if NO_ARM64.search(text):
                    path.write_text(NO_ARM64.sub(r'\1', text))
            for path, (data, facts) in before.items():
                if not path.is_file():
                    path.write_bytes(data)
                    path.chmod(facts.st_mode & 0o777)
                if path.read_bytes() == data:
                    os.utime(path, ns=(facts.st_atime_ns, facts.st_mtime_ns))

    def podfile_for_swift(self, made):
        """Flutter up to 3.32 has two templates for a Podfile and asks xcodebuild whether the app is written in Swift. Nothing answers that here, so its tool took the one for
        Objective-C, without `use_frameworks!`, and `pod install` stops at the first Swift pod that needs another one."""
        templates = self.sdk.root / 'packages/flutter_tools/templates/cocoapods'
        taken, fits = templates / 'Podfile-ios-objc', templates / 'Podfile-ios-swift'
        if made.is_file() and taken.is_file() and fits.is_file() and made.read_bytes() == taken.read_bytes() and written_in_swift(self.ios):
            shutil.copyfile(fits, made)

    def made_by_generators(self):
        entry = self.entry or 'lib/main.dart'
        if not (self.root / entry).is_file() and (self.entry or not self.names_its_entry()):
            others = [path.relative_to(self.root).as_posix() for path in sorted((self.root / 'lib').rglob('*.dart')) if path.name.startswith('main') and re.search(r'\bmain\s*\(', releases.read(path))]
            raise Fail('There is no %s in %s. --entry FILE names the Dart file that the app begins with%s' % (entry, self.root, others and ': ' + ', '.join(others[:8]) or ''))
        found = generated.missing(self.root, entry)
        if found:
            raise Fail(generated.refusal(found, self.root, self.sdk.root / 'bin'))

    def names_its_entry(self):
        """A project may say in its own settings which Dart file each configuration begins with"""
        return any('FLUTTER_TARGET' in releases.read(path) for path in [*self.ios.glob('*.xcodeproj/project.pbxproj'), *self.ios.glob('Flutter/*.xcconfig')] if path.name != GENERATED[0])

    # ------------------------------------------------------------ the project
    def update(self, tool, env):
        """What `flutter build ios` changes in a project of an older release: the oldest iOS, the scheme, Swift packages and others (tool.dart)"""
        env = dict(env, FLB_PLUTIL=str(KIT / 'swift/usr/bin/plutil'), PATH=os.pathsep.join([str(KIT / 'swb/script-bin'), str(KIT / 'swb/bin'), env['PATH']]))
        env.update({'FLB_FLAVOR': self.flavor} if self.flavor else {})
        log = self.log.with_name('flutter-project.log')
        try:
            sdk.call('bringing the project up to date with Flutter %s' % self.version, [*tool, '--flb-update-project'], log, env=env, cwd=self.root)
        except Fail as failure:
            names = [name for one in sorted(self.ios.glob('*.xcodeproj')) for name in schemes.files(one)] if NO_FLAVOR.search(releases.read(log)) else ()
            raise failure.more('The project has no scheme %s, but %s. Each is a flavor: --flavor NAME builds one, as in `flutter run --flavor NAME`' % (self.flavor or 'Runner', ', '.join(names))) if names else failure

    def raise_the_packages(self):
        """The generated package with the plugins asks for the app's oldest iOS when that is higher than Flutter's own, so that a plugin which needs it fits"""
        manifest = self.ios / 'Flutter/ephemeral/Packages/FlutterGeneratedPluginSwiftPackage/Package.swift'
        text = manifest.read_text() if manifest.is_file() else ''
        now, wants = re.search(r'\.iOS\("([0-9.]+)"\)', text), None
        for one in sorted(self.ios.glob('*.xcodeproj')) if now else ():
            converter = project.Converter(str(one))
            apps = {name: target for target, name, kind, _ in converter.p.targets() if kind == APPLICATION}
            if apps:
                wants = converter.setting(apps.get('Runner', next(iter(apps.values()))), 'IPHONEOS_DEPLOYMENT_TARGET', self.config)
                break
        if now and re.fullmatch(r'[0-9]+(\.[0-9]+)*', wants or '') and releases.numbers(wants) > releases.numbers(now[1]):
            manifest.write_text(text.replace(now[0], '.iOS("%s")' % wants, 1))

    def enter(self):
        """What `flutter build ios -t FILE` writes and `pub get` does not: the Dart file that the app begins with, and in releases before 3.0 that each widget knows its
        place in the source. Hot reload compiles the changes so, and an app without that takes none."""
        flavor = {'FLAVOR': self.flavor, 'DART_DEFINES': base64.b64encode(b'FLUTTER_APP_FLAVOR=' + self.flavor.encode()).decode()} if self.flavor else {}      # its assets, and appFlavor in Dart
        wanted = {'TRACK_WIDGET_CREATION': 'true', **flavor, **({'FLUTTER_TARGET': self.entry} if self.entry else {})}
        for name, form in zip(GENERATED, ('%s=%s', 'export "%s=%s"')):
            path = self.ios / 'Flutter' / name
            before = releases.read(path)
            lines = [line for line in before.splitlines() if not line.startswith(tuple(form.partition('%')[0] + one + '=' for one in wanted))]
            if path.is_file() and not all(form % one in before.splitlines() for one in wanted.items()):
                path.write_text('\n'.join(lines + [form % one for one in wanted.items()]) + '\n')

    def before_the_build(self, products, env):
        """Flutter's scheme runs `xcode_backend.sh prepare` before a build. swift-build builds targets and knows no schemes, so it runs here, with the settings that Xcode gives it."""
        if not any('xcode_backend.sh' in text and re.search(r'\bprepare\b', text) for text in scheme_scripts(self.ios)):
            return
        products = Path(products)
        products.mkdir(parents=True, exist_ok=True)
        for line in (self.ios / 'Flutter/Generated.xcconfig').read_text().splitlines():
            name, is_one, value = line.partition('=')
            if is_one and not line.startswith('//') and '[' not in name:
                env = dict(env, **{name.strip(): value.strip()})
        env = dict(env, CONFIGURATION=self.config, ACTION='build', BUILT_PRODUCTS_DIR=str(products), TARGET_BUILD_DIR=str(products), SDKROOT=str((KIT / 'sdk/default/SDK').resolve()),
                   PLATFORM_NAME='iphonesimulator', ARCHS='arm64', NATIVE_ARCH='arm64', ONLY_ACTIVE_ARCH='YES', SRCROOT=str(self.ios), SOURCE_ROOT=str(self.ios), PROJECT_DIR=str(self.ios),
                   EXPANDED_CODE_SIGN_IDENTITY='-', CODE_SIGNING_REQUIRED='NO', PATH=os.pathsep.join([str(KIT / 'swb/script-bin'), str(KIT / 'swb/bin'), str(KIT / 'swift/usr/bin'), env['PATH']]))
        sdk.call('laying out Flutter.framework', ['bash', self.sdk.root / 'packages/flutter_tools/bin/xcode_backend.sh', 'prepare'], self.log.with_name('flutter-prepare.log'), env=env, cwd=self.ios)

    # ------------------------------------------------------------ hot reload
    def reached(self):
        """(arguments, variables) that the app is started with, so that Flutter's tool can reach its Dart VM: a free port, by its older name too. The VM makes a secret word
        and answers nobody who does not say it. The engine tells the word to the system's log, and with these variables the app writes that log to its own as well, as when
        Xcode starts it. It would also tell it to everybody on this machine who asks for a Dart VM by multicast DNS, so it does not do that."""
        with socket.create_server(('127.0.0.1', 0)) as free:
            self.port = free.getsockname()[1]
        return (['--vm-service-port=%d' % self.port, '--observatory-port=%d' % self.port, '--disable-vm-service-publication', '--disable-observatory-publication'],
                {'OS_ACTIVITY_MODE': 'default', 'OS_ACTIVITY_DT_MODE': 'YES'})

    def stay(self, address):
        """`flutter attach`, on the person's own terminal, until q. The app is reached by its ADDRESS alone. The tool wants a device all the same, and flutter-tester is the
        one that every machine has. The address goes to it in its environment (tool.dart), and it starts no helper of its own (DDS), because every account can read the words
        of a command, and the address stands among those of DDS."""
        say('r puts the saved edits into the app while it runs, R starts its Dart code anew, q ends the app and the phone')
        env = dict(sdk.environment(self.sdk.root), FLB_DEBUG_URL=address, **dict(zip(('FLB_XCODE_VERSION', 'FLB_XCODE_BUILD'), xcode())))
        if 'CI' not in os.environ:
            del env['CI']                                   # a person sits here
        return subprocess.run([*sdk.tool(self.cache, self.sdk.root, env, self.log), 'attach', '--no-version-check', '--no-dds', '-d', 'flutter-tester', '--show-test-device', '--target', self.entry or 'lib/main.dart'], cwd=self.root, env=env).returncode

    # ------------------------------------------------------------ what CocoaPods reads
    def plugins(self):
        """A file that changes when the pods have to be installed again: which plugins there are, where, and for those that lie in the project itself which files they have"""
        listed = json.loads(releases.read(self.root / '.flutter-plugins-dependencies') or '{}')
        rows = [self.version]
        for one in (listed.get('plugins') or {}).get('ios') or []:
            rows.append(json.dumps(one, sort_keys=True))
            folder = Path(one.get('path', ''))
            if folder.is_absolute() and not {'.pub-cache', 'hosted'} & set(folder.parts):
                own = sorted(path for system in ('ios', 'darwin') for path in (folder / system).rglob('*') if not {'build', '.build', 'Pods'} & set(path.relative_to(folder).parts))
                rows += [str(path) + ('\n' + releases.read(path) if path.suffix == '.podspec' else '') for path in own]
        path = self.work / 'plugins'
        path.write_text('\n'.join(rows))
        return path


def xcode():
    """(version, build) of the Xcode that the kit's SDK comes in, as swb/bin/xcodebuild says them"""
    version = json.loads((KIT / 'sdk/default/SDK/SDKSettings.json').read_text())['Version']
    build = re.search(r'^%s=\S+:(\S+)' % re.escape(version), releases.read(KIT / 'sdks.txt'), re.M)
    return version, build[1] if build else 'unknown'


def written_in_swift(ios):
    """What Flutter's tool asks Xcode for that: do the settings of the project's first target name a SWIFT_VERSION?"""
    try:
        one = pbx.Project(str(ios / 'Runner.xcodeproj'))
        lists = [one.root.get('buildConfigurationList'), one.o[one.root['targets'][0]].get('buildConfigurationList')]
        return any('SWIFT_VERSION' in one.o[name].get('buildSettings', {}) for each in lists if each for name in one.o[each]['buildConfigurations'])
    except (pbx.NotAProject, OSError, LookupError, TypeError, AttributeError):
        return False


def scheme_scripts(ios):
    """The scripts that the project's shared schemes run before a build"""
    for scheme in sorted(ios.glob('*.xcodeproj/xcshareddata/xcschemes/*.xcscheme')):
        try:
            found = ElementTree.parse(scheme).getroot().findall('./BuildAction/PreActions/ExecutionAction/ActionContent')
        except ElementTree.ParseError:
            continue
        yield from (one.get('scriptText') or '' for one in found)
