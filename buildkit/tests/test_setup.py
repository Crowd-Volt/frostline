"""toolchain/: what setup.sh asks before it installs anything, and the small pieces it stands on. Nothing is downloaded or installed here."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from support import ROOT, Case, load, unittest

SETUP, LIB = ROOT / 'toolchain/setup.sh', ROOT / 'toolchain/lib'


class Before(Case):
    """Every case here ends before setup.sh makes the kit's folder. `uname` is a stand-in, so that they run on any machine."""

    def machine(self, name='aarch64'):
        self.file('bin/uname', '#!/bin/sh\n[ "$1" = -s ] && echo Linux || echo %s\n' % name).chmod(0o755)
        return {'HOME': str(self.dir), 'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH'])}

    def setup(self, *words, why, machine='aarch64'):
        done = self.run_tool('bash', SETUP, '--prefix', self.dir / 'kit', *words, code=2, env=self.machine(machine))
        self.assertIn(why, done.stderr)
        self.assertEqual([one for one in os.listdir(self.dir) if one.startswith('kit')], [])

    def test_the_note_about_apples_agreement(self):
        sdk = self.sdk('iPhoneSimulator.sdk')
        self.setup('--sdk', sdk, why='allows them on Apple computers only')
        self.setup('--sdk', sdk, why='run it again with --accept-sdk-notice')

    def test_which_sdk(self):
        self.setup(why='give --from-xip Xcode.xip or --sdk')
        self.setup('--sdk', self.dir, why='not an iOS simulator SDK')
        self.setup('--from-xip', self.dir / 'no.xip', why='no such file')
        self.setup('--from-xip', 'a.xip', '--sdk', 'b', why='not both')
        sdk = self.sdk('iPhoneSimulator.sdk')
        self.setup('--sdk', sdk, '--iphone', why='--iphone goes with --from-xip Xcode.xip')
        self.setup('--sdk', sdk, '--iphone-sdk', sdk, why='not the SDK of an iPhone (iPhoneOS.sdk)')
        self.setup('--sdk', self.sdk('iPhoneOS.sdk', 'iPhoneOS'), why='not an iOS simulator SDK')
        old = self.file('old/SDKSettings.json', json.dumps({'CanonicalName': 'iphonesimulator26.5', 'Version': '26.5'})).parent
        self.setup('--sdk', old, '--accept-sdk-notice', why='needs an iOS 27 SDK, this one is 26.5')

    def test_the_files_for_tests(self):
        sdk = self.sdk('iPhoneSimulator.sdk')
        self.setup('--sdk', sdk, '--accept-sdk-notice', '--tests', self.dir, why='holds no Library/Frameworks/XCTest.framework')
        self.file('Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/Library/Frameworks/XCTest.framework/XCTest')
        self.setup('--sdk', sdk, '--accept-sdk-notice', '--tests', self.dir / 'Xcode.app', why='are not complete. Missing: Library/Frameworks/XCTest.framework/XCTest')

    def test_a_kit_that_has_an_sdk_is_not_asked_about_it_again(self):
        self.file('kit/sdk/default/SDK/SDKSettings.json', json.dumps({'CanonicalName': 'iphonesimulator26.5', 'Version': '26.5'}))
        said = self.run_tool('bash', SETUP, '--prefix', self.dir / 'kit', code=2, env=self.machine()).stderr
        self.assertIn('going on with the SDK that this kit has already', said)
        self.assertNotIn('--accept-sdk-notice', said, 'nobody gave it')
        self.assertIn('needs an iOS 27 SDK', said)

    def test_words(self):
        self.setup('--nonsense', why='unknown argument --nonsense')
        self.setup('--jobs', '99', why='from 1 to 16')

    def test_a_path_with_a_blank(self):
        done = self.run_tool('bash', SETUP, '--prefix', self.dir / 'my kit', code=2, env=self.machine())
        self.assertIn('must hold no blank', done.stderr)

    def test_another_processor(self):
        self.setup(why='arm64 Linux only', machine='x86_64')

    def test_the_keys_change_with_what_a_part_is_built_from(self):
        shutil.copytree(ROOT, self.dir / 'tree', ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('msl', 'indium-patches'):                  # the compiler for shaders is the phone's
            shutil.copytree(ROOT.parent / 'runtime/indium-metal' / name, self.dir / 'runtime/indium-metal' / name, ignore=shutil.ignore_patterns('__pycache__'))

        def keys():
            return self.run_tool('bash', self.dir / 'tree/toolchain/setup.sh', '--keys', env=self.machine()).stdout.split()
        before = keys()
        for path, part in (('swb/patches/swift-driver', 1), ('assets/patches', 2), ('fl-ibtool/patches', 3), ('macros/Sources/SwiftUIMacros', 4), ('metal', 6), ('../runtime/indium-metal/msl', 6),
                           ('../runtime/indium-metal/indium-patches', 6)):
            one = sorted(each for each in (self.dir / 'tree' / path).iterdir() if each.is_file())[0]
            one.write_text(one.read_text() + '\n')
            now = keys()
            self.assertEqual([at for at, (a, b) in enumerate(zip(before, now)) if a != b], [part], path)
            before = now


class Downloads(Case):
    def test_only_what_the_missing_parts_need_is_fetched(self):
        """Three gigabytes come once: a runner that has the parts from its cache fetches the source for the SDK's helper functions and nothing else"""
        text = SETUP.read_text()
        self.file('part.sh', '. %s/built.sh\n. %s/versions.env\nPREFIX=%s/kit\nfetch() { echo "${1##*/}" >> %s/fetched; }\nsay() { :; }\n%s\n%s\n"$@"\n' % (
            LIB, ROOT / 'toolchain', self.dir, self.dir, '\n'.join(re.findall(r'^(?:SWIFT|LLVM)_KEY=.*$', text, re.M)), re.search(r'^downloads\(\) \{.*?^\}', text, re.M | re.S)[0]))

        def fetched():
            self.file('fetched')
            self.run_tool('bash', '-eu', self.dir / 'part.sh', 'downloads')
            return sorted(re.split(r'[-_.]', one)[0].lower() for one in (self.dir / 'fetched').read_text().split())
        self.assertEqual(fetched(), ['apple', 'compiler', 'libllvm18', 'llvm', 'llvm', 'swift'])
        for part, key, left in (('swift', '$SWIFT_KEY', ['apple', 'compiler', 'libllvm18', 'llvm', 'llvm']), ('llvm23', '$LLVM_KEY', ['apple', 'compiler', 'libllvm18', 'llvm', 'llvm']),
                                ('llvm18', '$LLVM_KEY', ['apple', 'compiler']), ('rcodesign', '$RCODESIGN_SHA', ['compiler'])):
            (self.dir / 'kit' / part).mkdir(parents=True)
            self.run_tool('bash', '-eu', self.dir / 'part.sh', 'eval', 'record_built "$PREFIX/%s" "%s"' % (part, key))
            self.assertEqual(fetched(), left, part)


class Pins(unittest.TestCase):
    def test_every_download_has_a_sum(self):
        text = (ROOT / 'toolchain/versions.env').read_text()
        given = dict(re.findall(r'^(\w+)=(.*)$', text, re.M))
        for name in given:
            if name.endswith('_URL') and name != 'SWIFT_KEYS_URL':                # of the keys, the one that counts is named by its fingerprint
                self.assertRegex(given.get(name[:-4] + '_SHA', ''), r'^[0-9a-f]{64}$', name)
            if name.endswith('_COMMIT'):
                self.assertRegex(given[name], r'^[0-9a-f]{40}$', name)
        self.assertRegex(given['SWIFT_SIGNER'], r'^[0-9A-F]{40}\b')
        self.assertGreater(len([name for name in given if name.endswith('_SHA')]), 5)

    def test_every_gem_has_a_sum(self):
        lines = [line for line in (ROOT / 'toolchain/gems.txt').read_text().splitlines() if line[0] != '#']
        self.assertGreater(len(lines), 30)
        for line in lines:
            self.assertRegex(line, r'^[\w-]+-\d[\w.-]* [0-9a-f]{64}$')

    def test_every_package_of_the_engine_is_pinned(self):
        pins = json.loads((ROOT / 'toolchain/swift-build.resolved').read_text())['pins']
        for one in pins:
            self.assertRegex(one['state']['revision'], r'^[0-9a-f]{40}$')
            self.assertTrue(one['location'].startswith('https://github.com/'), one['location'])


class Parts(Case):
    """Functions of setup.sh by themselves"""

    def function(self, name, then, **env):
        body = re.search(r'^%s\(\) \{.*?^\}$' % name, SETUP.read_text(), re.S | re.M)[0]
        return self.run_tool('bash', '-euc', 'say() { echo "$*"; }\n%s\n%s' % (body, then), env=env)

    def test_another_apt_that_updates_the_lists_is_waited_for(self):
        self.stand_in(self.dir / 'bin/apt-get', '''
if len(open(sys.argv[0] + '.said').readlines()) < 3:
    print('E: Could not get lock /var/lib/apt/lists/lock. It is held by process 1'); sys.exit(100)
''')
        env = {'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH']), 'LOG': str(self.dir), 'APT_WAIT': '0'}
        done = self.function('package_lists', 'package_lists ""', **env)
        self.assertEqual(len(self.said(self.dir / 'bin/apt-get')), 3)
        self.assertEqual(done.stdout.count('waiting for it'), 1)
        self.stand_in(self.dir / 'bin/apt-get', 'print("E: no network"); sys.exit(100)')
        self.function('package_lists', '! package_lists ""', **env)
        self.assertIn('no network', (self.dir / 'apt.log').read_text())

    def test_the_source_of_swift_is_the_pinned_commit(self):
        self.stand_in(self.dir / 'bin/git', "print('another' if 'rev-parse' in sys.argv else '', end='')")
        (self.dir / 'kit').mkdir()
        text = SETUP.read_text()
        part = text[text.index('    local src=$PREFIX/src/swift\n'):text.index('    git -C "$src" sparse-checkout')].replace('local ', '')
        done = self.run_tool('bash', '-euc', part + 'echo went on', code=1,
                             env={'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH']), 'PREFIX': str(self.dir / 'kit'), 'SWIFT_VER': '6', 'SWIFT_COMMIT': 'the pinned one'})
        self.assertIn('another commit than the pinned one', done.stderr)
        self.assertNotIn('went on', done.stdout)

    def test_the_header_of_swift_that_goes_round_in_circles(self):
        header, line = 'swift/usr/lib/swift/swiftToCxx/_SwiftCxxInteroperability.h', '#if defined(DEBUG) && __has_attribute(used)\n'
        file = self.file(header, '#pragma once\n' + line + '#endif\n')
        for _ in range(2):
            self.function('swift_header', 'swift_header', PREFIX=str(self.dir))
            self.assertEqual(file.read_text(), '#pragma once\n#if 0 && defined(DEBUG) && __has_attribute(used)\n#endif\n')
        self.file(header, line * 2)
        self.function('swift_header', '! (swift_header)', PREFIX=str(self.dir), SWIFT_VER='7')

    def test_the_gems_are_installed_without_the_settings_of_the_user(self):
        given = '''built_from() { false; }; forget_built() { :; }; record_built() { :; }; fetch() { echo "$PREFIX/${1##*/}"; }
            /usr/bin/gem() { printf '%s\\n' "$@" > "$PREFIX/words"; }; cocoapods'''
        self.function('cocoapods', given, PREFIX=str(self.dir), LOG=str(self.dir), HERE=str(SETUP.parent), PODS_KEY='1')
        words = (self.dir / 'words').read_text().splitlines()
        self.assertLessEqual({'--norc', '--local', '--ignore-dependencies'}, set(words), 'a .gemrc can name another folder or another server')
        self.assertIn(str(self.dir / 'cocoapods-1.16.2.gem'), words)

    def test_the_apps_at_the_end(self):
        lock = self.file('kit.install.lock')
        flb = self.stand_in(self.dir / 'kit/bin/flb', '''
import fcntl, os, struct, subprocess
if sys.argv[1] == 'new':
    sys.exit(subprocess.run([sys.executable, %r, *sys.argv[1:]]).returncode)
fcntl.fcntl(os.open(%r, os.O_RDONLY), fcntl.F_OFD_SETLK, struct.pack('@hh4xqqi4x', fcntl.F_RDLCK, 0, 0, 0, 0))      # as bkit does, which waits for it
sys.exit(not os.path.isdir(sys.argv[2]))
''' % (str(ROOT / 'flb'), str(lock)))
        for_the_simulator = [('new', 'Hello'), ('build', 'Hello'), ('build', 'Counter'), ('build', 'Pages'), ('build', 'Shelf')]
        for sdk, built in (('', for_the_simulator), (str(self.dir), [*for_the_simulator, ('ipa', 'Counter')])):
            self.function('checks', 'exec 8<>"$PREFIX.install.lock"; python3 "$HERE/lib/kit_install_lock.py" exclusive 8; CHECKS=1 NICE=() JOBS=1; checks',
                          PREFIX=str(self.dir / 'kit'), HERE=str(SETUP.parent), BUILDKIT=str(ROOT), LOG=str(self.dir), TMPDIR=str(self.dir), IPHONE_IN=sdk)
            self.assertEqual([(words[0], os.path.basename(words[1])) for words in self.said(flb)], built)
            os.unlink(str(flb) + '.said')


