"""Flutter apps: which release a project gets, where that release comes from, and what is done to the project before swift-build has it. No network, no Flutter."""
import contextlib
import fcntl
import hashlib
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

from support import ROOT, Case, load, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import listen  # noqa: E402
from flutter import app, releases, sdk  # noqa: E402

flb = load('flb')
PUBSPEC = 'name: demo\nenvironment:\n  sdk: %s\n%sdependencies:\n  flutter:\n    sdk: flutter\n  http: ^1.0.0\n'
COMMIT, ENGINE = 'c' * 40, 'e' * 40


def packed(**files):
    """The bytes of a .zip; a name's __ stands for a slash"""
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as made:
        for name, text in files.items():
            made.writestr(zipfile.ZipInfo(name.replace('__', '/')), text)
    return data.getvalue()


class Flutter(Case):
    def project(self, name='app', dart='^3.4.0', flutter='', ios=True, **files):
        """A Flutter project; FILES: more of its files, by a name with __ for a slash"""
        root = self.dir / name
        self.file(root / 'pubspec.yaml', PUBSPEC % (json.dumps(dart), '  flutter: "%s"\n' % flutter if flutter else ''))
        if ios:
            self.file(root / 'ios/Runner.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{}')
        for one, text in files.items():
            self.file(root / one, text)
        return root


def lock(version, flutter='3.0.0', **other):
    """A pubspec.lock as Flutter VERSION writes it, for a project that asks for FLUTTER at least"""
    known = releases.held()['releases'][version]
    rows = ['  %s:\n    dependency: transitive\n    description:\n      name: %s\n    source: hosted\n    version: "%s"\n' % (name, name, at) for name, at in {**known['fixes'], **other}.items()]
    return 'packages:\n%ssdks:\n  dart: ">=%s <4.0.0"\n  flutter: ">=%s"\n' % (''.join(rows), known['dart'], flutter)


