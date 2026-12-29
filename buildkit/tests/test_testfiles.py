"""swb/testfiles.py: where Xcode's test files are looked for, and whether a copy of them is whole."""
import plistlib

from support import ROOT, Case, load, unittest

testfiles = load('swb/testfiles.py')


class TestFiles(Case):
    def copy(self, top):
        """Every file that a build reads, with nothing in it but the first bytes"""
        for one in {path for paths in testfiles.FILES.values() for path in paths}:
            name = one + ('/%s.swiftinterface' % testfiles.TRIPLE if one.endswith('.swiftmodule') else '/a' if one.endswith('.framework') else '')
            self.file(top + name, b'// text' if name.endswith(('.h', '.swiftinterface')) else testfiles.MACHO[0])
        return self.dir / top

    def test_every_folder_that_a_person_may_name(self):
        inside = 'Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/'
        self.copy(inside)
        for named in ('Xcode.app', inside, inside.removesuffix('Developer/')):
            self.assertEqual(testfiles.developer(self.dir / named), self.dir / inside.rstrip('/'), named)
        self.assertIsNone(testfiles.developer(self.dir))

    def test_a_copy_that_broke_off(self):
        whole = self.copy('files/')
        self.assertEqual(testfiles.missing(whole), {})
        for name, use in (('Library/Frameworks/XCTest.framework/Headers/XCTest.h', 'XCTest'), ('usr/lib/lib_TestingInterop.dylib', 'Swift Testing'), ('usr/lib/libXCTestBundleInject.dylib', 'tests inside of an app'),
                          ('usr/lib/XCTest.swiftmodule/%s.swiftinterface' % testfiles.TRIPLE, 'XCTest'), ('Library/Xcode/Agents/XCTRunner.app/XCTRunner', 'UI tests')):
            before = (whole / name).read_bytes()
            (whole / name).write_bytes(b'')
            self.assertEqual(list(testfiles.missing(whole)), [use], name)
            (whole / name).write_bytes(before)
        done = self.run_tool('python3', ROOT / 'swb/testfiles.py', whole)
        self.assertEqual(done.stdout.strip(), str(whole))
        (whole / 'usr/lib/libXCTestSwiftSupport.dylib').unlink()
        self.assertIn('Missing: usr/lib/libXCTestSwiftSupport.dylib (for XCTest)', self.run_tool('python3', ROOT / 'swb/testfiles.py', whole, code=1).stderr)

    def test_which_xcode(self):
        for code, version in (('2730', '27.3'), ('2660', '26.6'), ('2701', '27.0.1'), ('', None)):
            self.file('files/Library/Frameworks/XCTest.framework/Info.plist', plistlib.dumps({'DTXcode': code}))
            self.assertEqual(testfiles.version(self.dir / 'files'), version)
        self.assertIsNone(testfiles.version(self.dir))


if __name__ == '__main__':
    unittest.main()