class Built(Case):
    def sh(self, text):
        return subprocess.run(['bash', '-c', '. "$1"; cd "$2"; ' + text, 'x', str(LIB / 'built.sh'), str(self.dir)], capture_output=True, text=True).returncode

    def test_a_part_is_current_only_with_its_own_key(self):
        self.file('part/a')
        self.assertEqual(self.sh('built_from part key-1'), 1)
        self.assertEqual(self.sh('record_built part key-1; built_from part key-1'), 0)
        self.assertEqual(self.sh('built_from part key-2'), 1)
        self.assertEqual(self.sh('rm -r part; built_from part key-1'), 1, 'the part is gone')
        self.assertEqual(self.sh('mkdir part; forget_built part; built_from part key-1'), 1)


class Lock(Case):
    def test_one_installer_and_no_build(self):
        lock = load('toolchain/lib/kit_install_lock.py')
        path = self.file('lock')

        def other(how):
            text = 'import fcntl, os, struct, sys; fd = os.open(sys.argv[1], os.O_RDWR); fcntl.fcntl(fd, fcntl.F_OFD_SETLK, struct.pack("@hh4xqqi4x", fcntl.%s, 0, 0, 0, 0))' % how
            return subprocess.run([sys.executable, '-c', text, str(path)], capture_output=True).returncode == 0
        with open(path, 'r+') as mine:
            lock.acquire(mine.fileno())
            self.assertEqual((other('F_RDLCK'), other('F_WRLCK')), (True, False), 'builds go together, an installer waits')
            lock.acquire(mine.fileno(), exclusive=True)
            self.assertEqual((other('F_RDLCK'), other('F_WRLCK')), (False, False))
        self.assertTrue(other('F_WRLCK'), 'the lock ends with the file that held it')


