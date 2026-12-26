"""swb/bin/fl-clang, what the open clang has to be told; swb/script-bin/clang, the compiler for a project's own scripts, and swiftc beside it; swb/bin/xcrun."""
import os
import unittest
from pathlib import Path

import support

KIT = Path(os.environ.get('BKIT_PREFIX') or '/nowhere')

SIMULATOR = ['-target', 'arm64-apple-ios17.0-simulator']


class Told(support.Case):
    def setUp(self):
        super().setUp()
        self.front = support.load('swb/bin/fl-clang', 'front')

    def test_the_language_of_a_command(self):
        for words, found in ((['-c', 'a.cpp'], {'c++'}), (['-c', 'a.mm'], {'objective-c++'}), (['-c', 'a.m', '-o', 'a.cpp'], {'objective-c'}), (['-x', 'c++', '-c', 'a.m'], {'c++'}),
                             (['-xobjective-c', '-c', 'a.h'], {'objective-c'}), (['-include', 'p.mm', '-c', 'a.c'], {'c'}), (['a.o', '-o', 'App'], set()), (['--', 'a.cc'], {'c++'})):
            with self.subTest(words=words):
                self.assertEqual(self.front.languages(words), found)

    def test_cpp_reads_headers_as_text_and_is_gnu_14_unless_the_project_chooses(self):
        words = [*SIMULATOR, '-fmodules', '-fno-cxx-modules', '-fmodule-map-file=x.modulemap', '-fmodules-cache-path=/c', '-c', 'a.mm']
        told = self.front.told(words)
        self.assertFalse([word for word in told if 'module' in word])
        self.assertIn('-std=gnu++14', told)
        for standard in ('-std=c++20', '--std=gnu++17', '-ansi'):
            self.assertNotIn('-std=gnu++14', self.front.told([standard, '-c', 'a.cpp']))
        self.assertIn('-fmodules', self.front.told([*SIMULATOR, '-fmodules', '-c', 'a.m']))
        self.assertNotIn('-std=gnu++14', self.front.told([*SIMULATOR, '-c', 'a.m']))

    def test_a_project_that_asks_for_modules_in_cpp_itself(self):
        """As Xcode puts them: its own two words, and then OTHER_CPLUSPLUSFLAGS. Then as our engine does, which takes out all but the project's word"""
        source, plain = self.file('Plugins.m', '#if __has_include(<maps/Maps.h>)\n#import <maps/Maps.h>\n#else\n@import maps;\n#endif\n'), self.file('Plain.mm', '// @import maps;\n')
        words = [*SIMULATOR, '-x', 'objective-c++', '-fmodules', '-fno-cxx-modules', '-fmodule-map-file=x.modulemap', '-c']
        self.assertEqual([word for word in self.front.told([*words, '-fcxx-modules', str(source)]) if 'module' in word], ['-fmodules', '-fno-cxx-modules', '-fmodule-map-file=x.modulemap', '-fcxx-modules'])
        self.assertEqual([word for word in self.front.told([*SIMULATOR, '-x', 'objective-c++', '-c', '-fno-modules', '-fcxx-modules', str(source)]) if 'module' in word], ['-fcxx-modules', '-fmodules'])
        for more in ([str(source)], ['-fcxx-modules', str(plain)], ['-fcxx-modules', str(self.dir / 'gone.mm')]):
            self.assertFalse([word for word in self.front.told([*words, *more]) if 'module' in word], more)

    def test_the_check_of_a_module_keeps_its_modules(self):
        self.assertIn('-fmodules', self.front.told([*SIMULATOR, '-fmodules', '-Wsystem-headers-in-module=Kit', '-x', 'objective-c++', '-c', 'a.h']))

    def test_what_apples_clang_does_by_itself(self):
        """for an Apple platform alone, and in front of the project's own words, which count"""
        ours = list(self.front.LIKE_APPLE)
        for source in ('a.c', 'a.cpp', 'a.m', 'a.mm'):
            self.assertEqual(self.front.told([*SIMULATOR, '-fno-common', '-c', source])[:len(ours) + 3], [*ours, *SIMULATOR, '-fno-common'])
        self.assertFalse({*ours} & {*self.front.told(['-target', 'aarch64-unknown-linux-gnu', '-c', 'a.cpp'])})

    def test_the_clang_inside_of_the_swift_compiler_does_the_same(self):
        wanted = [word for one in self.front.LIKE_APPLE for word in ('-Xcc', one)]
        build, modules = support.load('swb/build.py'), support.load('toolchain/lib/cxx-modules.py')
        self.assertEqual(build.LIKE_APPLE.split(), wanted)
        self.assertEqual(modules.LIKE_APPLE, self.front.LIKE_APPLE)
        self.assertIn('LIKE_APPLE=(%s)' % ' '.join(self.front.LIKE_APPLE), (support.ROOT / 'toolchain/lib/flags.sh').read_text())

    def test_documentation_warnings_are_off_in_objective_c(self):
        for word in ('-Wdocumentation', '-Weverything', '-Werror=documentation'):
            self.assertIn('-Wno-documentation', self.front.told([word, '-c', 'a.m']))
        self.assertNotIn('-Wno-documentation', self.front.told(['-Wdocumentation', '-c', 'a.c']))
        self.assertNotIn('-Wno-documentation', self.front.told(['-c', 'a.m']))

    def test_the_toolchains_headers_come_last_and_for_apple_only(self):
        for words in ([*SIMULATOR, '-c', 'a.cpp'], ['--target=arm64-apple-ios15.0-simulator', '-c', 'a.m']):
            self.assertIn('-idirafter', self.front.told(words))
        self.assertNotIn('-idirafter', self.front.told(['-target', 'aarch64-unknown-linux-gnu', '-c', 'a.c']))

    def test_a_job_that_clang_planned_itself_stays_as_it_is(self):
        words = ['-cc1', '-triple', 'arm64-apple-ios16.4-simulator', '-x', 'c++', 'a.cpp']
        self.assertEqual(self.front.told(words), words)

    def test_words_after_two_dashes_are_files(self):
        told = self.front.told([*SIMULATOR, '-c', '--', 'a.cpp'])
        self.assertEqual(told[told.index('--'):], ['--', 'a.cpp'])


