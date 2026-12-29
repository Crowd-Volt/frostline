"""The compilers of Kotlin (swb/kotlin/native.py) and the step that links a framework and puts it into the app (framework.py). Nothing is fetched and no Kotlin runs here:
a server is a folder, and the compiler a program that writes down its words."""
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path

from support import ROOT, Case, load, unittest

sys.path.insert(0, str(ROOT / 'swb'))
from kotlin import native  # noqa: E402
from listen import Fail  # noqa: E402

framework = load('swb/kotlin/framework.py')
patch = unittest.mock.patch
ARM = 'kotlin-native-prebuilt-linux-aarch64-2.4.21'
GB = 1 << 30
SCRIPT = ROOT / 'swb/kotlin/flb.init.gradle'
COMPILER = '''
from pathlib import Path
if os.environ.get('TEST_LINK_FAILS'):
    print('warning: something')
    print(os.environ['TEST_LINK_FAILS'])
    print('\\tat org.example.ErrorPlace')
    sys.exit(1)
made = Path(sys.argv[sys.argv.index('-o') + 1] + '.framework')
made.mkdir(parents=True)
(made / made.stem).write_text(os.environ['KONAN_USE_INTERNAL_SERVER'] + ' '.join(sys.argv[1:]) + str(time.time()))
'''


def packed(top, files):
    """A .tar.gz with FILES, {path: text}, in the folder TOP"""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as archive:
        for name, text in files.items():
            one = tarfile.TarInfo('%s/%s' % (top, name))
            one.size, one.mode = len(text), 0o755
            archive.addfile(one, io.BytesIO(text.encode()))
    return out.getvalue()


class KotlinCase(Case):
    def setUp(self):
        super().setUp()
        self.server, self.asked = {}, []
        for one in (patch.dict(os.environ, FLB_CACHE=str(self.dir / 'cache')), patch.object(native.subprocess, 'run', self.run_or_fetch), patch.object(native, 'say', lambda text: None),
                    patch.object(native, 'PINS', json.loads(json.dumps(native.PINS)))):
            one.start()
            self.addCleanup(one.stop)
        os.environ.pop(native.OFFLINE, None)

    def run_or_fetch(self, command, *words, **more):
        if command[0] != 'curl':
            return self.real(command, *words, **more)
        self.assertIn('=https', command)
        self.asked.append(command[-1])
        data = self.server.get(command[-1].rpartition('/')[2])
        if data is not None:
            Path(command[command.index('-o') + 1]).write_bytes(data)
        return subprocess.CompletedProcess(command, 0 if data is not None else 22)

    real = staticmethod(subprocess.run)

    def pinned(self, section, name, url, data):
        self.server[url] = data
        native.PINS[section]['sha256'][name] = hashlib.sha256(data).hexdigest()

    def distributions(self, *versions):
        """What the server has: the arm64 build, JetBrains' own for VERSIONS, those for the Mac, and the two libraries beside them"""
        libraries = {'konan/nativelib/' + native.CALLBACKS: 'ours', 'konan/nativelib/' + native.LLVM: 'our LLVM', 'konan/nativelib/' + native.CLANG: 'our clang'}
        self.pinned('arm64', ARM + '.tar.gz', ARM + '.tar.gz', packed(ARM, {'bin/kotlinc-native': '2.4.21', 'konan/targets/linux_arm64/r': 'r', **libraries}))
        for version in versions:
            callbacks = native.OLD_CALLBACKS if native.numbers(version) < (2, 4) else native.CALLBACKS
            files = {'bin/kotlinc-native': version, 'konan/nativelib/' + callbacks: 'theirs', 'konan/nativelib/' + native.LLVM: 'their LLVM'}
            files.update({'klib/platform/%s/k' % one: 'k' for one in (native.TARGET, 'mingw_x64', 'android_x64', 'linux_x64')}, **{'klib/cache/c': 'c'})
            self.pinned('kotlin', version, 'kotlin-native-prebuilt-%s-linux-x86_64.tar.gz' % version, packed('x', files))
        for version in native.linking():
            targets = {'konan/targets/%s/native/runtime.bc' % one: one for one in (native.TARGET, 'macos_arm64')}
            targets.update({'klib/cache/%s/UIKit-cache/bin/a' % one: 'compiled' for one in (native.READY, 'ios_arm64-gSTATIC-system', 'macos_arm64-gSTATIC-system')})
            self.pinned('mac', version, 'kotlin-native-prebuilt-%s-macos-aarch64.tar.gz' % version, packed('y', targets))
        for name in native.PINS['arm64']['deps']:
            self.pinned('arm64', name + '.tar.gz', name + '.tar.gz', packed(name, {'bin/clang': name}))

    def names(self, folder):
        return sorted(str(one.relative_to(folder)) for one in Path(folder).rglob('*') if one.is_file())