class Toolset(Case):
    def test_it_is_named_by_what_it_holds(self):
        toolset = load('toolchain/lib/toolset.py').toolset
        first, folder = toolset(str(self.dir / 't'), ['-g'], ['-v'], ['-c']), self.dir / 't'
        self.assertEqual(json.loads(Path(first).read_text()), {'schemaVersion': '1.0', **{one: {'extraCLIOptions': [word]} for one, word in (
            ('swiftCompiler', '-g'), ('cCompiler', '-c'), ('cxxCompiler', '-c'), ('linker', '-v'))}})
        self.assertEqual(toolset(str(folder), ['-g'], ['-v'], ['-c']), first)
        self.assertNotEqual(toolset(str(folder), ['-O'], ['-v'], ['-c']), first)
        self.assertEqual(len(os.listdir(folder)), 2)

    def test_a_write_that_was_cut_off(self):
        toolset = load('toolchain/lib/toolset.py').toolset
        path = toolset(str(self.dir / 't'), ['-g'], [], [])
        whole = Path(path).read_text()
        Path(path).write_text(whole[:9])
        self.assertEqual(Path(toolset(str(self.dir / 't'), ['-g'], [], [])).read_text(), whole)


class Layout(Case):
    def test_the_kits_folders(self):
        kit = self.dir / 'kit'
        self.file('kit/swb/bin/old-tool')
        done = subprocess.run(['bash', '-euc', '. "$1/toolchain/versions.env"; . "$1/toolchain/lib/layout.sh"; layout "$2" "$1"; layout "$2" "$1"', 'x', str(ROOT), str(kit)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((kit / 'swb/bin/old-tool').exists(), 'a tool that is no longer ours stays behind')
        self.assertFalse((kit / 'swb/patches').exists())
        # what comes from a download is not here, and everything else that is linked must be
        missing = [str(one.relative_to(kit)) for one in kit.rglob('*') if one.is_symlink() and not one.exists() and not re.match(r'(\.\./)+(swift|llvm18)/', os.readlink(one))]
        self.assertEqual([name for name in missing if os.path.basename(name) not in ('lipo', 'dsymutil')], [])
        self.assertEqual({one.name for one in (kit / 'docs').iterdir()}, {one.name for one in (ROOT / 'docs').iterdir()}, 'the pages that the README beside them names')
        for name in ('bin/flb', 'bin/bkit', 'swb/bin/actool', 'darwin-tools/libtool'):
            self.assertTrue(os.access(kit / name, os.X_OK), name)


class ToolsOfLLVM(Case):
    """Two releases of LLVM share the work, and each has only the tools that setup.sh takes out of its archive"""
    def test_each_tool_lies_where_it_is_looked_for(self):
        setup, kit = (ROOT / 'toolchain/setup.sh').read_text(), self.dir / 'kit'
        lists = dict(zip(('llvm23', 'llvm18'), (words.split() for words in re.search(r'LLVM_NEW="([^"]*)" LLVM_OLD="([^"]*)"', setup).groups())))
        lists['llvm23'].append('ld64.lld')                           # a second name for lld
        subprocess.run(['bash', '-euc', '. "$1/toolchain/versions.env"; . "$1/toolchain/lib/layout.sh"; layout "$2" "$1"', 'x', str(ROOT), str(kit)], check=True)
        texts = [os.readlink(one) if one.is_symlink() else one.read_text(errors='replace') for one in kit.rglob('*') if one.is_symlink() or one.is_file()]
        texts.append((ROOT / 'tests/test_same_names.py').read_text())       # a part of it runs only where a kit is
        asked = {found for text in texts for found in re.findall(r'(llvm18|llvm23)/bin/([\w.-]+)', text)}
        self.assertLessEqual({('llvm23', 'llvm-lipo'), ('llvm18', 'llvm-otool'), ('llvm18', 'llvm-strip')}, asked)
        self.assertEqual([one for one in sorted(asked) if one[1] not in lists[one[0]]], [])

    def test_another_list_of_tools_renews_a_kit(self):
        """Else a kit from before looks current and lacks the tool that moved"""
        key = re.search(r'^LLVM_KEY=(llvm-.*)$', (ROOT / 'toolchain/setup.sh').read_text(), re.M)[1]
        said = [subprocess.run(['bash', '-euc', 'LLVM_SHA=1 LLVM18_SHA=2 LIBLLVM18_SHA=3; %s; echo %s' % (lists, key)], capture_output=True, text=True, check=True).stdout for lists in ('LLVM_NEW="a b" LLVM_OLD=c', 'LLVM_NEW=a LLVM_OLD="b c"', 'LLVM_NEW=a LLVM_OLD=c')]
        self.assertEqual((said[0] == said[1], len(set(said))), (True, 2), said)


class ModulesForCxx(Case):
    """toolchain/lib/cxx-modules.py, with a compiler that writes down its words"""

    def test_what_swifts_own_files_say(self):
        source, sdk = self.dir / 'swift', self.sdk('iPhoneSimulator.sdk')
        for name in ('b.swift', 'a.swift', 'std/std.swift', 'std/Chrono.swift', 'std/String.swift', 'cxxshim/libcxxshim.h', 'cxxshim/libcxxstdlibshim.h', 'cxxshim/libcxxshim.modulemap'):
            self.file('swift/stdlib/public/Cxx/' + name, name)
        for place, feature in (('', 'One'), ('std/', 'Two')):
            self.file('swift/stdlib/public/Cxx/%sCMakeLists.txt' % place, '  # -enable-experimental-feature Not\n  -enable-experimental-feature %s\n  -disable-upcoming-feature X\n' % feature)
        self.file('swift/utils/availability-macros.def', '# ours\n\nSwiftStdlib 6.2:iOS 26.0\n')
        swiftc = self.stand_in(self.dir / 'kit/swift/usr/bin/swiftc', """
from pathlib import Path
for option in ('-o', '-emit-module-path'):
    Path(sys.argv[sys.argv.index(option) + 1]).write_text(option)
""")
        self.stand_in(self.dir / 'kit/swift/usr/bin/llvm-ar', 'open(sys.argv[2], "w").write("archive")')
        self.run_tool(sys.executable, LIB / 'cxx-modules.py', self.dir / 'kit', sdk, source, '-enable-upcoming-feature Three')
        first, second = self.said(swiftc)
        for words, own, files in ((first, 'One', ['a.swift', 'b.swift']), (second, 'Two', ['std.swift', 'Chrono.swift', 'String.swift'])):
            self.assertEqual([os.path.basename(one) for one in words if one.endswith('.swift')], files)
            self.assertIn('-enable-experimental-feature %s' % own, ' '.join(words))
            self.assertNotIn('Not', words)
            self.assertIn('-define-availability -Xfrontend SwiftStdlib 6.2:iOS 26.0', ' '.join(words))
            self.assertIn('Three', words)
        out = self.dir / 'kit/darwin-resource/iphonesimulator'
        self.assertEqual(sorted(str(one.relative_to(out)) for one in out.rglob('*') if one.is_file()), [
            'Cxx.swiftmodule/arm64-apple-ios-simulator.swiftmodule', 'CxxStdlib.swiftmodule/arm64-apple-ios-simulator.swiftmodule',
            'libcxxshim.h', 'libcxxshim.modulemap', 'libcxxstdlibshim.h', 'libswiftCxx.a', 'libswiftCxxStdlib.a'])


class HelperFunctions(unittest.TestCase):
    """Which of compiler-rt's files go into the kit: toolchain/builtins-runtime.py"""
    LISTS = 'set(GENERIC_SOURCES\n  divsc3.c\n  divti3.c\n  os_version_check.c\n)\nset(BF16_SOURCES\n  truncsfbf2.c\n)\nset(GENERIC_SOURCES\n  ${GENERIC_SOURCES}\n  emutls.c\n)'

    def setUp(self):
        self.runtime = load('toolchain/builtins-runtime.py')

    def test_llvms_list_without_what_the_system_has(self):
        self.assertEqual(self.runtime.sources(self.LISTS, {'divti3'}), ['divsc3.c', 'truncsfbf2.c', 'clear_cache.c'])

    def test_a_list_that_is_not_understood_stops(self):
        for text in '', self.LISTS.replace('BF16_SOURCES', 'OTHER'), self.LISTS.replace('divsc3.c', '../escape.c'), self.LISTS.replace('divsc3.c', 'divsc3.S'):
            with self.subTest(text), self.assertRaises(ValueError):
                self.runtime.sources(text, set())

    def test_the_list_of_the_library_for_profiling(self):
        self.assertEqual(self.runtime.profile_sources('set(PROFILE_SOURCES\n One.c\n Two.cpp\n)'), ['One.c', 'Two.cpp'])
        for text in '', 'set(PROFILE_SOURCES)', 'set(PROFILE_SOURCES ../escape.c)', 'set(PROFILE_SOURCES ${OTHER})', 'set(PROFILE_SOURCES One.h)':
            with self.subTest(text), self.assertRaises(ValueError):
                self.runtime.profile_sources(text)

    def test_what_the_library_has_for_the_arm64_simulator(self):
        text = ('exports:\n  - targets:         [ x86_64-ios-simulator ]\n    symbols:         [ ___divsc3, ___mulsc3 ]\n  - targets:         [ x86_64-ios-simulator, arm64-ios-simulator,\n'
                '                       arm64-macos ]\n    symbols:         [ ___mulsc3, ___truncsfhf2,\n                       _other ]\n  - targets:         [ arm64-ios ]\n    symbols:         [ ___divdc3 ]\n')
        self.assertEqual(self.runtime.of_the_system(text), {'mulsc3', 'truncsfhf2'})
        with self.assertRaises(ValueError):
            self.runtime.of_the_system(text.replace('arm64-ios-simulator', 'arm64-watchos-simulator'))


class CompiledOnce(Case):
    def test_another_compiler_or_sdk_has_a_folder_of_its_own(self):
        identity, seen = load('swb/cache_identity.py'), set()
        kit, sdk = self.dir / 'kit', self.dir / 'sdk'
        for path, text in ((kit / 'VERSION', '1'), (sdk / 'SDKSettings.json', '{}'), (kit / identity.PROGRAMS[0], 'one compiler'), (kit / identity.PROGRAMS[0], 'another compiler'),
                           (kit / 'VERSION', '2'), (sdk / 'SDKSettings.json', '{ }')):
            self.file(path, text)
            found = identity.folder(kit, sdk)
            self.assertEqual(identity.folder(kit, sdk), found)
            self.assertNotIn(found, seen, path)
            seen.add(found)


if __name__ == '__main__':
    unittest.main()