@unittest.skipUnless((KIT / 'swift/usr/bin/clang++').is_file(), 'BKIT_PREFIX names no kit')
class LikeApple(support.Case):
    """What the kit's own clang makes of a source. The expected names and calls are those of a library that Xcode's clang compiled."""
    def made(self, name, text, *words):
        out = self.dir / (name + '.ll')
        self.run_tool(KIT / 'swb/bin' / ('fl-clang++' if name.endswith('.cpp') else 'fl-clang'), *SIMULATOR, '-isysroot', '/', '-w', '-O1', '-S', '-emit-llvm', *words, self.file(name, text), '-o', out)
        return out.read_text()

    def test_names_and_arguments(self):
        made = self.made('a.cpp', """struct Part { const char *start; long length; Part(Part &) = default; Part(const Part &) = default; };
int letters(Part part); Part title();
template <class T> concept Number = requires(T number) { number + number; };
template <Number T> T twice(T number); extern template int twice(int number);
int all() { return letters(title()) + twice(2); }""", '-std=c++20')
        self.assertIn('@_Z5twiceIiET_S0_(', made)
        self.assertRegex(made, r'declare void @_Z5titlev\(ptr [^)]*sret')
        self.assertRegex(made, r'declare .*@_Z7letters4Part\(ptr ')

    def test_a_function_without_its_return_and_a_cast_and_delete(self):
        self.assertNotIn('unreachable', self.made('b.cpp', 'int find(int x) { x++; }'))
        made = self.made('c.cpp', """struct Base { virtual ~Base(); }; struct Last final : Base { virtual void own(); };
Last *cast(Base *base) { return dynamic_cast<Last *>(base); } void remove(int *number) { delete number; }""")
        self.assertIn('@__dynamic_cast', made)
        self.assertIn('@_ZdlPv(', made)

    def test_a_variable_that_two_c_files_share(self):
        self.assertIn('@shared = common ', self.made('d.c', 'int shared;'))
        self.assertNotIn('common', self.made('e.c', 'int shared;', '-fno-common'))