class Versions(KotlinCase):
    def test_which_compiler_links(self):
        self.assertEqual(native.linking(), ['2.4.21', '2.5.0'])
        for version, wanted in (('2.1.0', '2.4.21'), ('2.2.21', '2.4.21'), ('2.4.0', '2.4.21'), ('2.4.21', '2.4.21'), ('2.5.0', '2.5.0')):
            self.assertEqual(native.linker_for(version), wanted, version)

    def test_a_version_that_cannot_be_built(self):
        for version, words in (('1.9.25', 'Kotlin 1.9.25. A Kotlin before 2.1 .* 2.1.21 is the nearest'), ('2.0.21', 'before 2.1'), ('2.6.0', 'Kotlin 2.6.0, and Kotlin up to 2.5 .* to 2.5.0'),
                               ('3.0.0', 'up to 2.5'), ('2.5.20-Beta1', 'pin_version.py 2.5.20-Beta1'), ('2.4.30', 'pin_version.py 2.4.30'), ('$kv', 'no version of Kotlin')):
            with self.subTest(version), self.assertRaisesRegex(Fail, words):
                native.linker_for(version)
        self.assertEqual(self.asked, [])

    def test_the_sums(self):
        self.assertEqual(len(set(native.PINS['kotlin']['sha256'].values())), len(native.PINS['kotlin']['sha256']))
        for section in ('arm64', 'mac', 'kotlin'):
            for name, one in native.PINS[section]['sha256'].items():
                self.assertRegex(one, '^[0-9a-f]{64}$', name)
        self.assertLessEqual({name + '.tar.gz' for name in (ARM, *native.PINS['arm64']['deps'])}, set(native.PINS['arm64']['sha256']))
        self.assertLessEqual(set(native.linking()), set(native.PINS['mac']['sha256']))

    def test_a_version_that_was_published_later(self):
        pin_version = load('swb/kotlin/pin_version.py')
        url = 'https://repo.maven.apache.org/maven2/org/jetbrains/kotlin/kotlin-native-prebuilt/2.4.30/kotlin-native-prebuilt-2.4.30-linux-x86_64.tar.gz'
        opened = lambda one: io.BytesIO(pages[one])
        pages = {url: b'an archive', url + '.sha1': hashlib.sha1(b'an archive').hexdigest().encode()}
        pins = self.file('pins.json', json.dumps(native.PINS))
        with patch.object(pin_version, 'LIST', pins):
            pin_version.add('2.4.30', opened)
            self.assertEqual(json.loads(pins.read_text())['kotlin']['sha256']['2.4.30'], hashlib.sha256(b'an archive').hexdigest())
            pages[url + '.sha1'] = b'0' * 40
            before = pins.read_text()
            with self.assertRaisesRegex(Fail, 'not what Maven Central says'):
                pin_version.add('2.4.30', opened)
            with self.assertRaisesRegex(Fail, '2.1 to 2.5'):
                pin_version.add('2.6.0', opened)
        self.assertEqual(pins.read_text(), before)