class Release(Flutter):
    """A release in flb's own folder"""
    def known(self, *names, **sums):
        """A releases.json with 3.24.5; SUMS: {name of an archive: its bytes}"""
        archives = [name for name, _ in names]
        held = {'archives': archives, 'engines': {ENGINE: [one and hashlib.sha256(one).hexdigest() for _, one in names]}, 'others': {}, 'releases': {'3.24.5': {'commit': COMMIT, 'engine': ENGINE}}}
        patcher = patch.object(releases, 'held', return_value=held)
        patcher.start()
        self.addCleanup(patcher.stop)
        return held

    def curl(self, answers):
        """Stands in for listen.run; ANSWERS: {end of an address: bytes}"""
        self.fetched = []

        def run(command, log, **_):
            self.fetched.append(command[-1])
            Path(command[command.index('-o') + 1]).write_bytes(next(data for end, data in answers.items() if command[-1].endswith(end)))
        return patch.object(sdk, 'run', run)

    def ask(self, store, path):
        with urllib.request.urlopen('%s/%s' % (store.address, path), timeout=10) as answer:
            return answer.read()

    def test_the_store_gives_only_what_has_the_sum(self):
        self.known(('good.zip', b'good'), ('bad.zip', b'other'), ('none.zip', None))
        with self.curl({'good.zip': b'good', 'bad.zip': b'bad'}):
            with sdk.Store(self.dir / 'store', ENGINE, self.dir / 'log') as store:
                path = 'flutter_infra_release/flutter/%s/' % ENGINE
                self.assertEqual([self.ask(store, path + 'good.zip') for _ in range(2)], [b'good', b'good'])
                for name in ('bad.zip', 'none.zip', 'unknown.zip', '../../etc/passwd'):
                    with self.assertRaises(urllib.error.HTTPError) as refused:
                        self.ask(store, path + name)
                    refused.exception.close()
                self.assertEqual(refused.exception.code, 404)
            self.assertEqual([one.rsplit('/', 1)[1] for one in self.fetched], ['good.zip', 'bad.zip'], 'each once, and nothing without a sum')
            self.assertEqual([one.name[-8:] for one in (self.dir / 'store').iterdir()], ['good.zip'])
            with self.assertRaisesRegex(listen.Fail, r'(?s)no network\nFlutter asked for something that flb did not give it: .*none\.zip'):
                with sdk.Store(self.dir / 'store', ENGINE, self.dir / 'log') as store:
                    store.file(path + 'none.zip')
                    raise listen.Fail('no network')

    def test_where_the_store_fetches(self):
        self.known(('a.zip', b'a'))
        with self.curl({'a.zip': b'a'}), patch.dict(os.environ, FLUTTER_STORAGE_BASE_URL='https://mirror.example/'):
            sdk.Store(self.dir / 'store', ENGINE, self.dir / 'log').file('flutter_infra_release/flutter/%s/a.zip' % ENGINE)
        self.assertEqual(self.fetched, ['https://mirror.example/flutter_infra_release/flutter/%s/a.zip' % ENGINE])

    def test_a_clone_is_the_commit_of_the_release_with_nothing_changed(self):
        root = self.dir / 'flutter'
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        self.file(root / 'f', 'x')
        subprocess.run(['git', '-C', str(root), 'add', 'f'], check=True)
        subprocess.run(['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'x'], check=True)
        head = sdk.git(root, 'rev-parse', 'HEAD').stdout.strip()
        sdk.check(root, head)
        self.file(root / 'bin/cache/more', 'what the tool made')
        sdk.check(root, head)
        with self.assertRaisesRegex(listen.Fail, 'and not at 0000'):
            sdk.check(root, '0' * 40)
        self.file(root / 'f', 'changed')
        with self.assertRaisesRegex(listen.Fail, r'were changed \(M f\)'):
            sdk.check(root, head)

    def test_a_clone_of_another_commit_is_never_taken(self):
        self.known()

        def clone(command, log, **_):
            self.assertIn('clone', command)
            subprocess.run(['git', 'init', '-q', str(command[-1])], check=True)
            subprocess.run(['git', '-C', str(command[-1]), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x'], check=True)
        with patch.object(sdk, 'run', clone), patch.object(sdk, 'say'), self.assertRaisesRegex(listen.Fail, 'and not at cccc'), sdk.ready(self.dir / 'cache', '3.24.5', self.dir / 'log'):
            self.fail('it was taken')
        self.assertFalse((self.dir / 'cache/3.24.5').exists())

    def test_a_release_that_is_not_in_the_list(self):
        with self.assertRaisesRegex(listen.Fail, r'flb knows no Flutter 9\.9\.9\. .*pin_release\.py 9\.9\.9` adds it'), sdk.ready(self.dir, '9.9.9', self.dir / 'log'):
            self.fail('it was taken')
        self.assertTrue((ROOT / 'swb/flutter/pin_release.py').is_file())

    def test_the_users_own_flutter_is_not_used(self):
        with patch.dict(os.environ, FLUTTER_ROOT='/theirs', FLUTTER_GIT_URL='https://other.example', FLUTTER_STORAGE_BASE_URL='https://mirror.example', PATH='/a:/usr/sbin'):
            env = sdk.environment(Path('/ours'))
        self.assertEqual({name: value for name, value in env.items() if name.startswith('FLUTTER_')}, {'FLUTTER_ROOT': '/ours', 'FLUTTER_STORAGE_BASE_URL': 'https://mirror.example', 'FLUTTER_SUPPRESS_ANALYTICS': 'true'})
        self.assertEqual(env['PATH'].split(':'), ['/ours/bin', '/ours/bin/cache/dart-sdk/bin', '/a', '/usr/sbin', '/usr/local/sbin', '/sbin'], 'the folders of the system last, and none twice')

    def test_what_a_release_says_that_it_is(self):
        root = self.dir / 'flutter'
        self.stand_in(root / 'bin/flutter', 'print("Building the tool...\\n{\\"frameworkVersion\\": \\"3.24.5\\", \\"engineRevision\\": \\"%s\\"}\\nmore")' % ENGINE)
        self.assertEqual(sdk.answer(root, dict(os.environ)), ('3.24.5', ENGINE))
        self.stand_in(root / 'bin/flutter', 'sys.exit("no Dart")')
        with self.assertRaisesRegex(listen.Fail, r'(?s)does not start:\nno Dart'):
            sdk.answer(root, dict(os.environ))

    def test_the_engine_for_ios(self):
        data = packed(**{'Flutter.xcframework__Info.plist': '<plist/>'})
        self.known(*((one + '/artifacts.zip', data) for one in sdk.IOS))
        root, store = self.dir / 'flutter', sdk.Store(self.dir / 'store', ENGINE, self.dir / 'log')
        with self.curl({'ios/artifacts.zip': data, 'ios-profile/artifacts.zip': data, 'ios-release/artifacts.zip': b'cut off'}), self.assertRaisesRegex(listen.Fail, 'has the sha256 .*and swb/flutter/releases.json has'):
            sdk.ios_engine(root, ENGINE, store)
        self.assertFalse((root / 'bin/cache/ios-sdk.stamp').exists())
        with self.curl({'.zip': data}):
            sdk.ios_engine(root, ENGINE, store)
        self.assertEqual(len(self.fetched), 1, 'the two that were right are kept')
        with patch.object(sdk, 'unpack', side_effect=AssertionError('it is there')):
            sdk.ios_engine(root, ENGINE, store)
        for one in sdk.IOS:
            self.assertTrue((root / 'bin/cache/artifacts/engine' / one / 'Flutter.xcframework/Info.plist').is_file())

    def test_a_program_in_an_archive_stays_one(self):
        data, made = io.BytesIO(), zipfile.ZipInfo('bin/tool')
        made.external_attr = 0o755 << 16
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr(made, 'x')
        sdk.unpack(self.file('a.zip', data.getvalue()), self.dir / 'out')
        self.assertTrue(os.access(self.dir / 'out/bin/tool', os.X_OK))

    def test_the_files_that_an_old_shader_compiler_includes(self):
        data = packed(impellerc='x64', shader_lib__flutter__a='//')
        tools = self.dir / 'flutter/bin/cache/artifacts/engine/linux-arm64'
        with self.curl({'.zip': data}):
            for text, one, times in ((None, data, 0), ('arm64', None, 0), ('arm64', data, 1), ('arm64', data, 1)):      # no compiler (3.0), no such files anywhere (3.3), missing (3.7), there
                if text:
                    self.file(tools / 'impellerc', text)
                self.known(('linux-x64/artifacts.zip', one))
                sdk.shader_files(self.dir / 'flutter', ENGINE, sdk.Store(self.dir / 'store', ENGINE, self.dir / 'log'))
                self.assertEqual((len(self.fetched), not text or (tools / 'impellerc').read_text() == text), (times, True))
        self.assertEqual((tools / 'shader_lib/flutter/a').read_text(), '//')

    def test_the_libraries_that_a_package_looks_for_in_the_folder_of_x64(self):
        engine = self.dir / 'flutter/bin/cache/artifacts/engine'
        for machine, there in (('x86_64', False), ('aarch64', True), ('aarch64', True)):          # again at each build
            with patch.object(sdk.os, 'uname', return_value=type('Uname', (), {'machine': machine})):
                sdk.libraries_of_arm(self.dir / 'flutter')
            self.assertEqual((engine / 'linux-x64').is_dir(), there, machine)
        for name in ('libpath_ops.so', 'libtessellator.so'):
            self.file(engine / 'linux-arm64' / name, 'arm64 ' + name)                             # Flutter's tool brings them later
            self.assertEqual((engine / 'linux-x64' / name).read_text(), 'arm64 ' + name)
        (engine / 'linux-x64/libpath_ops.so').unlink()
        self.file(engine / 'linux-x64/libpath_ops.so', 'a file of somebody')
        with patch.object(sdk.os, 'uname', return_value=type('Uname', (), {'machine': 'aarch64'})):
            sdk.libraries_of_arm(self.dir / 'flutter')
        self.assertEqual((engine / 'linux-x64/libpath_ops.so').read_text(), 'a file of somebody')

    def test_the_other_releases_are_named_after_a_download(self):
        for version in ('3.24.5', '3.9.1', '3.27.4'):
            self.file('cache/%s/bin/cache/one' % version, b'x' * 60_000_000 if version == '3.24.5' else b'')
        (self.dir / 'cache/3.19.6').mkdir()
        with patch.object(sdk, 'say') as said:
            sdk.others(self.dir / 'cache', '3.27.4')
        self.assertIn('3.9.1 (0.0 GB), 3.24.5 (0.1 GB)', said.call_args[0][0])
        self.assertNotIn('3.27.4', said.call_args[0][0])


MAC = """import 'dart:async';
import 'package:meta/meta.dart';
import '../base/file_system.dart';
import 'code_signing.dart';

Future<XcodeBuildResult> buildXcodeProject({
  required BuildableIOSApp app,
}) async {
  if (!upgradePbxProjWithFlutterAssets(app.project, globals.logger)) { return XcodeBuildResult(success: false); }
  final migration = ProjectMigration(<ProjectMigrator>[RemoveFrameworkLinkAndEmbeddingMigration(app.project, globals.logger, !await globals.isRunningOnBot)]);
  await migration.run();

  if (!_checkXcodeVersion()) {
    return XcodeBuildResult(success: false);
  }
}
"""


class FluttersTool(Flutter):
    def sdk(self, mac=MAC, build='Version? build, '):
        root = self.dir / 'flutter'
        self.file(root / 'packages/flutter_tools/lib/src/ios/mac.dart', mac)
        self.file(root / 'packages/flutter_tools/lib/src/ios/xcodeproj.dart', 'factory XcodeProjectInterpreter.test({\n  %sVersion? version,\n})' % build)
        return root

    def test_the_changes_to_a_project_come_from_the_release_itself(self):
        source = sdk.tool_source(self.sdk())
        self.assertNotIn('// FLB:', source)
        for text in ("import 'package:flutter_tools/src/base/file_system.dart';", "import 'package:flutter_tools/src/ios/code_signing.dart';", 'await migration.run();', 'app.project, globals.logger, false)', '      build: build,\n'):
            self.assertIn(text, source)
        for text in ('isRunningOnBot', '_checkXcodeVersion'):
            self.assertNotIn(text, source)

    def test_a_flavor_goes_into_the_releases_own_debug_build(self):
        root = self.sdk()
        self.assertIn('flbDebug = BuildInfo.debug;', sdk.tool_source(root))
        for text, words in (("  static const BuildInfo debug = BuildInfo(BuildMode.debug, null, treeShakeIcons: false);", ' treeShakeIcons: false'),
                            ("  static const debug = BuildInfo(\n    BuildMode.debug,\n    null,\n    packageConfigPath: 'x.json',\n  );", "\n    packageConfigPath: 'x.json',\n  ")):
            self.file(root / 'packages/flutter_tools/lib/src/build_info.dart', 'class BuildInfo {\n%s\n}\n' % text)
            self.assertIn("flbDebug = BuildInfo(\n  BuildMode.debug,\n  io.Platform.environment['FLB_FLAVOR'],%s);" % words, sdk.tool_source(root))

    def test_a_release_that_asks_for_no_build_of_xcode(self):
        self.assertNotIn('build: build,', sdk.tool_source(self.sdk(build='')))

    def test_a_release_of_another_form(self):
        for text in (MAC.replace('_checkXcodeVersion', '_checkVersion'), MAC.replace('ProjectMigration(', 'Migrate('), ''):
            with self.assertRaisesRegex(listen.Fail, 'mac.dart has another form'):
                sdk.tool_source(self.sdk(text))

    def test_it_is_compiled_once_as_the_release_does_it(self):
        root, commands = self.sdk(), []

        def run(command, log, **_):
            commands.append(' '.join(map(str, command)))
            Path(next(str(word) for word in command if str(word).endswith('tool.dill')).removeprefix('--snapshot=')).write_text('made')
        for dart, new in (('3.0.6', True), ('2.18.6', False)):
            self.file(root / 'bin/cache/dart-sdk/version', dart + '\n')
            self.file(root / 'bin/cache/flutter_tools.stamp', dart)
            with self.subTest(dart), patch.object(sdk, 'run', run):
                [_, made] = [sdk.tool(self.dir, root, {}, self.dir / 'log') for _ in range(2)][0]
                self.assertEqual(made.read_text(), 'made')
            self.assertEqual(('compile kernel' in commands[-1], '--no-sound-null-safety' in commands[-1]), (new, not new))
        self.assertEqual(len(commands), 2)
        self.assertNotRegex((ROOT / 'swb/flutter/tool.dart').read_text(), r'\bsuper\.\w+[,}]', 'the Dart of 2.8 to 3.0 has no super parameters')


SCHEME = """<?xml version="1.0" encoding="UTF-8"?>
<Scheme><BuildAction><PreActions><ExecutionAction><ActionContent scriptText="/bin/sh &quot;$FLUTTER_ROOT/packages/flutter_tools/bin/xcode_backend.sh&quot; prepare&#10;"/>
</ExecutionAction></PreActions></BuildAction></Scheme>
"""
PBX = """// !$*UTF8*$!
{ archiveVersion = 1; objectVersion = 56; objects = {
  ROOT = {isa = PBXProject; mainGroup = MAIN; targets = (T); buildConfigurationList = PCL; };
  MAIN = {isa = PBXGroup; children = (); sourceTree = "<group>"; };
  T = {isa = PBXNativeTarget; name = Runner; productType = "com.apple.product-type.application"; buildConfigurationList = TCL; };
  PCL = {isa = XCConfigurationList; buildConfigurations = (PD); };
  PD = {isa = XCBuildConfiguration; name = Debug; buildSettings = { %s }; };
  TCL = {isa = XCConfigurationList; buildConfigurations = (TD); };
  TD = {isa = XCBuildConfiguration; name = Debug; buildSettings = { %s }; };
}; rootObject = ROOT; }
"""


class BeforeTheBuild(Flutter):
    def app(self, entry=None, project='', target='', **files):
        """An App whose Flutter is a folder with the two templates for a Podfile. Nothing of it runs."""
        root = self.project(**files)
        self.file(root / 'ios/Runner.xcodeproj/project.pbxproj', PBX % (project, target))
        made = app.App(root, self.dir / 'work', self.dir / 'cache', '3.24.5', entry)
        (self.dir / 'work').mkdir(exist_ok=True)
        made.sdk = sdk.Sdk(self.dir / 'flutter', '3.24.5', ENGINE)
        self.templates = self.dir / 'flutter/packages/flutter_tools/templates/cocoapods'
        self.file(self.templates / 'Podfile-ios-swift', 'use_frameworks!\n')
        self.file(self.templates / 'Podfile-ios-objc', '# none\n')
        return made

    def test_a_flavor(self):
        """Flutter names it by the scheme of Xcode"""
        one = self.app(entry='lib/main_dev.dart', **{'ios/Flutter/Generated.xcconfig': 'FLUTTER_ROOT=/a\n', 'ios/Runner.xcodeproj/xcshareddata/xcschemes/dev.xcscheme': '', 'ios/Runner.xcodeproj/xcshareddata/xcschemes/prod.xcscheme': ''})
        self.assertEqual([app.App(one.root, one.work, one.cache, '3.24.5', None, 'Debug', name).flavor for name in (None, 'Runner', 'dev')], [None, None, 'dev'])
        seen = []

        def fails(what, command, log, env, cwd):
            seen.append(env.get('FLB_FLAVOR'))
            log.write_text(said)
            raise listen.Fail('it did not work.')
        for flavor, said, wanted in ((None, '#1 XcodeProjectInfo.reportFlavorNotFoundAndExit (x)', r'(?s)no scheme Runner, but dev, prod\. Each is a flavor: --flavor NAME'), ('beta', 'You must specify a --flavor option', 'no scheme beta, but dev'),
                                     ('dev', 'another reason', r'^it did not work\.$')):
            one.flavor = flavor
            with self.subTest(said), patch.object(sdk, 'call', fails), self.assertRaisesRegex(listen.Fail, wanted):
                one.update(['tool'], {'PATH': ''})
        self.assertEqual(seen, [None, 'beta', 'dev'])
        one.enter()
        self.assertEqual((one.root / 'ios/Flutter/Generated.xcconfig').read_text().splitlines()[1:],
                         ['TRACK_WIDGET_CREATION=true', 'FLAVOR=dev', 'DART_DEFINES=RkxVVFRFUl9BUFBfRkxBVk9SPWRldg==', 'FLUTTER_TARGET=lib/main_dev.dart'])

    def pub_get(self, one, does=lambda: None, env=None):
        with patch.object(sdk, 'run', lambda *_, **__: does()):
            one.pub_get(['dart', 'tool'], env or {'PATH': os.environ['PATH'] + ':/usr/sbin:/sbin'})

    def test_the_folders_that_plugins_are_copied_into(self):
        one = self.app()
        self.pub_get(one)
        self.assertEqual([path.parent.name for path in one.root.glob('build/*/SourcePackages')], ['ios'])
        (one.root / 'macos').mkdir()
        self.pub_get(one)
        self.assertEqual(sorted(path.parent.name for path in one.root.glob('build/*/SourcePackages')), ['ios', 'macos'])

    def test_a_lock_file_that_was_written_with_a_mirror_keeps_its_versions(self):
        one = self.app()
        text = 'packages:\n  path:\n    description:\n      name: path\n      sha256: "88"\n      url: "%s"\n    version: "1.8.3"\n  own:\n    description:\n      url: "https://own.example"\n'
        locked, seen = self.file(one.root / 'pubspec.lock'), []
        asks = (one.root / 'pubspec.yaml').read_text()
        for address, given, spec, want in (('https://pub.flutter-io.cn', {}, '', 'https://pub.dev'), ('https://mirrors.tuna.tsinghua.edu.cn/dart-pub/', {}, '', 'https://pub.dev'),
                                           ('https://pub.dev', {}, '', 'https://pub.dev'), ('https://other.example', {}, '', 'https://other.example'),
                                           ('https://pub.flutter-io.cn', {'PUB_HOSTED_URL': 'https://pub.flutter-io.cn'}, '', 'https://pub.flutter-io.cn'),       # the person's own word
                                           ('https://pub.flutter-io.cn', {}, '# hosted: https://pub.flutter-io.cn\n', 'https://pub.flutter-io.cn')):             # the project asks there itself
            locked.write_text(text % address)
            (one.root / 'pubspec.yaml').write_text(asks + spec)
            self.pub_get(one, lambda: seen.append(locked.read_text()), {'PATH': os.environ['PATH'] + ':/usr/sbin:/sbin', **given})
            self.assertEqual(seen.pop(), text % want, (address, given))

    def test_what_another_flutter_wrote_is_written_again(self):
        """A project that the user's own Flutter made or built a moment ago names that one, and it is newer than ours"""
        names = {'ios/Flutter/Generated.xcconfig': 'FLUTTER_ROOT=/theirs\n', 'ios/Flutter/flutter_export_environment.sh': '#!/bin/sh\n'}
        one, ours = self.app(**names), 'FLUTTER_ROOT=%s\n' % (self.dir / 'flutter')
        listed = self.file(one.root / '.dart_tool/package_config.json', json.dumps({'packages': [{'name': 'flutter', 'rootUri': 'file:///theirs/packages/flutter'}]}))
        settings, script = (one.root / name for name in names)
        os.utime(script, (1000, 1000))

        def writes():
            self.assertFalse(settings.exists() or listed.exists())
            settings.write_text(ours)
            script.write_text('#!/bin/sh\n')
            listed.write_text(json.dumps({'packages': [{'name': 'flutter', 'rootUri': (self.dir / 'flutter/packages/flutter').as_uri()}]}))
        self.pub_get(one, writes)
        self.assertEqual((settings.read_text(), script.stat().st_mtime), (ours, 1000), 'the same words keep their time')

        line = 'EXCLUDED_ARCHS[sdk=iphonesimulator*]=i386%s\nEXCLUDED_ARCHS[sdk=iphoneos*]=armv7\n'
        self.pub_get(one, lambda: (settings.write_text(ours + line % ' arm64'), script.write_text('export "%s"\n' % (line % ' arm64').splitlines()[0])))
        self.assertEqual((settings.read_text(), script.read_text()), (ours + line % '', 'export "EXCLUDED_ARCHS[sdk=iphonesimulator*]=i386"\n'))
        os.utime(settings, (1000, 1000))
        self.pub_get(one, lambda: settings.write_text(ours + line % ' arm64'))
        self.assertEqual(settings.stat().st_mtime, 1000, 'the same once more')
        settings.write_text(ours)

        def fails():
            self.assertTrue(listed.exists(), 'the packages of our own stay')
            raise listen.Fail('the build failed.')
        with self.assertRaises(listen.Fail):
            self.pub_get(one, fails)
        self.assertEqual(settings.read_text(), ours)
        listed.write_text('no list')
        self.pub_get(one)
        self.assertFalse(listed.exists())
        with self.assertRaisesRegex(listen.Fail, 'names another Flutter, /theirs, after'):
            self.pub_get(one, lambda: settings.write_text('FLUTTER_ROOT=/theirs\n'))

    def test_the_packages_of_a_project_above_stay(self):
        """The example of a package is a project of its own. A member of a pub workspace has its list above."""
        one, theirs = self.app(), json.dumps({'packages': [{'name': 'flutter', 'rootUri': 'file:///theirs/packages/flutter'}]})
        above, text = self.file(self.dir / '.dart_tool/package_config.json', theirs), (one.root / 'pubspec.yaml').read_text()
        self.pub_get(one)
        self.assertEqual(above.read_text(), theirs)
        (one.root / 'pubspec.yaml').write_text(text + 'resolution: workspace\n')
        self.pub_get(one)
        self.assertFalse(above.exists())

    def test_no_sysctl(self):
        with self.assertRaisesRegex(listen.Fail, 'apt-get install procps'):
            self.pub_get(self.app(), lambda: self.fail('it ran'), {'PATH': str(self.dir)})

    def test_a_package_that_the_project_makes_itself(self):
        one = self.app()

        def fails():
            one.log.write_text('Because app depends on api from path which doesn\'t exist (could not find package api at "%s"), version solving failed.' % place)
            raise listen.Fail('the build failed.')
        self.file('app/README.md', 'First dart tool/make.dart, which writes made/api.\nPut api-kit beside this folder.\n')
        for place, wanted in (('made/api', r'made/api is not in the project\. These places in the project speak of it: README\.md:1\. '),
                              ('../api', r'The package api has to lie in \S+/api, outside of this repository\. .* first\. No page'), ('../api-kit', r'The package api has to lie in .* speak of it: README\.md:2')):
            with self.assertRaisesRegex(listen.Fail, r'(?s)`flutter pub get` did not work.*\n' + wanted):
                self.pub_get(one, fails)

    def test_a_package_that_is_not_there_when_pub_does_not_get_that_far(self):
        one, said = self.app(), 'Got socket error trying to find package async at https://pub.dev.'
        pubspec = one.root / 'pubspec.yaml'
        text = pubspec.read_text()
        pubspec.write_text(text + '\ndependencies:\n  far:\n    git:\n      url: https://example.com/far\n      path: packages/far\n  here:\n    path: made/here\n')
        self.file('app/made/here/pubspec.yaml')
        self.assertNotIn(' far ', one.why_no_packages(said) or '')
        pubspec.write_text(pubspec.read_text() + '  board_kit:   # ours\n    path: ../board-kit\n')
        self.assertRegex(one.why_no_packages(said), r'^The package board_kit has to lie in \S+/board-kit, outside of this repository\. ')

    def test_a_package_that_needs_a_newer_dart(self):
        one = self.app()
        one.version = '3.22.2'
        said = 'Resolving dependencies...\nThe current Dart SDK version is 3.4.3.\n\nBecause app depends on links from path which requires SDK version %s, version solving failed.\n'
        self.assertEqual(one.why_no_packages(said % '^3.5.0'), 'Flutter 3.22.2 has Dart 3.4.3, and a package of the project needs 3.5.0. --flutter 3.24.0 takes the first release that has it')
        self.assertIn('--flutter 3.24.0 ', one.why_no_packages(said % '>=3.5.0 <4.0.0'))
        self.assertIsNone(one.why_no_packages(said % '^99.0.0'))
        self.assertRegex(one.why_no_packages('Got socket error trying to find package async at https://pub.dev.'), r'^This machine did not find pub\.dev on the network\. If it has no network, the first build has to run where there is one\. ')
        self.assertIsNone(one.why_no_packages('Because app depends on x any which doesn\'t exist, version solving failed.'))

    def test_dart_code_that_does_not_compile(self):
        one = self.app()
        said = "error: Run Script failed:\n  lib/main.dart:9:8: Error: Error when reading 'lib/%s': No such file or directory\n"
        self.assertRegex(one.after(said % 'firebase_options.dart', said % 'firebase_options.dart'), r'^lib/firebase_options\.dart belongs to a Firebase project.*`flutterfire configure`')
        self.file('app/README.md', 'Put your keys into secret.dart\n')
        self.assertRegex(one.after(said % 'secret.dart', said % 'secret.dart'), r'^lib/secret\.dart is not in the project\. .*: README\.md:1\.')
        self.file('app/.env.example')
        asset = "error: Run Script failed:\n  No file or variants found for asset: %s.\n  Target debug_ios_bundle_flutter_assets failed"
        self.assertRegex(one.after(asset % '.env', ''), r'^\.env is not in the project\. Beside it lies \.env\.example, ')
        self.assertRegex(one.after(asset % 'art/', ''), r'^art is not in the project\. ')
        own = "error: Run custom shell script 'Run Script': lib/a.dart:57:51: Error: The method 'RaisedButton' isn't defined for the class '_A'."
        for said in own, "error: Run Script failed:\n  lib/main.dart:9:3: Error: Method not found: 'x'.\n    x()\n":      # in the project file, in a script of its own
            self.assertRegex(one.after(said, said), r"^The errors stand in the app's own Dart code, and Flutter \S+ refuses it on a Mac too")
        for other in ('error: something else', '../cache/x/lib/a.dart:1:2: Error: no such type'):
            self.assertIsNone(one.after(other, other), other)

    def test_a_podfile_that_leaves_the_plug_ins_out(self):
        one = self.app()
        said = "/r/app/ios/Runner/GeneratedPluginRegistrant.m:12:9: error: module 'emoji_picker' not found"
        podfile = self.file('app/ios/Podfile', "target 'Runner' do\n  use_frameworks!\nend\n")
        self.assertRegex(one.after(said, said), r"^\S+/app/ios/Podfile does not install Flutter's plug-ins, so Xcode stops here too\. If nothing in it is yours, delete it: the next build writes Flutter's own\. ")
        podfile.write_text("target 'Runner' do\n  flutter_install_all_ios_pods __dir__\nend\n")
        self.assertIsNone(one.after(said, said))

    def test_an_app_in_swift_gets_the_podfile_of_a_mac(self):
        swift = 'SWIFT_VERSION = 5.0;'

        def after(writes='# none\n', before=None, **settings):
            one = self.app(**settings)
            podfile = one.ios / 'Podfile'
            podfile.unlink(missing_ok=True)
            if before is not None:
                podfile.write_text(before)
            self.pub_get(one, lambda: before is None and writes is not None and podfile.write_text(writes))
            return podfile.read_text() if podfile.exists() else None
        self.assertEqual(after(target=swift), 'use_frameworks!\n')
        self.assertEqual(after(project=swift), 'use_frameworks!\n')
        self.assertEqual(after(), '# none\n', 'an app in Objective-C')
        self.assertEqual(after(target=swift, before='# none\n'), '# none\n', "the project's own")
        self.assertEqual(after(target=swift, writes='# newer\n'), '# newer\n')
        self.assertIsNone(after(target=swift, writes=None))

    def test_the_settings_of_the_pods(self):
        """Flutter's own tool writes this line, but with plugins that are all Swift packages only in the build after the one that installed the pods"""
        line = '#include? "Pods/Target Support Files/Pods-Runner/Pods-Runner.%s.xcconfig"\n'
        one = self.app(**{'ios/Podfile': "target 'Runner'\n", 'ios/Flutter/Debug.xcconfig': '#include "Generated.xcconfig"\n', 'ios/Flutter/Release.xcconfig': '#include "Pods/Target Support Files/Pods-Runner/x"\n'})
        settings, old = one.ios / 'Flutter/Debug.xcconfig', one.ios / 'old'
        settings.chmod(0o664)
        os.link(settings, old)
        self.pub_get(one)
        self.pub_get(one)
        self.assertEqual(settings.read_text(), line % 'debug' + '#include "Generated.xcconfig"\n')
        self.assertEqual((old.read_text(), settings.stat().st_mode & 0o777), ('#include "Generated.xcconfig"\n', 0o664), 'it is made beside and never lies there by half')
        self.assertEqual(list(settings.parent.glob('.*')), [])
        self.assertEqual((one.ios / 'Flutter/Release.xcconfig').read_text(), '#include "Pods/Target Support Files/Pods-Runner/x"\n')
        (one.ios / 'Podfile').unlink()
        (one.ios / 'Flutter/Debug.xcconfig').write_text('A = 1\n')
        self.pub_get(one)
        self.assertEqual((one.ios / 'Flutter/Debug.xcconfig').read_text(), 'A = 1\n', 'a project without pods')

    def test_the_file_that_the_app_begins_with(self):
        for entry in (None, 'lib/main_dev.dart'):
            for track in ('', 'TRACK_WIDGET_CREATION=false\n', 'TRACK_WIDGET_CREATION=true\n'):          # releases before 3.0 write `false` there
                one = self.app(entry, **{'ios/Flutter/Generated.xcconfig': 'FLUTTER_ROOT=/f\nFLUTTER_TARGET=lib/main.dart\n' + track, 'ios/Flutter/flutter_export_environment.sh': '#!/bin/sh\n'})
                settings, script = one.ios / 'Flutter/Generated.xcconfig', one.ios / 'Flutter/flutter_export_environment.sh'
                os.utime(settings, (1000, 1000))
                one.enter()
                self.assertEqual(sorted(settings.read_text().splitlines()), ['FLUTTER_ROOT=/f', 'FLUTTER_TARGET=%s' % (entry or 'lib/main.dart'), 'TRACK_WIDGET_CREATION=true'])
                self.assertEqual(settings.stat().st_mtime == 1000, not entry and 'true' in track, 'nothing to change')
                self.assertEqual(script.read_text().splitlines(), ['#!/bin/sh', 'export "TRACK_WIDGET_CREATION=true"'] + ['export "FLUTTER_TARGET=%s"' % entry] * bool(entry))
        script.unlink()
        one.enter()
        self.assertFalse(script.exists())

    def test_a_first_file_that_is_not_there(self):
        """`flutter run` stops at that too; a project whose own settings name the file is built by Xcode all the same"""
        def says(entry=None, settings='', **files):
            one = self.app(entry, project=settings, **files)
            for name in ('main_dev.dart', 'app/main_live.dart', 'main_menu.dart'):
                self.file(one.root / 'lib' / name, 'void main() {}' if name != 'main_menu.dart' else 'class Menu {}')
            try:
                one.made_by_generators()
            except listen.Fail as told:
                return str(told).partition(' names the Dart file that the app begins with')[0::2]
        root = self.app().root
        self.assertEqual(says(), ('There is no lib/main.dart in %s. --entry FILE' % root, ': lib/app/main_live.dart, lib/main_dev.dart'))
        self.assertEqual(says('lib/other.dart', 'FLUTTER_TARGET = "lib/main_dev.dart";')[0], 'There is no lib/other.dart in %s. --entry FILE' % root)
        self.assertIsNone(says('lib/main_dev.dart'))
        self.assertIsNone(says(settings='FLUTTER_TARGET = "lib/main_dev.dart";'))
        self.assertTrue(says(**{'ios/Flutter/Generated.xcconfig': 'FLUTTER_TARGET=lib/main.dart'}))
        self.assertIsNone(says(**{'ios/Flutter/Debug-dev.xcconfig': 'FLUTTER_TARGET=lib/main_dev.dart'}))

    def test_the_oldest_ios_of_the_app_is_that_of_the_plugins(self):
        manifest = 'ios/Flutter/ephemeral/Packages/FlutterGeneratedPluginSwiftPackage/Package.swift'
        for its_own, want in (('15.0', '16.0'), ('16.0', '16.0'), ('17.0', '17.0'), ('9.0', '16.0')):
            one = self.app(project='IPHONEOS_DEPLOYMENT_TARGET = 16.0;', **{manifest: 'platforms: [ .iOS("%s") ]' % its_own})
            one.raise_the_packages()
            self.assertEqual((one.root / manifest).read_text(), 'platforms: [ .iOS("%s") ]' % want)

    def test_the_script_before_the_build(self):
        one, scheme = self.app(**{'ios/Flutter/Generated.xcconfig': '// made\nFLUTTER_ROOT=/f\nEXCLUDED[sdk=x]=1\n'}), 'ios/Runner.xcodeproj/xcshareddata/xcschemes/Runner.xcscheme'
        for text, runs in ((None, 0), (SCHEME.replace(' prepare', ' build'), 0), ('<Scheme', 0), (SCHEME, 1)):
            if text:
                self.file(one.root / scheme, text)
            with patch.object(sdk, 'run') as run:
                one.before_the_build(self.dir / 'products', {'PATH': '/bin'})
            self.assertEqual(run.call_count, runs, text)
        env = run.call_args[1]['env']
        self.assertEqual((env['FLUTTER_ROOT'], env['BUILT_PRODUCTS_DIR'], env['ACTION']), ('/f', str(self.dir / 'products'), 'build'))
        self.assertFalse([name for name in env if '[' in name])

    def test_when_pods_are_installed_again(self):
        one = self.app()
        own, theirs = one.root / 'plugins/mine', self.dir / '.pub-cache/hosted/theirs'
        for folder in (own, theirs):
            self.file(folder / 'ios/x.podspec', 'one')
        self.file(one.root / '.flutter-plugins-dependencies', json.dumps({'plugins': {'ios': [{'name': 'mine', 'path': str(own)}, {'name': 'theirs', 'path': str(theirs)}]}}))
        seen = [one.plugins().read_text()]
        for path, text, other in ((theirs / 'ios/more.swift', '', False), (own / 'ios/build/x.o', '', False), (own / 'ios/a.swift', '', True), (own / 'ios/a.swift', 'changed', False), (own / 'ios/x.podspec', 'two', True)):
            self.file(path, text)
            seen.append(one.plugins().read_text())
            self.assertEqual(seen[-1] != seen[-2], other, path)


class Building(Flutter):
    """flb with a Flutter that is not there"""
    def project_of(self, root, **options):
        with patch.dict(os.environ, FLB_CACHE=str(self.dir / 'cache')):
            words = dict(target=None, config='Debug', jobs=1, flutter=None, entry=None, ios=None)
            return flb.Project(root, unittest.mock.Mock(**dict(words, **options)))

    def test_only_debug(self):
        with self.assertRaisesRegex(flb.Fail, 'only Debug apps for the simulator, on a Mac too'), patch.object(releases, 'choose', side_effect=AssertionError('too late')):
            self.project_of(self.project(), config='Release').flutter()

    def test_the_release_and_how_it_was_found_are_said_first_and_with_an_error(self):
        root = self.project()
        for option, want in ((None, r'^fetching Flutter .*\nThis was Flutter 3\.22\.3: this is a GUESS.*fvmrc.*$'), ('3.24.5', r'^fetching Flutter .*\nThis was Flutter 3\.24\.5: asked for\. --flutter X\.Y\.Z takes another one$')):
            said = io.StringIO()
            with patch.object(sdk, 'run', side_effect=listen.Fail('the build failed.')), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), self.assertRaisesRegex(flb.Fail, want):
                self.project_of(root, flutter=option).flutter()
            self.assertRegex(said.getvalue(), r'^flb: Flutter 3\.2\d\.\d: (this is a GUESS|asked for)')

    def test_a_release_that_the_lock_names_is_no_part_of_an_error(self):
        root = self.project(**{'pubspec.lock': lock('3.24.5')})
        with patch.object(sdk, 'run', side_effect=listen.Fail('the build failed.')), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(flb.Fail) as told:
            self.project_of(root).flutter()
        self.assertNotIn('This was Flutter', str(told.exception))

    def test_a_podfile_with_tests_that_an_old_project_does_not_have(self):
        kit = self.dir / 'kit'
        pod = self.stand_in(kit / 'bin/pod', "import os\nif not os.environ.get('FL_PODS_WITHOUT'):\n    print('[!] Unable to find a target named `RunnerTests` in project `Runner.xcodeproj`, did find `Runner`.')\n    sys.exit(1)")
        project, said = self.project_of(self.project()), io.StringIO()
        project.work.mkdir(parents=True)
        with patch.object(flb, 'KIT', kit), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            project.pod_install(self.dir / 'app/ios')
        self.assertEqual(self.said(pod), [['install'], ['install']])
        self.assertIn('the Podfile names the target RunnerTests, which the project does not have', said.getvalue())
        self.stand_in(pod, "print('[!] Unable to find a target named `Runner` in project `App.xcodeproj`')\nsys.exit(1)")
        with patch.object(flb, 'KIT', kit), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), self.assertRaisesRegex(flb.Fail, 'the build failed'):
            project.pod_install(self.dir / 'app/ios')
        self.assertIn('Unable to find a target named `Runner`', said.getvalue())
        self.assertEqual(len(self.said(pod)), 3, 'this one is not tried without it')
        self.stand_in(pod, "print('Specs satisfying the `Cards (~> 5.0)` dependency were found, but they required a higher minimum deployment target.')\nsys.exit(1)")
        with patch.object(flb, 'KIT', kit), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), self.assertRaisesRegex(flb.Fail, r'the build failed.*\nCards needs a newer iOS'):
            project.pod_install(self.dir / 'app/ios')

    def test_hot_reload(self):
        """flb run --hot: the app starts with a port, Flutter's own tool gets the terminal and that address, and another build can begin meanwhile"""
        root, said = self.project(), io.StringIO()
        options, seen = unittest.mock.Mock(path=str(root), device='flb', hot=True, target=None, config='Debug', jobs=1, flutter='3.24.5', entry='lib/a.dart'), []

        def builds(project):
            project.lock()
            project.flutter_app = app.App(root, project.work, self.dir / 'cache', '3.24.5', 'lib/a.dart')
            project.flutter_app.sdk = sdk.Sdk(self.dir / 'flutter', '3.24.5', ENGINE)
            return self.dir / 'Runner.app'

        def phone(device, *words, **_):
            return {'ok': True, 'lines': ['flutter: The Dart VM service is listening on http://127.0.0.1:%s/Word=/' % show.call_args[0][3][0].partition('=')[2]]}

        def attaches(command, cwd, env):
            seen.append((command, cwd, env))
            fcntl.flock(open(next((self.dir / 'cache').glob('app-*/lock')), 'w'), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return unittest.mock.Mock(returncode=3)
        with patch.dict(os.environ, FLB_CACHE=str(self.dir / 'cache')), patch.object(flb.Project, 'build', builds), patch.object(flb, 'BKIT', Path(__file__)), patch.object(flb, 'readable'), \
                patch.object(flb, 'show', return_value='started') as show, patch.object(flb, 'frostline', side_effect=phone) as phone, patch.object(sdk, 'tool', return_value=['dart', 'tool']), patch.object(app, 'xcode', return_value=('27.3', '24C1')), \
                patch.object(app.subprocess, 'run', attaches), contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            os.environ.pop('CI', None)
            self.assertEqual(flb.command_run(options), 3)
            os.environ['CI'] = 'yes'
            flb.command_run(options)
        (command, folder, env), (given, variables) = seen[0], show.call_args_list[0][0][3:]
        port = given[0].partition('=')[2]
        self.assertEqual([one[0][:2] for one in phone.call_args_list], [('flb', 'logs'), ('flb', 'down')] * 2)
        self.assertEqual(given, ['--vm-service-port=' + port, '--observatory-port=' + port, '--disable-vm-service-publication', '--disable-observatory-publication'])
        self.assertEqual(variables, {'OS_ACTIVITY_MODE': 'default', 'OS_ACTIVITY_DT_MODE': 'YES'})
        self.assertEqual((command[:3], command[-2:], folder), (['dart', 'tool', 'attach'], ['--target', 'lib/a.dart'], root))
        self.assertIn('--no-dds', command)
        self.assertEqual((env['FLB_XCODE_VERSION'], env.get('CI'), seen[1][2]['CI'], env['FLB_DEBUG_URL']), ('27.3', None, 'yes', 'http://127.0.0.1:%s/Word=/' % port))
        self.assertNotIn('Word', ' '.join(command) + said.getvalue(), 'every account can read the words of a command')
        self.assertRegex((ROOT / 'swb/flutter/tool.dart').read_text(), r"environment\['FLB_DEBUG_URL'\];\n.*'--debug-url', address")
        self.assertIn('q ends the app and the phone', said.getvalue())

    def test_hot_reload_is_for_flutter(self):
        self.file('one/A.swift', '')
        with self.assertRaisesRegex(flb.Fail, '--hot is for Flutter apps$'), patch.object(flb, 'build', side_effect=AssertionError('too late')):
            flb.command_run(unittest.mock.Mock(path=str(self.dir / 'one'), hot=True))

    def test_the_app_among_several(self):
        project = self.project_of(self.project())
        for names, want in ((['Dev', 'Runner'], 'Runner'), (['One'], 'One')):
            with self.subTest(names), patch.object(flb.ours('project'), 'applications', return_value=names):
                self.assertEqual(project.application(self.dir / 'app/ios/Runner.xcodeproj'), want)


if __name__ == '__main__':
    unittest.main()