class ForScripts(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.real = {name: self.stand_in(self.tools / 'swift/usr/bin' / name) for name in ('clang', 'clang++')}

    def call(self, *words, name='clang', **env):
        env = {'SDKROOT': '', 'IPHONEOS_DEPLOYMENT_TARGET': '', **env}
        self.run_tool(self.tools / 'swb/script-bin' / name, *words, env=env)
        said = self.said(self.real['clang++' if name in ('clang++', 'c++') else 'clang'])[-1]
        return [word for word in said if word not in support.load('swb/bin/fl-clang', 'front').LIKE_APPLE]

    def test_in_a_build_it_compiles_for_the_app(self):
        for name in ('clang', 'cc', 'clang++', 'c++'):
            words = self.call('-c', 'a.c', name=name, SDKROOT='/sdk', IPHONEOS_DEPLOYMENT_TARGET='16.0')
            self.assertEqual(words[:4], ['-target', 'arm64-apple-ios16.0-simulator', '-isysroot', '/sdk'])
            self.assertNotIn('-fuse-ld=lld', words)
        self.assertIn('--ld-path=%s' % (self.tools / 'swb/bin/ld64'), self.call('a.o', '-o', 'x', SDKROOT='/sdk'))

    def test_without_the_sdk_it_compiles_for_this_machine(self):
        self.assertEqual(self.call('-c', 'host.c', '-o', 'host.o'), ['-c', 'host.c', '-o', 'host.o'])
        words = ['-target', 'aarch64-unknown-linux-gnu', '-isysroot', '/x', '-c', 'x.c']
        self.assertEqual(self.call(*words, SDKROOT='/sdk'), words)

    def test_a_link_with_options_of_linux_is_for_this_machine(self):
        for option in ('-Wl,--as-needed', '-Wl,-z,relro,-z,now', '-Wl,--version-script=/x', '-lgcc_s', '-fuse-ld=gold'):
            words = ['main.o', option, '-o', 'build-script']
            self.assertEqual(self.call(*words, name='cc', SDKROOT='/sdk'), words)
        self.assertIn('-target', self.call('a.o', '-Wl,-dead_strip', '-lz', '-o', 'x', SDKROOT='/sdk'))
        self.assertIn('arm64-apple-ios16.0-simulator', self.call('-target', 'arm64-apple-ios16.0-simulator', 'a.o', '-lgcc', '-o', 'x', SDKROOT='/sdk'))

    def test_a_library_of_a_mac_is_for_the_app(self):
        words = self.call('-x', 'c', '-', '-dynamiclib', '-o', 'Stub', '-install_name', '@rpath/A.framework/A')
        self.assertEqual(words[:4], ['-target', 'arm64-apple-ios-simulator', '-isysroot', str((self.tools / 'sdk/default/SDK').resolve())])
        self.assertIn('--ld-path=%s' % (self.tools / 'swb/bin/ld64'), words)

    def test_the_same_processor_twice(self):
        """React Native's script for glog ends with CXX="$CXX:-$CC", so its compiler for C++ is the one for C with all its words once more."""
        words = self.call('-arch', 'arm64', '-isysroot', '/sdk:-/kit/cc', '-arch', 'arm64', '-isysroot', '/sdk', '-c', 'a.cpp', name='cc')
        self.assertEqual(words[:8], ['-target', 'arm64-apple-ios-simulator', '-isysroot', '/sdk:-/kit/cc', '-isysroot', '/sdk', '-c', 'a.cpp'])
        self.assertNotIn('-arch', words)
        done = self.run_tool(self.tools / 'swb/script-bin/cc', '-arch', 'arm64', '-arch', 'x86_64', '-c', 'a.c', code=1)
        self.assertIn('one -arch at a time', done.stderr)

    def test_in_a_build_for_a_real_iphone_it_compiles_for_one(self):
        sdk = str(self.sdk('iPhoneOS.sdk', 'iPhoneOS'))
        build = {'SDKROOT': sdk, 'IPHONEOS_DEPLOYMENT_TARGET': '16.0'}
        self.assertEqual(self.call('-c', 'a.c', **build)[:4], ['-target', 'arm64-apple-ios16.0', '-isysroot', sdk])
        self.assertEqual(self.call('-arch', 'arm64', '-miphoneos-version-min=15.1', '-c', 'a.c', **build)[:4], ['-target', 'arm64-apple-ios15.1', '-isysroot', sdk])
        self.assertEqual(self.call('-target', 'arm64e-apple-ios17.0', '-c', 'a.c', **build)[:2], ['-isysroot', sdk])
        # a command in it that names the simulator is for the simulator, with the kit's SDK for it
        words = self.call('-target', 'arm64-apple-ios17.0-simulator', '-c', 'a.c', **build)
        self.assertEqual(words[:2], ['-isysroot', str((self.tools / 'sdk/default/SDK').resolve())])

    def test_the_command_can_name_the_simulator_itself(self):
        words = self.call('-x', 'c', '-arch', 'arm64', 's.c', '-dynamiclib', '-miphonesimulator-version-min=13.0', '-isysroot', '/sdk', '-o', 'App')
        self.assertIn('arm64-apple-ios13.0-simulator', words)
        self.assertIn('-fuse-ld=lld', words)
        self.assertEqual(words.count('-isysroot'), 1)
        self.assertNotIn('-arch', words)
        words = self.call(*SIMULATOR, '-c', 'o.c')
        self.assertEqual(words.count('-target'), 1)
        self.assertEqual(words[words.index('-isysroot') + 1], str((self.tools / 'sdk/default/SDK').resolve()))
        self.assertNotIn('-isysroot', self.call('-target', 'arm64-apple-macos14', '-c', 'm.c'))


class Swiftc(support.Case):
    """A script that calls the Swift compiler by hand, as the build hooks of Dart packages do"""

    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.ours, self.open = self.stand_in(self.tools / 'bin/bkit', 'import os; print(os.environ.get("BKIT_TARGET"))'), self.stand_in(self.tools / 'swift/usr/bin/swiftc')

    def test_for_the_simulator_it_gets_what_the_build_gives(self):
        words = ['-emit-library', '-sdk', '/x/iPhoneSimulator.sdk', '-target', 'arm64-apple-ios15.0-simulator', '-o', 'lib.dylib', 'a file.swift']
        done = self.run_tool(self.tools / 'swb/bin/xcrun', '--sdk', 'iphonesimulator', 'swiftc', *words)
        self.assertEqual((self.said(self.ours), self.said(self.open)), ([['swiftc', *words]], []))
        self.assertEqual(done.stdout.strip(), 'arm64-apple-ios15.0-simulator')

    def test_for_anything_else_it_is_the_open_compiler(self):
        for words in (['tool.swift'], ['-target', 'aarch64-unknown-linux-gnu', 'a.swift'], ['-target', 'arm64-apple-ios15.0', 'a.swift'], []):
            with self.subTest(words=words):
                self.run_tool(self.tools / 'swb/script-bin/swiftc', *words)
                self.assertEqual(self.said(self.open)[-1], words)
        self.assertEqual(self.said(self.ours), [])


class Xcrun(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.xcrun = self.tools / 'swb/bin/xcrun'

    def call(self, *words, code=0, **env):
        done = self.run_tool(self.xcrun, *words, code=code, env={'SDKROOT': '', **env})
        return done.stdout.strip() if code == 0 else done.stderr

    def test_the_kits_sdk_unless_the_build_names_one(self):
        path = self.call('--sdk', 'iphonesimulator', '--show-sdk-path')
        self.assertTrue(path.endswith('kit/sdk/default/SDK'), path)
        self.assertEqual(self.call('--show-sdk-path', SDKROOT='/other.sdk'), '/other.sdk')
        self.assertEqual(self.call('--show-sdk-version'), '27.3')
        self.assertEqual(self.call('--show-sdk-build-version'), '24A1')
        self.assertTrue(self.call('--show-sdk-platform-path').endswith('iPhoneSimulator.platform'))
        self.assertRegex(self.call('--version'), r'xcrun version \d+\.\d+\.\d+')

    def test_another_sdk_is_an_error(self):
        for name in ('iphoneos', 'macosx', 'watchsimulator'):
            self.assertIn('SDK "%s" cannot be located' % name, self.call('--sdk', name, '--show-sdk-path', code=1))        # the words and the status that Dart's build hooks wait for

    def test_the_sdk_of_an_iphone_when_it_is_here(self):
        phone = self.sdk('iPhoneOS.sdk', 'iPhoneOS')
        self.assertIn('setup.sh takes that of the iPhone too', self.call('--sdk', 'iphoneos', '--show-sdk-path', code=1))
        (self.tools / 'sdk/iphoneos27.3').mkdir()
        (self.tools / 'sdk/iphoneos27.3/SDK').symlink_to(phone)
        (self.tools / 'sdk/iphone').symlink_to('iphoneos27.3')
        there, simulator = str(self.tools / 'sdk/iphone/SDK'), str(self.tools / 'sdk/default/SDK')
        self.assertEqual(self.call('--sdk', 'iphoneos', '--show-sdk-path'), there)
        self.assertEqual(self.call('--sdk', 'iphoneos27.3', '--show-sdk-version'), '27.3')
        self.assertEqual(self.call('--show-sdk-path'), simulator, 'without a name it stays the simulator')
        # in a build for an iPhone the other way round
        self.assertEqual(self.call('--show-sdk-path', SDKROOT=str(phone)), str(phone))
        self.assertEqual(self.call('--sdk', 'iphoneos', '--show-sdk-path', SDKROOT=str(phone)), str(phone))
        self.assertEqual(self.call('--sdk', 'iphonesimulator', '--show-sdk-path', SDKROOT=str(phone)), simulator)
        self.stand_in(self.tools / 'swb/script-bin/clang', 'import os; print(os.environ["SDKROOT"])')
        self.assertEqual(self.call('--sdk', 'iphonesimulator', 'clang', '-c', 'a.c', SDKROOT=str(phone)), simulator)
        self.assertEqual(self.call('clang', '-c', 'a.c', SDKROOT=str(phone)), str(phone))

    def test_while_pods_are_installed_the_simulator_stands_in(self):
        """the words of glog's script, which has no platform then"""
        pods = {'FL_IPHONE_SDK': 'simulator'}
        self.assertEqual(self.call('-find', '-sdk', 'iphoneos', 'cc', **pods), str(self.tools / 'swb/script-bin/cc'))
        self.assertEqual(self.call('-sdk', 'iphoneos', '--show-sdk-path', **pods), self.call('--show-sdk-path'))
        self.assertIn('macosx', self.call('--sdk', 'macosx', '--show-sdk-path', code=1, **pods))

    def test_a_tool_that_reads_no_sdk_runs_for_a_real_iphone_too(self):
        lipo = self.stand_in(self.tools / 'swb/bin/lipo')
        self.call('--sdk', 'iphoneos', 'lipo', '-info', 'a')
        self.assertEqual(self.said(lipo), [['-info', 'a']])
        self.assertEqual(self.call('-sdk', 'iphoneos', '-find', 'lipo'), str(lipo))
        self.assertIn('iphoneos', self.call('--sdk', 'iphoneos', 'clang', '-c', 'a.c', code=1))

    def test_tools_come_from_the_kit(self):
        self.stand_in(self.tools / 'llvm23/bin/llvm-nm')
        self.assertEqual(self.call('--find', 'nm'), str(self.tools / 'llvm23/bin/llvm-nm'))
        other = self.stand_in(self.tools / 'llvm18/bin/llvm-otool')
        self.assertEqual(self.call('--find', 'otool'), str(other))
        self.assertEqual(self.call('-f', 'clang'), str(self.tools / 'swb/script-bin/clang'))
        self.assertEqual(self.call('--find', 'actool'), str(self.tools / 'swb/bin/actool'))

    def test_a_tool_for_the_machine_that_builds(self):
        self.file('host/swift', '#!/bin/sh\necho "swift SDKROOT=${SDKROOT:-unset} $*"\n').chmod(0o755)
        path = '%s:%s:/usr/bin:/bin' % (self.xcrun.parent, self.dir / 'host')
        self.assertEqual(self.call('--sdk', 'macosx', 'swift', 'Tools/Gen.swift', SDKROOT='/sdk', PATH=path), 'swift SDKROOT=unset Tools/Gen.swift')

    def test_a_tool_of_the_kit_is_told_the_sdk(self):
        self.stand_in(self.tools / 'llvm23/bin/llvm-nm', 'import os; print(os.environ["SDKROOT"])')
        self.assertEqual(self.call('nm', SDKROOT='/other.sdk'), '/other.sdk')
        done = self.run_tool('env', '-u', 'SDKROOT', self.xcrun, '--sdk', 'iphonesimulator', 'nm')
        self.assertEqual(done.stdout.strip(), self.call('--show-sdk-path'))

    def test_a_tool_that_is_nowhere_fails_as_on_a_mac(self):
        self.assertIn('unable to find utility "xcresulttool", not a developer tool or in PATH', self.call("xcresulttool", "get", code=72))


if __name__ == '__main__':
    unittest.main()