class Compilers(KotlinCase):
    def test_a_file_is_taken_only_with_its_own_sum(self):
        self.server['a.tar.gz'] = b'data'
        for url, sha, words in (('https://example.com/a.tar.gz', '0' * 64, 'another sha256 .* 3a6eb0790f39ac87.* and not 0000'), ('https://example.com/gone', '0' * 64, 'could not fetch')):
            with self.assertRaisesRegex(Fail, words):
                native.fetch(url, sha, self.dir / 'at')
            self.assertFalse((self.dir / 'at').exists())
        native.fetch('https://example.com/a.tar.gz', hashlib.sha256(b'data').hexdigest(), self.dir / 'at')
        self.assertEqual((self.dir / 'at').read_bytes(), b'data')

    def test_the_projects_own_kotlin_compiles(self):
        self.distributions('2.2.21', '2.5.0')
        with patch.object(native, 'functions', lambda data: {'Java_f': 0}):
            for version, callbacks in (('2.2.21', native.OLD_CALLBACKS), ('2.5.0', native.CALLBACKS)):
                folder = native.compiles(version)
                self.assertEqual((folder / 'bin/kotlinc-native').read_text(), version)
                # the small libraries are the arm64 build's, under the name that this version loads; its LLVM is never loaded
                self.assertEqual({one.name: one.read_text() for one in (folder / 'konan/nativelib').iterdir()}, {callbacks: 'ours', native.LLVM: 'their LLVM'})
                self.assertEqual(self.names(folder / 'klib'), ['platform/%s/k' % native.TARGET])
        self.assertEqual(native.compiles('2.4.21').name, 'arm64-2.4.21')
        asked = len(self.asked)
        native.compiles('2.2.21')
        self.assertEqual((len(self.asked), [one.name for one in native.store().rglob('fetched')]), (asked, []))

    def test_what_links_has_ios_out_of_the_distribution_for_the_mac(self):
        self.distributions('2.5.0')
        with patch.object(native, 'functions', lambda data: {}), patch.object(native, 'renamed', lambda data, same: json.dumps([data.decode(), same]).encode()):
            older, newer = native.links('2.4.21'), native.links('2.5.0')
        for folder in (older, newer):
            self.assertEqual((folder / 'konan/targets' / native.TARGET / 'native/runtime.bc').read_text(), native.TARGET)
            self.assertFalse((folder / 'konan/targets/macos_arm64').exists())
            self.assertEqual([one for one in self.names(folder / 'klib') if '/k' not in one], ['cache/ios_simulator_arm64-gSTATIC-system/UIKit-cache/bin/a'])
        name = 'Java_llvm_llvm_kniBridge%d'
        self.assertEqual({one.name: one.read_text() for one in (newer / 'konan/nativelib').iterdir()},
                         {native.CALLBACKS: 'ours', native.CLANG: 'our clang', native.LLVM: json.dumps(['our LLVM', {name % one: name % (one + 1) for one in range(1172, 1176)}])})
        # what they are copies of keeps its own: nothing is written through a hard link
        self.assertEqual((native.store() / 'compiles-2.5.0/konan/nativelib' / native.LLVM).read_text(), 'their LLVM')
        self.assertEqual((native.store() / 'arm64-2.4.21/konan/nativelib' / native.LLVM).read_text(), 'our LLVM')
        self.assertFalse((native.store() / 'arm64-2.4.21/konan/targets' / native.TARGET).exists())
        self.assertEqual((older / 'bin/kotlinc-native').stat().st_ino, (native.store() / 'arm64-2.4.21/bin/kotlinc-native').stat().st_ino)

    def test_a_disk_without_hard_links(self):
        self.distributions()
        no_links = lambda command, *words, **more: subprocess.CompletedProcess(command, 1) if command[:2] == ['cp', '-al'] else self.run_or_fetch(command, *words, **more)
        with patch.object(native.subprocess, 'run', no_links):
            folder = native.links('2.4.21')
        self.assertEqual((folder / 'bin/kotlinc-native').read_text(), '2.4.21')
        self.assertEqual((folder / 'bin/kotlinc-native').stat().st_nlink, 1)

    def test_everything_is_there_for_a_build_without_a_network(self):
        self.distributions('2.2.21')
        with patch.object(native, 'functions', lambda data: {}):
            with patch.dict(os.environ, {native.OFFLINE: '1'}), self.assertRaisesRegex(Fail, 'no network, and kotlin-native-prebuilt.* is not in .*native.py X.Y.Z'):
                native.prepare('2.2.21')
            self.assertEqual(self.asked, [])
            folder = native.prepare('2.2.21')
            asked = len(self.asked)
            with patch.dict(os.environ, {native.OFFLINE: '1'}):
                self.assertEqual(native.prepare('2.2.21'), folder)
        self.assertEqual((asked, len(self.asked)), (5, 5))
        self.assertLessEqual(set(native.PINS['arm64']['deps']), set((native.store() / 'data/dependencies/.extracted').read_text().split()))

    def test_a_folder_is_made_once_and_whole(self):
        calls = []

        def make(folder):
            calls.append(1)
            folder.mkdir(parents=True)
            for one in range(20):
                (folder / str(one)).touch()
                time.sleep(0.002)
        threads = [threading.Thread(target=native.made_once, args=(self.dir / 'one', make)) for _ in range(3)]
        for one in threads:
            one.start()
        for one in threads:
            one.join()
        self.assertEqual((len(calls), len(list((self.dir / 'one').iterdir()))), (1, 21))

        def broken(folder):
            folder.mkdir()
            (folder / 'half').touch()
            raise Fail('no more room')
        with self.assertRaisesRegex(Fail, 'no more room'):
            native.made_once(self.dir / 'two', broken)
        self.assertEqual([one.name for one in self.dir.iterdir() if 'two' in one.name], ['.two.lock'])
        for left in ('.two.part/half', 'two/half'):                     # of a build that was killed
            self.file(left)
        native.made_once(self.dir / 'two', lambda folder: self.file('.two.part/whole'))
        self.assertEqual(self.names(self.dir / 'two'), [native.DONE, 'whole'])

    def test_two_builds_write_into_the_list_of_the_compiler(self):
        self.file('list/.extracted')
        threads = [threading.Thread(target=lambda name=name: [native.extracted(self.dir / 'list', name + str(one)) for one in range(40)]) for name in 'abc']
        for one in threads:
            one.start()
        for one in threads:
            one.join()
        self.assertEqual(len(set((self.dir / 'list/.extracted').read_text().split())), 120)

    @unittest.skipUnless(shutil.which('cc'), 'no C compiler on this machine')
    def test_functions_under_other_names(self):
        def library(name, text):
            self.real(['cc', '-shared', '-fPIC', '-o', str(self.dir / name), str(self.file(name + '.c', text))], check=True)
            return self.dir / name
        five = library('five.so', ''.join('int f%d(void) { return %d; }\n' % (one, one) for one in range(1, 6)))
        # f2 is gone in the newer one: what is called f2 there was f3, and so on
        self.file('made.so', native.renamed(five.read_bytes(), {'f2': 'f3', 'f3': 'f4', 'f4': 'f5'}))
        made = ctypes.CDLL(str(self.dir / 'made.so'))
        self.assertEqual([getattr(made, 'f%d' % one)() for one in range(1, 6)], [1, 3, 4, 5, 5])
        with self.assertRaisesRegex(Fail, 'has no f9'):
            native.renamed(five.read_bytes(), {'f1': 'f9'})
        with self.assertRaisesRegex(Fail, 'no 64-bit ELF'):
            native.renamed(b'\xcf\xfa\xed\xfe', {})
        # a library takes the place of another only with all that Java can ask of that one
        both, less = library('both.so', 'int Java_a(void) { return 1; } int Java_b(void) { return 2; } int own(void) { return 3; }'), library('less.so', 'int Java_a(void) { return 1; }')
        before = both.read_bytes()
        with self.assertRaisesRegex(Fail, 'less.so of the arm64 build has no Java_b'):
            native.stand_in(less, both)
        self.assertEqual(both.read_bytes(), before)
        other = self.dir / 'other'
        os.link(less, other)
        native.stand_in(both, less)
        self.assertEqual((less.read_bytes() == before, other.read_bytes() == before), (True, False))


