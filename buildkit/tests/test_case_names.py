"""swb/case_names.py: headers that are included by a name in another case."""
import contextlib
import io
import os
import shutil
import subprocess

from support import Case, load, unittest

CLANG = shutil.which('clang') or shutil.which('gcc')


class CaseNames(Case):
    def prepare(self, files, headers=(), project='src', groups=(), binaries=()):
        """What is in the folder after it was made for FILES of a project with GROUPS and a framework Kit that gives out HEADERS. Its package has BINARIES."""
        for name, text in files.items():
            self.file('%s/%s' % (project, name), text)
        tree = {'children': [{'type': 'group', 'children': [{'type': 'file', 'guid': 'F%d' % at, 'path': 'Sources/' + name} for at, name in enumerate(headers)]}, *groups]}
        build = [{'fileReference': 'F%d' % at, 'headerVisibility': 'public' if name != 'Own.h' else 'project'} for at, name in enumerate(headers)]
        objects = [{'type': 'project', 'contents': {'projectDirectory': str(self.dir / project), 'projectIsPackage': 'false', 'groupTree': tree}},
                   {'type': 'project', 'contents': {'projectDirectory': str(self.dir / 'package'), 'projectIsPackage': 'true', 'groupTree': {'type': 'group', 'children': [
                       {'type': 'group', 'path': '/', 'sourceTree': '<absolute>', 'children': [{'type': 'file', 'guid': 'B%d' % at, 'path': str(path)} for at, path in enumerate(binaries)]}]}}},
                   {'type': 'target', 'contents': {'productTypeIdentifier': 'com.apple.product-type.framework', 'productReference': {'name': 'Kit.framework'}, 'buildPhases': [{'buildFiles': build}]}}]
        self.folder, self.products, said = self.dir / 'work/case-names', self.dir / 'products', io.StringIO()
        with contextlib.redirect_stderr(said):
            load('swb/case_names.py').prepare(objects, self.dir / 'sdk', self.folder, self.products)
        self.said_there = said.getvalue()
        return {str(path.relative_to(self.folder)): path.read_text() for path in self.folder.rglob('*') if path.is_file()}

    def test_a_header_is_found_by_the_name_it_is_included_by(self):
        made = self.prepare({'App/main.m': '#import "myHeader.h"\n#include <lib/zip.h>\n#import "Exact.h"\n#import "nothing.h"\n#import "../up/case.h"\n', 'App/MyHeader.h': '', 'Lib/Zip.h': '',
                             'Exact.h': '', 'up/Case.h': '', 'b.swift': '// #import "exact.h"\n'})
        self.assertEqual(made, {'myHeader.h': '#include "%s/src/App/MyHeader.h"\n' % self.dir, 'lib/zip.h': '#include "%s/src/Lib/Zip.h"\n' % self.dir})
        self.assertIn('lib/zip.h, myHeader.h', self.said_there)

    def test_a_pod_that_lies_outside_of_the_project_is_looked_through_too(self):
        """As CocoaPods writes a pod of `:path =>`: Pods.xcodeproj names its files where they are, and Pods/Headers has links to the headers."""
        self.file('node_modules/react/React/Assert.h')
        self.file('node_modules/screens/ios/Convert.mm', '#import <react/Assert.h>\n#import "View.h"\n#import "extra.h"\n')
        self.file('node_modules/screens/ios/View.h')
        self.file('node_modules/screens/ios/Extra.h')
        self.file('node_modules/screens/android/not-named.cpp', '#include "view.h"\n')
        link = self.dir / 'Pods/Headers/Public/React-Core/React/Assert.h'
        link.parent.mkdir(parents=True)
        link.symlink_to(self.dir / 'node_modules/react/React/Assert.h')
        files = [{'type': 'file', 'guid': name, 'path': name} for name in ('Convert.mm', 'View.h', 'Extra.h', 'gone.h')]
        made = self.prepare({}, project='Pods', groups=[{'type': 'group', 'path': '../node_modules/screens', 'sourceTree': '<group>', 'children': [{'type': 'group', 'path': 'ios', 'children': files}]},
                                                        {'type': 'file', 'guid': 'SDK', 'path': 'usr/include/other.h', 'sourceTree': 'SDKROOT'}])
        self.assertEqual(made, {'react/Assert.h': '#include "%s/node_modules/react/React/Assert.h"\n' % self.dir, 'extra.h': '#include "%s/node_modules/screens/ios/Extra.h"\n' % self.dir})

    def test_nothing_is_guessed(self):
        made = self.prepare({'a.m': '#import "pair.h"\n#import "both.h"\n#if __has_include("maybe.h")\n#import "maybe.h"\n#endif\n', 'X/Pair.h': '', 'Y/PAIR.h': '',
                             'both.h': '', 'Both.h': '', 'Maybe.h': ''})
        self.assertEqual(made, {})
        self.assertIn('two do: pair.h', self.said_there)

    def test_names_are_compared_as_on_a_mac(self):
        made = self.prepare({'a.c': '#include "straße.h"\n#include "caf\u00e9.h"\n', 'STRASSE.h': '', 'Cafe\u0301.h': ''})
        self.assertEqual(list(made), ['caf\u00e9.h'])

    def test_the_folder_holds_what_is_needed_now(self):
        self.prepare({'a.m': '#import "x.h"\n#import "y.h"\n#import "sub/z.h"\n', 'X.h': '', 'Y.h': '', 'Sub/Z.h': ''})
        os.utime(self.folder / 'x.h', (1000, 1000))
        elsewhere = self.file('elsewhere', 'precious')
        (self.folder / 'y.h').unlink()
        (self.folder / 'y.h').symlink_to(elsewhere)
        made = self.prepare({'a.m': '#import "x.h"\n#import "y.h"\n'})
        self.assertEqual(sorted(made), ['x.h', 'y.h'])
        self.assertEqual((self.folder / 'x.h').stat().st_mtime, 1000, 'everything that includes it would be compiled again')
        self.assertEqual(elsewhere.read_text(), 'precious')
        self.assertFalse((self.folder / 'sub').exists())

    def test_the_sdks_two_modules(self):
        self.file('sdk/usr/include/dispatch/dispatch.h')
        self.assertEqual(self.prepare({}), {'Dispatch/Dispatch.h': '#include <dispatch/dispatch.h>\n'})
        self.assertEqual(self.said_there, '')

    def test_a_header_of_the_sdk_in_other_letters(self):
        for name in ('usr/include/Endian.h', 'usr/include/Block.h', 'usr/include/Both.h', 'usr/include/both.h', 'usr/include/CommonCrypto/CommonDigest.h', 'System/Library/Frameworks/UIKit.framework/Headers/UIKit.h'):
            self.file('sdk/' + name)
        small = {'endian.h': '#include <Endian.h>\n', 'block.h': '#include <Block.h>\n'}
        self.assertEqual((self.prepare({}), self.said_there), (small, ''), 'always there, since a package is not looked through')
        made = self.prepare({'a.m': '#include <endian.h>\n#import <uikit/UIKit.h>\n#import <UIKit/UIKit.h>\n#include <commoncrypto/commondigest.h>\n#include <ENDIAN.h>\n#include <nothing/UIKit.h>\n'})
        self.assertEqual(made, {**small, 'uikit/UIKit.h': '#include <UIKit/UIKit.h>\n', 'commoncrypto/commondigest.h': '#include <CommonCrypto/CommonDigest.h>\n', 'ENDIAN.h': '#include <Endian.h>\n'})
        self.assertIn(': ENDIAN.h, commoncrypto/commondigest.h, endian.h, uikit/UIKit.h\n', self.said_there)
        made = self.prepare({'a.c': '#include "endian.h"\n', 'Endian.h': ''}, project='own')
        self.assertEqual(made['endian.h'], '#include "%s/own/Endian.h"\n' % self.dir, "the project's own goes first, as on a Mac")

    def test_a_name_that_the_sdk_has_is_the_sdks(self):
        self.file('sdk/usr/include/string.h')
        self.assertEqual(self.prepare({'a.c': '#include <string.h>\n#ifdef _WIN32\n#include <windows.h>\n#endif\n', 'One/String.h': '', 'Two/String.h': '', 'One/Windows.h': '', 'Two/Windows.h': ''}), {})
        self.assertEqual(self.said_there, '')
        self.assertEqual(self.prepare({'a.c': '#include <string.h>\n', 'Two/String.h': ''}, project='second'), {})
        self.assertEqual(self.said_there, '')

    def test_a_framework_gives_a_header_out_under_that_name_too(self):
        made = self.prepare({'Kit.h': '#import <Kit/thing.h>\n#import <Kit/Kit.h>\n#import <Kit/own.h>\n#import <Kit/pair.h>\n#import <Other/thing.h>\n'}, ['Kit.h', 'Thing.h', 'Own.h', 'Pair.h', 'PAIR.h'])
        headers = self.products / 'Kit.framework/Headers'
        self.assertEqual({name: os.readlink(headers / name) for name in os.listdir(headers)}, {'thing.h': 'Thing.h'})
        self.assertFalse((self.products / 'Other.framework').exists())
        self.assertEqual(made, {})
        self.assertIn('two do: Kit/pair.h', self.said_there)

    def test_a_ready_made_framework_whose_name_is_written_in_other_capitals(self):
        made = self.prepare({'a.m': '#import <libzip/libzip.h>\n#import <LibZip/more.h>\n#import <LibZip/Deep/one.h>\n#import <libzip/none.h>\n#import <LibZip/LibZip.h>\n',
                             **{'Vendor/LibZip.xcframework/%s/LibZip.framework/Headers/%s' % (part, name): '' for part in ('ios-arm64', 'ios-arm64-simulator') for name in ('libzip.h', 'More.h', 'Deep/One.h')}})
        self.assertEqual(made, {'libzip/libzip.h': '#include <LibZip/libzip.h>\n', 'LibZip/more.h': '#include <LibZip/More.h>\n', 'LibZip/Deep/one.h': '#include <LibZip/Deep/One.h>\n',
                                'LibZip/LibZip.h': '#include <LibZip/libzip.h>\n'})

    def test_a_ready_made_framework_that_a_package_brings(self):
        """It lies where the packages are kept, so only the package's own project names it"""
        for name in ('Zip.xcframework/ios-arm64/Zip.framework/Headers/zip.h', 'Zip.xcframework/ios-arm64-simulator/Zip.framework/Headers/zip.h', 'Other.xcframework/ios-arm64/Other.framework/Headers/other.h'):
            self.file('artifacts/' + name)
        made = self.prepare({'a.c': '#include <zip/zip.h>\n#include <Zip/zip.h>\n#include <other/other.h>\n'}, binaries=[self.dir / 'artifacts/Zip.xcframework'])
        self.assertEqual(made, {'zip/zip.h': '#include <Zip/zip.h>\n'}, 'and not the one that no package of the project has')
        self.assertIn('zip/zip.h', self.said_there)

    def test_the_frameworks_of_packages_include_one_another(self):
        self.file('artifacts/Codec.xcframework/ios-arm64-simulator/Codec.framework/Headers/codec.h')
        self.file('artifacts/Format.xcframework/ios-arm64-simulator/Format.framework/Headers/format.h', '#include "codec/codec.h"\n#include "other/none.h"\n')
        self.assertEqual(self.prepare({'a.swift': 'import Format\n'}, binaries=[self.dir / 'artifacts' / name for name in ('Codec.xcframework', 'Format.xcframework')]),
                         {'codec/codec.h': '#include <Codec/codec.h>\n'})

    def test_two_ready_made_frameworks_of_nearly_one_name(self):
        made = self.prepare({'a.m': '#import <zip/zip.h>\n#import <Zip/zip.h>\n', 'One/Zip.framework/Headers/zip.h': '', 'Two/ZIP.framework/Headers/zip.h': ''})
        self.assertEqual(made, {})
        self.assertIn('two do: zip/zip.h', self.said_there)

    @unittest.skipUnless(CLANG and os.path.isfile('/usr/include/string.h'), 'no compiler on this machine')
    def test_a_header_of_the_system_goes_first(self):
        self.prepare({'String.h': '#error the project\'s String.h\n', 'Mine.h': 'extern int mine;\n', 'a.c': '#include <string.h>\n#include "mine.h"\nint f(void) { return mine; }\n'})
        self.assertEqual(sorted(os.listdir(self.folder)), ['mine.h', 'string.h'])
        done = subprocess.run([CLANG, '-fsyntax-only', '-idirafter', str(self.folder), str(self.dir / 'src/a.c')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == '__main__':
    unittest.main()
