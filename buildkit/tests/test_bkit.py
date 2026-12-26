"""bkit: the flags it adds to the kit's compilers (toolchain/bkit, toolchain/lib/flags.sh)."""
import json
import shutil
import unittest
from pathlib import Path

import support


class Bkit(support.Case):
    def setUp(self):
        super().setUp()
        self.at = self.kit()
        self.bkit = self.at / 'bin/bkit'
        shutil.copy(support.ROOT / 'toolchain/bkit', self.bkit)
        self.env = {'HOME': str(self.dir / 'home'), 'XDG_CACHE_HOME': str(self.dir / 'home/.cache')}
        (self.dir / 'home').mkdir()
        self.linker = '--ld-path=%s/swb/bin/ld64' % self.at

    def words(self, tool, *args):
        self.run_tool(self.bkit, *args, env=self.env)
        return self.said(tool)[-1]

    def test_c_is_linked_by_the_kits_linker(self):
        clang = self.stand_in(self.at / 'swb/bin/fl-clang')
        linked = self.words(clang, 'clang', 'a.c', '-o', 'a')
        self.assertEqual([word for word in linked if word.startswith(('-fuse-ld', '--ld-path'))], ['-fuse-ld=lld', self.linker])      # else Ubuntu's ld, which knows no Mach-O
        self.assertIn(str(self.at / 'sdk/iphonesimulator27.3/libclang_rt.iossim.a'), linked)
        self.assertEqual(linked[-3:], ['a.c', '-o', 'a'])
        compiled = self.words(clang, 'clang', '-c', 'a.c')
        self.assertNotIn(self.linker, compiled)

    def test_swift_is_linked_by_it_too_and_a_module_alone_is_not_linked(self):
        swiftc = self.stand_in(self.at / 'swift/usr/bin/swiftc')
        linked = self.words(swiftc, 'swiftc', 'a.swift')
        self.assertIn(self.linker, linked)
        self.assertEqual(linked[linked.index('-fno-define-target-os-macros') - 1], '-Xcc', 'Swift would not see TARGET_OS_SIMULATOR')
        self.assertNotIn(self.linker, self.words(swiftc, 'swiftc', '-emit-module', 'a.swift'))
        self.assertIn(self.linker, self.words(swiftc, 'swiftc', '-emit-module', '-emit-library', 'a.swift'))

    def test_a_package_is_built_for_the_simulator_and_its_manifest_as_on_a_mac(self):
        seen = self.dir / 'seen.json'
        swift = self.stand_in(self.at / 'swift/usr/bin/swift', 'import os; json.dump(dict(os.environ), open(%r, "w"))' % str(seen))
        words = self.words(swift, 'spm', '--target-swiftc', '-DONLY_HERE', '--product', 'App')
        self.assertEqual(words[:3], ['build', '--build-system', 'native'])
        self.assertEqual(words[-2:], ['--product', 'App'])
        self.assertNotIn('-DONLY_HERE', words)                                      # it would reach macros and plugins, which run here
        toolset = json.loads(Path(words[words.index('--toolset') + 1]).read_text())
        self.assertLessEqual({'-DONLY_HERE', '-fno-define-target-os-macros'}, set(toolset['swiftCompiler']['extraCLIOptions']))
        for language, words in (('swiftCompiler', {'-Xcc', '-fclang-abi-compat=4.0'}), ('cCompiler', {'-fcommon'}), ('cxxCompiler', {'-fclang-abi-compat=4.0'})):
            self.assertLessEqual(words, set(toolset[language]['extraCLIOptions']), "not called as Apple's clang does it")
        env = json.loads(seen.read_text())
        self.assertEqual(env['SWIFT_EXEC_MANIFEST'], str(self.at / 'swb/manifest-swiftc'))
        self.assertEqual(env['SPM_CUDA'], '0')                                      # as in swb/packages.py

    def test_with_the_sdk_of_an_iphone_everything_is_made_for_one(self):
        swiftc, clang = self.stand_in(self.at / 'swift/usr/bin/swiftc'), self.stand_in(self.at / 'swb/bin/fl-clang')
        sdk = self.sdk('iPhoneOS.sdk', 'iPhoneOS')
        self.env['BKIT_SDK'] = str(sdk)
        for words in (self.words(swiftc, 'swiftc', 'a.swift'), self.words(clang, 'clang', 'a.c', '-o', 'a')):
            self.assertEqual(words[words.index('-target') + 1], 'arm64-apple-ios27.3')
            self.assertIn(str(sdk), words)
            self.assertIn(str(self.at / 'sdk/iphoneos27.3/libclang_rt.ios.a'), words)
            self.assertNotIn('-fixup_chains', words, 'an iPhone before iOS 13.4 reads none; the linker knows')
            self.assertNotIn('simulator', ' '.join(words).lower())

    def test_an_sdk_that_is_not_for_ios_is_refused(self):
        other = self.file('Other.sdk/SDKSettings.json', json.dumps({'CanonicalName': 'watchos27.3', 'Version': '27.3'})).parent
        done = self.run_tool(self.bkit, 'swiftc', 'a.swift', env=dict(self.env, BKIT_SDK=str(other)), code=1)
        self.assertIn('is no SDK for iOS', done.stderr)


if __name__ == '__main__':
    unittest.main()