class Linked(KotlinCase):
    """framework.py over a module whose klibs are there, with a compiler that writes its words into the framework"""
    def setUp(self):
        super().setUp()
        kit = self.dir / 'kit'
        for name in ('swb/bin/ld64', 'swb/bin/libtool', 'swb/bin/codesign'):
            self.stand_in(kit / name)
        self.file('kit/sdk/default/libclang_rt.iossim.a')
        self.file('kit/VERSION', 'one')
        self.compiler = self.stand_in(self.dir / 'cache/kotlin/links-2.4.21/bin/kotlinc-native', 'import os, time' + COMPILER)
        self.file(self.compiler.parents[1] / native.DONE)
        for name in native.PINS['arm64']['deps']:
            self.file('cache/kotlin/data/dependencies/%s/%s' % (name, native.DONE))
        self.build, self.products = self.dir / 'shared/build', self.dir / 'Products'
        self.own, self.other = self.file('own.klib/default/linkdata/a', 'own').parents[2], self.file('other.klib', 'other')
        self.one = {'version': '2.2.21', 'project': ':shared', 'build': str(self.build), 'name': 'Shared', 'static': False, 'arguments': [], 'linker': [], 'options': {}, 'bundles': False,
                    'lost': [], 'place': None, 'linked': True, 'heap': GB // 2, 'jvm': None, 'kept': None, 'own': str(self.own), 'exports': [], 'resources': None,
                    'libraries': ['/k/klib/platform/ios_simulator_arm64/UIKit', str(self.other), '/k/klib/common/stdlib', '/g/annotations.jar']}
        self.env = {'PLATFORM_NAME': 'iphonesimulator', 'CONFIGURATION': 'Debug', 'SDK_NAME': 'iphonesimulator27.3', 'SDKROOT': str(self.sdk('iPhoneSimulator.sdk')), 'PATH': os.environ['PATH'],
                    'TARGET_BUILD_DIR': str(self.products), 'BUILT_PRODUCTS_DIR': str(self.products), 'CONTENTS_FOLDER_PATH': 'App.app', 'FRAMEWORKS_FOLDER_PATH': 'App.app/Frameworks',
                    'EXPANDED_CODE_SIGN_IDENTITY': '-'}
        self.out = self.build / 'xcode-frameworks/Debug/iphonesimulator27.3'
        for one in (patch.object(native, 'KIT', kit), patch.object(framework, 'say', lambda text: self.told.append(text))):
            one.start()
            self.addCleanup(one.stop)

    def step(self, env=(), **more):
        """What the phase does; returns how often the compiler ran for it"""
        before, self.told = len(self.said(self.compiler)), []
        framework.main(self.file('said.json', json.dumps({**self.one, **more})), {**self.env, **dict(env)})
        return len(self.said(self.compiler)) - before

    def in_the_app(self):
        return (self.products / 'App.app/Frameworks/Shared.framework/Shared').read_bytes()

    def test_the_command(self):
        self.step(exports=[str(self.other)], linker=['-lsqlite3'], options={'bundleId': 'dev.example.shared'}, arguments=['-Xsome'])
        folder, toolchain, system = native.apple(Path(self.env['SDKROOT']))
        llvm, ffi = native.PINS['arm64']['deps']
        properties = {'llvmHome.macos_arm64': llvm, 'libffiDir.macos_arm64': ffi, 'dependencies.macos_arm64': llvm + ' ' + ffi, 'dependencies.macos_arm64-ios_simulator_arm64': '',
                      'targetToolchain.macos_arm64-ios_simulator_arm64': toolchain, 'additionalToolsDir.macos_arm64': toolchain, 'targetSysRoot.ios_simulator_arm64': system,
                      'predefinedLlvmDistributions': llvm, 'predefinedLibffiVersions': ffi}
        command = ['-Dos.name=Mac OS X', '-Dos.arch=arm64', '-Djdk.util.jar.enableMultiRelease=false', '-Xoverride-konan-properties=' + ';'.join('%s=%s' % one for one in properties.items()),
                   '-Xkonan-data-dir=' + str(folder.parent), '-Xadd-light-debug=disable', '-produce', 'framework', '-target', 'ios_simulator_arm64', '-module-name', 'Shared',
                   '-o', str(self.out / 'Shared'), '-library', str(self.own), '-library', str(self.other), '-Xinclude=' + str(self.own), '-Xexport-library=' + str(self.other), '-Xsome',
                   '-linker-option', '-lsqlite3', '-Xbinary=bundleId=dev.example.shared']
        self.assertEqual(self.said(self.compiler), [command])
        self.assertEqual((os.readlink(folder / toolchain / 'usr/bin/ld'), os.readlink(folder / system)), (str(self.dir / 'kit/swb/bin/ld64'), str(Path(self.env['SDKROOT']).resolve())))
        self.assertTrue((folder / toolchain / 'usr/lib/clang/flb/lib/darwin/libclang_rt.iossim.a').is_file())
        self.assertLessEqual({toolchain, system}, set((folder / '.extracted').read_text().split()))
        self.assertTrue(self.in_the_app().startswith(b'1'))             # KONAN_USE_INTERNAL_SERVER
        self.assertNotEqual(native.apple(self.sdk('Another.sdk'))[1:], (toolchain, system))
        self.assertEqual(native.apple(Path(self.env['SDKROOT']))[1:], (toolchain, system))

    def test_a_newer_kotlin_links_with_its_own_words(self):
        with patch.object(native, 'links', lambda version: Path('/links-' + version)):
            command = native.command('2.5.0', 'Shared', True, [], self.out, Path(self.env['SDKROOT']), False)
        self.assertEqual((command[0], command[-2:]), ('/links-2.5.0/bin/kotlinc-native', ['-Xbinary=runLLVMPassesInCompiler=true', '-Xstatic-framework']))

    def test_it_is_in_the_app_and_signed(self):
        words = self.file('resources/composeResources/strings.xml', 'words')
        self.assertEqual(self.step(resources=str(words.parents[1])), 1)
        app = self.products / 'App.app'
        self.assertEqual(self.names(app), ['Frameworks/Shared.framework/Shared', 'compose-resources/composeResources/strings.xml'])
        self.assertEqual(self.said(self.dir / 'kit/swb/bin/codesign'), [['--force', '--sign', '-', '--preserve-metadata=identifier,entitlements', str(app / 'Frameworks/Shared.framework')]])
        # a newer project finds the framework beside the products, by a link that Kotlin's plugin makes
        self.assertEqual((self.products / 'Shared.framework').resolve(), (self.out / 'Shared.framework').resolve())
        shutil.rmtree(app)
        self.assertEqual((self.step(resources=str(words.parents[1])), self.told), (0, ['Shared.framework is up to date']))
        self.assertTrue(self.in_the_app())
        words.unlink()                                                  # what is gone in the project goes in the app
        self.file('resources/composeResources/other.xml')
        self.step(resources=str(words.parents[1]))
        self.assertEqual(self.names(app / 'compose-resources'), ['composeResources/other.xml'])

    def test_without_the_link_and_without_a_signature(self):
        self.step({'CODE_SIGNING_ALLOWED': 'NO'}, linked=False)
        self.assertFalse((self.products / 'Shared.framework').exists())
        self.assertEqual(self.said(self.dir / 'kit/swb/bin/codesign'), [])

    def test_a_static_framework_is_in_the_program_and_not_in_the_app(self):
        self.step()
        self.step(static=True)
        self.assertEqual(self.said(self.compiler)[-1][-1], '-Xstatic-framework')
        shutil.rmtree(self.products)
        self.step(static=True)
        self.assertFalse((self.products / 'App.app').exists())

    def test_it_is_linked_again_when_and_only_when_it_is_another_one(self):
        self.assertEqual((self.step(), self.step()), (1, 0))
        first = self.in_the_app()
        old = self.other.stat()
        os.utime(self.other)                                            # Gradle wrote the same klib once more
        self.assertEqual(self.step(), 0)
        self.other.write_text('OTHER')                                  # another content with the length and the time of the old one, as out of a cache of Gradle's
        os.utime(self.other, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.step(), 1)
        self.assertNotEqual(self.in_the_app(), first)
        self.file('own.klib/default/linkdata/b')
        self.assertEqual((self.step(), self.step()), (1, 0))
        (self.own / 'default/linkdata/b').unlink()
        self.assertEqual(self.step(), 1)
        for more in ({'static': True}, {'options': {'bundleId': 'x'}}, {'bundles': True}, {'linker': ['-lz']}, {'arguments': ['-Xa']}, {'exports': [str(self.other)]}):
            with self.subTest(more):
                self.assertEqual((self.step(**more), self.step(**more)), (1, 0))
        self.file('kit/VERSION', 'another kit')
        self.assertEqual((self.step(exports=[str(self.other)]), self.step(exports=[str(self.other)])), (1, 0))
        settings = Path(self.env['SDKROOT']) / 'SDKSettings.json'
        settings.write_text(settings.read_text().replace('27.3', '27.4'))
        self.assertEqual(self.step(exports=[str(self.other)]), 1)

    def test_a_framework_that_somebody_changed_is_linked_again(self):
        self.step()
        (self.out / 'Shared.framework/Shared').write_text('half')
        self.assertEqual(self.step(), 1)
        self.assertNotEqual(self.in_the_app(), b'half')

    def test_a_compiler_that_makes_nothing_and_says_nothing(self):
        with self.assertRaisesRegex(Fail, 'could not link Shared.framework: it ended without a reason'):
            self.kept('sys.exit(0)')
        self.assertEqual(self.ways, [True, False])

    def test_a_link_that_failed_leaves_nothing(self):
        self.step()
        self.other.write_text('new')
        with self.assertRaises(Fail) as caught:
            self.step({'TEST_LINK_FAILS': 'error: /t/ld invocation reported errors\nld64.lld: error: undefined symbol: _foo\nld64.lld: error: undefined symbol: _bar'})
        text = str(caught.exception)
        self.assertEqual(text, 'Kotlin/Native could not link Shared.framework: ld64.lld: undefined symbol: _foo (all it said: %s)\nerror: /t/ld invocation reported errors\nld64.lld: error: undefined symbol: _bar' % (self.out / 'kotlinc.log'))
        self.assertNotIn('ErrorPlace', text)
        self.assertFalse((self.out / 'Shared.framework').exists())
        self.other.write_text('other')                                  # back to what was linked last
        self.assertEqual(self.step(), 1)
        self.other.write_text('new')
        with self.assertRaisesRegex(Fail, r'too little memory: a larger -Xmx in org.gradle.jvmargs'):
            self.step({'TEST_LINK_FAILS': 'java.lang.OutOfMemoryError: Java heap space'})

    def kept(self, compiler='', **more):
        """step() for a project whose library lies where Gradle keeps what it fetched; COMPILER is what the compiler does first. Returns, for each time it ran, whether it was with the kept libraries."""
        gradle = self.dir / 'gradle/files-2.1'
        library = self.file(gradle / 'org.example/one/1.0/ab12/one.klib', 'one')
        self.stand_in(self.compiler, 'import os, time\nkept = any(one.startswith("-Xauto-cache-dir=") for one in sys.argv)\n%s\n%s' % (compiler, COMPILER))
        with patch.object(native, 'say', lambda text: self.told.append(text)):
            before = len(self.said(self.compiler))
            try:
                self.step(**{'kept': str(gradle), 'libraries': [str(self.other), str(library)], **more})
            finally:
                self.words = self.said(self.compiler)[before:]
                self.ways = [any(word.startswith('-Xauto-cache-dir=') for word in words) for words in self.words]
        return self.ways

    def test_the_libraries_of_others_are_compiled_once(self):
        folder, gradle = native.store() / 'kept-2.4.21', self.dir / 'gradle/files-2.1'
        self.assertEqual(self.kept(), [True])
        text = 'Kotlin/Native 2.4.21 compiles what Gradle fetched (1) once and keeps it. That can take minutes; a changed line takes seconds from then on'
        self.assertIn(text, self.told)                                  # other.klib is the project's
        words = ['-Xauto-cache-dir=%s' % folder, '-Xauto-cache-from=%s' % gradle, '-Xauto-cache-from=%s' % (self.compiler.parents[1] / 'klib')]
        self.assertEqual([word for word in self.words[0] if word.startswith('-Xauto-')], words)
        self.assertTrue(self.words[0][3].endswith(';additionalCacheFlags.ios_simulator_arm64=-Xadd-light-debug=disable'))
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.kept(), [])
        self.own.joinpath('default/linkdata/a').write_text('a changed line')
        self.assertEqual((self.kept(), [one for one in self.told if 'keeps' in one]), ([True], []))
        self.assertEqual((self.kept(libraries=[]), [one for one in self.told if 'keeps' in one]), ([True], []))
        another = self.file(gradle / 'org.example/two/1.0/cd34/two.klib', 'two')
        self.assertEqual(self.kept(libraries=[str(another)]), [True])
        self.assertIn(text, self.told)
        # not for a framework that is optimized as a whole, and not where the project turned it off
        self.assertEqual(self.kept(env={'CONFIGURATION': 'Release'}), [False])
        self.own.joinpath('default/linkdata/a').write_text('another line')
        self.assertEqual(self.kept(kept=None), [False])
        self.own.joinpath('default/linkdata/a').write_text('a third line')
        self.assertEqual(self.kept(env={'FLB_KOTLIN_KEEP': '0'}), [True])        # with what JetBrains compiled, and nothing is compiled for the next time
        self.assertEqual([word for word in self.words[0] if word.startswith('-Xauto-')], [words[0], words[2]])
        self.assertFalse([one for one in self.told if 'keeps' in one])

    def test_a_newer_kotlin_compiles_the_libraries_with_its_own_words_too(self):
        with patch.object(native, 'links', lambda version: Path('/links-' + version)):
            command = native.command('2.5.0', 'Shared', False, [], self.out, Path(self.env['SDKROOT']), False, ('/kept', '/gradle'))
        self.assertTrue(command[4].endswith(';additionalCacheFlags.ios_simulator_arm64=-Xadd-light-debug=disable -Xbinary=runLLVMPassesInCompiler=true'))

    def test_a_link_that_does_not_go_with_the_kept_libraries_is_made_without(self):
        self.assertEqual(self.kept('if kept: sys.exit(print("error: failed to build cache") or 1)'), [True, False])
        self.assertIn('warning: Kotlin/Native could not link Shared.framework with the libraries that it keeps, and does it without them', self.told)
        self.assertTrue(self.in_the_app())
        self.own.joinpath('default/linkdata/a').write_text('a changed line')
        self.assertEqual(self.kept(), [False])                          # and not tried again
        another = self.file(self.dir / 'gradle/files-2.1/org.example/two/1.0/cd34/two.klib', 'two')
        self.assertEqual(self.kept(libraries=[str(another)]), [True])   # until the libraries are others
        # a mistake of the project's own: the reason is that of the link without, and it says nothing about the libraries
        self.own.joinpath('default/linkdata/a').write_text('a mistake')
        with self.assertRaisesRegex(Fail, 'could not link Shared.framework: undefined symbol'):
            self.kept('sys.exit(print("error: undefined symbol: _foo") or 1)', libraries=[str(another)])
        self.assertEqual(self.ways, [True, False])
        self.assertEqual(self.kept(libraries=[str(another)]), [True])

    def test_what_an_ended_link_left_of_a_library_is_not_used(self):
        folder, own = native.store() / 'kept-2.4.21', self.compiler.parents[1] / 'klib/cache'
        self.file(own / 'linux_arm64-gSTATIC-system/stdlib-cache/whole')
        theirs = self.file(own / native.READY / 'UIKit-cache/whole', 'compiled by JetBrains')
        leaves = 'if kept: [Path(one).mkdir(parents=True, exist_ok=True) for one in (%r, %r)]' % (str(folder / 'user/one-cache'), str(own / 'ios_simulator_arm64STATIC-system/stdlib-cache'))
        self.assertEqual(self.kept('from pathlib import Path\n' + leaves + '\nif kept: os.kill(os.getpid(), 9)'), [True, False])
        self.assertTrue((folder / 'user/one-cache').is_dir())
        another = self.file(self.dir / 'gradle/files-2.1/org.example/two/1.0/cd34/two.klib', 'two')
        look = 'if kept: print(*[sorted(os.listdir(one)) for one in (%r, %r, %r)])' % (str(folder), str(own), str(own / native.KEPT))
        self.assertEqual(self.kept(look, libraries=[str(another)]), [True])
        self.assertEqual((self.out / 'kotlinc.log').read_text(), "['.half-made'] ['ios_simulator_arm64-gSTATIC-system', 'ios_simulator_arm64STATIC-system', 'linux_arm64-gSTATIC-system'] ['UIKit-cache']\n")
        self.assertEqual(theirs.read_text(), 'compiled by JetBrains')
        # one that failed by itself took away what it could not finish: the others stay
        self.file(folder / 'user/one-cache/whole')
        self.own.joinpath('default/linkdata/a').write_text('a mistake')
        with self.assertRaises(Fail):
            self.kept('sys.exit(1)', libraries=[str(another)])
        self.assertEqual(self.kept(libraries=[str(another)]), [True])
        self.assertTrue((folder / 'user/one-cache/whole').is_file())
        self.assertEqual(self.names(own / native.KEPT), ['UIKit-cache/whole'])

    def test_a_build_does_not_wait_for_the_libraries_of_another(self):
        with native.locked(native.store() / '.kept-2.4.21.lock') as free:
            self.assertIs(free, True)
            self.assertEqual(self.kept(), [False])
        self.own.joinpath('default/linkdata/a').write_text('a changed line')
        self.assertEqual(self.kept(), [True])

    def test_a_debug_build_is_not_optimized(self):
        for env, wanted in (({}, False), ({'CONFIGURATION': 'Dev-debug'}, False), ({'CONFIGURATION': 'Release'}, True), ({'CONFIGURATION': 'Staging'}, True),
                            ({'CONFIGURATION': 'Staging', 'KOTLIN_FRAMEWORK_BUILD_TYPE': 'debug'}, False), ({'CONFIGURATION': 'Debug', 'KOTLIN_FRAMEWORK_BUILD_TYPE': 'release'}, False)):
            with self.subTest(env):
                self.step(env)
                self.assertEqual('-opt' in self.said(self.compiler)[-1], wanted)
                shutil.rmtree(self.build)

    def test_the_memory_of_the_compiler(self):
        for heap, asked, here, wanted in ((GB // 2, None, 64, None), (4 * GB, '', 64, 4096), (2 * GB, '-Xms1g -Xmx6g -ea', 64, 6144), (2 * GB, '-Xmx5000M', 64, 5000), (12 * GB, None, 8, 6144),
                                          (8 * GB, None, 4, None)):
            self.told = []
            self.assertEqual(framework.memory({'heap': heap, 'jvm': asked}, here * GB), wanted, (heap, asked, here))
            self.assertEqual(self.told, ['the project gives Java %.1f GB and this machine has %.1f GB, so the link gets %.1f GB' % (heap / GB, here, max(3, here * 3 / 4))] if heap > here * GB * 3 // 4 else [])
        with patch.object(framework, 'memory_here', lambda: 64 * GB):
            self.step(heap=4 * GB)
            self.assertEqual(self.said(self.compiler)[-1][-1], '-J-Xmx4096m')
            self.assertEqual(self.step(heap=5 * GB), 0)                 # what it may use changes nothing in the framework

    def test_a_service_with_less_memory_than_its_machine(self):
        self.file('proc/meminfo', 'MemTotal:       65536 kB\nMemFree: 1 kB\n')
        self.file('proc/self/cgroup', '0::/a.slice/b.service\n')
        self.file('groups/a.slice/b.service/memory.max', 'max\n')
        self.assertEqual(framework.memory_here(self.dir / 'proc', self.dir / 'groups'), 65536 << 10)
        self.file('groups/a.slice/memory.max', '1048576\n')
        self.assertEqual(framework.memory_here(self.dir / 'proc', self.dir / 'groups'), 1048576)

    def test_the_framework_of_a_pod_goes_where_its_podspec_names_it(self):
        place = self.build / 'cocoapods/framework'
        self.file(place / 'Shared.framework/placeholder')
        self.file(place / 'Shared.framework.dSYM/Contents/Info.plist')
        words = self.file('resources/strings.xml')
        self.assertEqual(self.step(place=str(place), resources=str(words.parent)), 1)
        self.assertEqual(self.names(place), ['Shared.framework/Shared'])
        shutil.rmtree(place)
        self.assertEqual(self.step(place=str(place), resources=str(words.parent)), 0)
        self.assertEqual(self.names(place), ['Shared.framework/Shared'])
        self.assertTrue((self.build / 'compose/cocoapods/compose-resources/strings.xml').is_file())
        self.assertFalse(self.products.exists())                        # CocoaPods' own phases put both into the app

    def test_the_bundles_of_moko_resources(self):
        self.file('own.klib/default/resources/own.bundle/Contents/Resources/de.lproj/Localizable.strings', '"a" = "b";')
        self.file('own.klib/default/resources/notes/a.txt')
        with zipfile.ZipFile(self.other, 'w') as archive:
            for name in ('default/manifest', 'default/resources/words.bundle/Contents/', 'default/resources/words.bundle/Contents/Info.plist', 'default/resources/words.bundle/../../../out',
                         'default/resources/notes/b.txt', 'default/resources/read.bundle', 'default/linkdata/other.bundle/a'):
                archive.writestr(name, 'x')
        for name in ('one', 'two'):                                     # two modules with a part each of the same bundle
            self.file('%s.klib/default/resources/both.bundle/%s' % (name, name))
        exports = [str(self.dir / 'one.klib'), str(self.dir / 'two.klib')]
        self.step(exports=exports)                                      # without the plugin a Mac copies nothing either
        self.assertEqual(self.names(self.products / 'App.app'), ['Frameworks/Shared.framework/Shared'])
        self.step(exports=exports, bundles=True)
        both = ['Shared', 'both.bundle/one', 'both.bundle/two', 'own.bundle/Contents/Resources/de.lproj/Localizable.strings', 'words.bundle/Contents/Info.plist']
        self.assertEqual(self.names(self.products / 'App.app/Frameworks/Shared.framework'), both)
        self.assertEqual(self.step(exports=exports, bundles=True), 0)
        self.assertEqual(self.names(self.products / 'App.app/Frameworks/Shared.framework'), both)
        self.assertFalse(list(self.dir.rglob('out')))

    def test_a_build_that_is_stopped_between_the_link_and_the_bundles(self):
        self.file('own.klib/default/resources/own.bundle/a')
        self.step(bundles=True)
        program = self.out / 'Shared.framework/Shared'
        whole = program.read_bytes()
        shutil.rmtree(program.parent)
        with patch.object(framework, 'bundles', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.step(bundles=True)
        program.write_bytes(whole)                                      # the real compiler links the same program twice
        self.assertEqual(self.step(bundles=True), 1)
        self.assertEqual(self.names(self.products / 'App.app/Frameworks/Shared.framework'), ['Shared', 'own.bundle/a'])

    def cinterop(self, more='', **changes):
        """What the task of a cinterop does; returns the words that the tool got"""
        tool = self.stand_in(self.compiler.with_name('cinterop'), 'import os\nfrom pathlib import Path\nout = Path(sys.argv[sys.argv.index("-o") + 1])\n' + (more or
                             "(out / 'default').mkdir(parents=True) if '-nopack' in sys.argv else out.write_text('x')\nPath(str(out) + '-build').mkdir()\nprint(os.environ['KONAN_USE_INTERNAL_SERVER'])"))
        one = {'version': '2.4.0', 'project': ':shared', 'name': 'words', 'out': str(self.build / 'cinterop/shared-cinterop-words'), 'words': ['-def', '/p/words.def'], **changes}
        framework.cinterop(self.file('said.json', json.dumps(one)), self.env)
        return self.said(tool)[-1]

    def test_the_headers_of_a_cinterop(self):
        _, system, _ = None, *native.apple(Path(self.env['SDKROOT']))[1:]
        old = self.file('shared/build/cinterop/shared-cinterop-words/old')
        said, out = self.cinterop(), self.build / 'cinterop/shared-cinterop-words'
        self.assertEqual(said[:3], ['-Dos.name=Mac OS X', '-Dos.arch=arm64', '-Djdk.util.jar.enableMultiRelease=false'])
        self.assertEqual(said[3], '-Xoverride-konan-properties')        # as two words: this program does not know them as one
        self.assertIn('targetToolchain.macos_arm64-ios_simulator_arm64=' + system, said[4])
        self.assertEqual(said[5:], ['-Xkonan-data-dir', str(self.dir / 'cache/kotlin/data'), '-target', 'ios_simulator_arm64', '-o', str(out), '-def', '/p/words.def', '-nopack'])
        self.assertFalse(old.exists())
        self.assertEqual(sorted(one.name for one in out.parent.iterdir()), ['shared-cinterop-words', 'shared-cinterop-words.log'])
        packed = self.cinterop(out=str(self.build / 'words.klib'))
        self.assertNotIn('-nopack', packed)
        with self.assertRaisesRegex(Fail, r'Kotlin 2\.3\.21 and calls C or Objective-C through cinterop\. That can be built here with Kotlin 2\.4 and newer'):
            self.cinterop(version='2.3.21')

    def test_headers_that_cannot_be_read(self):
        self.cinterop()
        with self.assertRaises(Fail) as caught:
            self.cinterop("""print('Exception in thread "main" java.lang.Error: words.h:3:1: error: unknown type name\\nwords.h:4:1: error: another\\n\\tat org.example.ErrorPlace')\nsys.exit(1)""")
        log = self.build / 'cinterop/shared-cinterop-words.log'
        self.assertEqual(str(caught.exception), 'Kotlin could not read the headers of the cinterop words of :shared: words.h:3:1: unknown type name (all it said: %s)\nwords.h:4:1: error: another' % log)
        self.assertFalse(log.with_suffix('').exists())

    def test_a_step_that_does_not_run_is_named(self):
        self.step(lost=['org.example.SignFramework'])
        self.assertIn("warning: the step org.example.SignFramework does not run: it follows Gradle's own link of the framework of :shared, and flb links that without Gradle", self.told)

    def test_only_in_a_phase_and_only_for_the_simulator(self):
        with self.assertRaisesRegex(Fail, 'SDKROOT is not set'):
            self.step({'SDKROOT': ''})
        with self.assertRaisesRegex(Fail, 'simulator only, not for iphoneos'):
            self.step({'PLATFORM_NAME': 'iphoneos'})
        done = self.run_tool(ROOT / 'swb/kotlin/framework.py', self.file('said.json', '{}'), code=1, env={'PLATFORM_NAME': ''})
        self.assertTrue(done.stderr.startswith('error: PLATFORM_NAME'), done.stderr)

    def test_what_gradles_side_writes_down(self):
        """The two sides are in two languages: every name that is read here is one that flb.init.gradle writes"""
        text = SCRIPT.read_text()[SCRIPT.read_text().index('def plain = ['):]
        first, second = text[text.index('def plain = ['):text.index('def tool = ')], text[text.index('toJson(plain + ['):text.index('run(tool, said.path)')]
        self.assertEqual(sorted(re.findall(r'[\[ ](\w+): ', first) + re.findall(r'[\[ ](\w+): ', second)), sorted(self.one))
        python = (ROOT / 'swb/kotlin/framework.py').read_text()
        at = python.index('def cinterop('), python.index('def main(')
        self.assertLessEqual(set(re.findall(r"one\['(\w+)'\]", python[:at[0]] + python[at[1]:])), set(self.one))
        self.assertEqual(set(re.findall(r"one\['(\w+)'\]", python[slice(*at)])), set(re.findall(r'[\[ ](\w+): ', re.search(r'toJson\((\[version: .*)\)\n', SCRIPT.read_text())[1])))
        self.assertEqual(set(re.findall(r"getenv\('(FLB_\w+)'\)", SCRIPT.read_text())), {'FLB_KOTLIN_TOOL', 'FLB_KOTLIN_VERSION', 'FLB_KOTLIN_ASK', native.OFFLINE})


class Script(unittest.TestCase):
    """flb.init.gradle runs in a real Gradle alone. These are the places where its order, or what it leaves out, was learned from a build that went wrong."""
    def order(self, *words):
        text, places = SCRIPT.read_text(), []
        for one in words:
            self.assertEqual(text.count(one), 1, one)
            places.append(text.index(one))
        self.assertEqual(places, sorted(places), words)

    def test_the_real_machine_is_written_down_before_java_is_told_another(self):
        """The library of sqlite-jdbc, in Room's code generator, looks for a file of the machine that os.arch names"""
        self.order("System.setProperty('org.sqlite.osinfo.architecture', System.getProperty('os.arch'))", "System.setProperty('os.arch', 'amd64')")

    def test_a_project_that_flb_only_asks_is_not_refused(self):
        """Kotlin's plugin has a task of the same name when Gradle does not run in a script phase; `podspec` of a pod stopped at it"""
        self.order("if (System.getenv('FLB_KOTLIN_ASK') == '1') {", "if (!System.getenv('TARGET_BUILD_DIR')) return", 'def stop = {', "hasPlugin('co.touchlab.skie')", 'project.tasks.findByName(name) != null')

    def test_only_a_module_in_the_run_can_stop_it(self):
        """A repository can have a module with SKIE or cinterop that this app does not use"""
        text = SCRIPT.read_text()
        self.assertEqual(text.count('GradleException('), 2)             # the one in stop(), and a program that failed
        self.assertEqual(len(re.findall(r'^ +stop\(', text, re.M)), 5)
        self.assertIn('graph.allTasks.any { it.project == project && it.name == taskName }', text)

    def test_a_pods_own_task_waits_for_ours(self):
        self.assertIn("project.tasks.named('syncFramework').configure { it.enabled = false; it.dependsOn = [name] }", SCRIPT.read_text())


if __name__ == '__main__':
    unittest.main()
