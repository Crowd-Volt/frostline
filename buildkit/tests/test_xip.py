"""The SDKs of iOS out of an Xcode download: toolchain/lib/xip_sdk.py, with archives that are made here."""
import hashlib
import json
import lzma
import os
import stat
import struct
import sys
import tracemalloc
import zlib

from support import ROOT, Case, load, unittest

xip_sdk = load('toolchain/lib/xip_sdk.py')
IN, IPHONE = ('./Xcode.app/' + xip_sdk.SDK % (one, one) for one in ('iPhoneSimulator', 'iPhoneOS'))
SETTINGS = json.dumps({'CanonicalName': 'iphonesimulator27.3', 'Version': '27.3'}).encode()


def entry(name, data=b'', mode=stat.S_IFREG | 0o644, inode=0, links=1):
    name = name.encode() + b'\0'
    return b'070707' + b'%06o' * 7 % (1, inode, mode, 0, 0, links, 0) + b'%011o%06o%011o' % (1700000000, len(name), len(data)) + name + data


def folder(name):
    return entry(name, mode=stat.S_IFDIR | 0o755)


def link(name, target):
    return entry(name, target.encode(), stat.S_IFLNK | 0o755)


def xip(entries, chunk=300, damage=lambda content: content, table=lambda text: text):
    """The bytes of a .xip whose Content holds ENTRIES"""
    archive = b''.join(entries) + entry('TRAILER!!!')
    content = b'pbzx' + struct.pack('>Q', 1 << 24)
    for at in range(0, len(archive), chunk):
        piece = archive[at:at + chunk]
        packed = lzma.compress(piece, lzma.FORMAT_XZ)
        packed = packed if len(packed) < len(piece) else piece          # Apple stores a chunk as it is when packing makes it no smaller
        content += struct.pack('>QQ', len(piece), len(packed)) + packed
    text = table('<xar><toc><checksum style="sha1"><size>20</size><offset>0</offset></checksum><file id="1"><name>Metadata</name></file><file id="2"><name>Content</name><data>'
                 '<archived-checksum style="sha1">%s</archived-checksum><size>%d</size><offset>20</offset></data></file></toc></xar>' % (hashlib.sha1(content).hexdigest(), len(content))).encode()
    packed = zlib.compress(text)
    return struct.pack('>4sHHQQI', b'xar!', 28, 1, len(packed), len(text), 1) + packed + hashlib.sha1(packed).digest() + damage(content)


class Xip(Case):
    def take(self, entries, wanted=('iPhoneSimulator',), **how):
        self.file('Xcode.xip', xip(entries, **how))
        return xip_sdk.install(str(self.dir / 'Xcode.xip'), str(self.dir / 'out'), wanted)

    def test_only_the_sdk_is_taken(self):
        made = self.take([folder('./Xcode.app'), entry('./Xcode.app/Contents/Info.plist', b'x' * 900), folder(IN[:-1]), entry(IN + 'SDKSettings.json', SETTINGS),
                          entry(IN + 'usr/include/a.h', b'int a;\n'), entry(IN + 'usr/bin/tool', b'#!', stat.S_IFREG | 0o755), link(IN + 'usr/include/b.h', 'a.h'),
                          entry(IPHONE + 'SDKSettings.json', b'{}'),
                          entry(IN.replace('iPhoneSimulator.sdk/', 'iPhoneSimulator.sdk-other'), b'')])
        sdk = self.dir / 'out/iPhoneSimulator.sdk'
        self.assertEqual(made, [{'sdk': 'iphonesimulator27.3', 'version': '27.3', 'files': 4, 'xip': 'Xcode.xip'}])
        self.assertEqual(sorted(str(one.relative_to(sdk)) for one in sdk.rglob('*') if not one.is_dir()), ['SDKSettings.json', 'usr/bin/tool', 'usr/include/a.h', 'usr/include/b.h'])
        self.assertEqual(os.readlink(sdk / 'usr/include/b.h'), 'a.h')
        self.assertEqual([oct((sdk / one).stat().st_mode & 0o777) for one in ('usr/bin/tool', 'usr/include/a.h')], ['0o755', '0o644'])
        self.assertEqual(sorted(os.listdir(self.dir / 'out')), ['from.json', 'iPhoneSimulator.sdk'])

    def test_the_files_for_tests_come_along(self):
        top, sdk = './Xcode.app/' + xip_sdk.TOP, entry(IN + 'SDKSettings.json', SETTINGS)
        made = self.take([sdk, entry(top + 'Library/Frameworks/XCTest.framework/XCTest', b'code'), link(top + 'Library/Frameworks/XCTest.framework/a', 'XCTest'), entry(top + 'usr/lib/libXCTestSwiftSupport.dylib', b'more'),
                          entry(top + 'Applications/Simulator.app/x', b'no'), entry(top + 'Library2/x', b'no')])
        tests = self.dir / 'out/tests'
        self.assertEqual(sorted(str(one.relative_to(tests)) for one in tests.rglob('*') if not one.is_dir()),
                         ['Library/Frameworks/XCTest.framework/XCTest', 'Library/Frameworks/XCTest.framework/a', 'usr/lib/libXCTestSwiftSupport.dylib'])
        self.assertEqual(made[0]['files'], 1, 'those of the SDK')
        self.assertEqual([xip_sdk.stays('tests/usr/lib/a', target) for target in ('../b', '../../../iPhoneSimulator.sdk/b', '../../../../b')], [True, False, False])
        with self.assertRaisesRegex(xip_sdk.Refused, 'leads out'):
            self.take([sdk, link(top + 'usr/lib/a', '../../../iPhoneSimulator.sdk/SDKSettings.json')])
        self.assertTrue((tests / 'usr/lib/libXCTestSwiftSupport.dylib').is_file())
        self.take([sdk])
        self.assertFalse(tests.exists(), 'they would be of another Xcode than the SDK')
        self.take([entry(IPHONE + 'SDKSettings.json', SETTINGS.replace(b'simulator', b'os')), entry(top + 'usr/lib/a', b'no')], ('iPhoneOS',))
        self.assertFalse(tests.exists(), 'nobody asked for the simulator')

    def test_that_of_the_iphone_too(self):
        """Both come out of one reading of the file, and a link of one cannot lead into the other"""
        whole = [entry(IN + 'SDKSettings.json', SETTINGS), entry(IN + 'usr/a.h', b'1'), entry(IPHONE + 'SDKSettings.json', SETTINGS.replace(b'simulator', b'os')), entry(IPHONE + 'usr/a.h', b'2')]
        made = self.take([*whole, link(IPHONE + 'usr/b.h', 'a.h')], ('iPhoneSimulator', 'iPhoneOS'))
        self.assertEqual([(one['sdk'], one['files']) for one in made], [('iphonesimulator27.3', 2), ('iphoneos27.3', 3)])
        self.assertEqual([(self.dir / 'out' / one).read_bytes() for one in ('iPhoneSimulator.sdk/usr/a.h', 'iPhoneOS.sdk/usr/a.h', 'iPhoneOS.sdk/usr/b.h')], [b'1', b'2', b'2'])
        with self.assertRaisesRegex(xip_sdk.Refused, 'leads out of the SDK'):
            self.take([*whole, link(IPHONE + 'usr/b.h', '../../iPhoneSimulator.sdk/usr/a.h')], ('iPhoneSimulator', 'iPhoneOS'))
        with self.assertRaisesRegex(xip_sdk.Refused, 'no SDK for an iPhone in this archive'):
            self.take(whole[:2], ('iPhoneSimulator', 'iPhoneOS'))
        self.assertTrue((self.dir / 'out/iPhoneOS.sdk/usr/b.h').is_file(), 'the ones from before stay')

    def test_setup_takes_the_ones_that_it_was_asked_for(self):
        old = SETTINGS.replace(b'27.3', b'26.5')                # too old for this Swift, so that setup.sh ends there
        self.file('Xcode.xip', xip([entry(IN + 'SDKSettings.json', old), entry(IPHONE + 'SDKSettings.json', old.replace(b'simulator', b'os'))]))
        self.file('bin/uname', '#!/bin/sh\n[ "$1" = -s ] && echo Linux || echo aarch64\n').chmod(0o755)
        for more, taken in (([], ['iPhoneSimulator.sdk']), (['--iphone'], ['iPhoneOS.sdk', 'iPhoneSimulator.sdk'])):
            done = self.run_tool('bash', ROOT / 'toolchain/setup.sh', '--from-xip', self.dir / 'Xcode.xip', '--prefix', self.dir / 'kit', '--accept-sdk-notice', *more, code=2,
                                 env={'HOME': str(self.dir), 'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH'])})
            self.assertIn('needs an iOS 27 SDK, this one is 26.5', done.stderr)
            self.assertEqual(sorted(one for one in os.listdir(self.dir / 'kit-sdk') if one.endswith('.sdk')), taken)

    def test_one_file_with_several_names(self):
        self.take([entry(IN + 'SDKSettings.json', SETTINGS), entry(IN + 'a', inode=7, links=2), entry(IN + 'b', b'bytes', inode=7, links=2), entry(IN + 'empty')])
        sdk = self.dir / 'out/iPhoneSimulator.sdk'
        self.assertEqual([(sdk / one).read_bytes() for one in ('a', 'b', 'empty')], [b'bytes', b'bytes', b''])

    def refused(self, why, entries, **how):
        with self.assertRaisesRegex(xip_sdk.Refused, why):
            self.take(entries, **how)
        self.assertEqual(os.listdir(self.dir / 'out'), [], 'something was left')

    def test_a_name_that_leads_elsewhere(self):
        self.refused('leads elsewhere', [entry(IN + '../../x', b'x')])
        self.assertFalse((self.dir / 'x').exists())

    def test_links(self):
        for target in ('/etc/passwd', '../../x', ''):
            with self.subTest(target):
                self.refused('leads out of the SDK', [entry(IN + 'SDKSettings.json', SETTINGS), link(IN + 'usr/a', target)])

    def test_links_one_through_another(self):
        self.refused('leads out of the SDK', [entry(IN + 'SDKSettings.json', SETTINGS), entry(IN + 'a/b/c/f', b'x'), link(IN + 'd', 'a/b/c'), link(IN + 'a/b/c/up', '../../..'),
                                              link(IN + 'far', 'd/up/x/../../../y')])

    def test_a_chunk_that_grows(self):
        stored = lzma.compress(bytes(20_000_000), lzma.FORMAT_XZ, preset=0)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaisesRegex(xip_sdk.Refused, 'another size than it says'):
            xip_sdk.unpacked(0, 1000, stored)
        self.assertLess(tracemalloc.get_traced_memory()[1], 5_000_000, 'it is not unpacked to its end')

    def test_a_name_that_is_there_twice(self):
        self.refused('twice', [entry(IN + 'usr/a', b'x'), entry(IN + 'usr/a', b'y')])
        self.refused('twice', [link(IN + 'usr/a', 'b'), entry(IN + 'usr/a', b'y')])

    def test_what_is_no_file(self):
        self.refused('device or a pipe', [entry(IN + 'pipe', mode=stat.S_IFIFO | 0o644)])

    def test_a_damaged_download(self):
        whole = [entry(IN + 'SDKSettings.json', SETTINGS), entry(IN + 'a', os.urandom(900))]
        self.refused('does not match its checksum', whole, damage=lambda content: content[:-40] + bytes([content[-40] ^ 1]) + content[-39:])
        self.refused('ends inside|complete', whole, damage=lambda content: content[:-100])

    def test_a_table_that_is_not_right(self):
        whole = [entry(IN + 'SDKSettings.json', SETTINGS)]
        self.refused('damaged', whole, table=lambda text: '<!DOCTYPE a [<!ENTITY b "c">]>' + text)
        self.refused('names no Content', whole, table=lambda text: text.replace('Content<', 'Other<'))

    def test_an_archive_without_the_sdk(self):
        self.refused('no iOS simulator SDK', [entry('./Xcode.app/Contents/Info.plist', b'x')])

    def test_the_old_one_stays_until_the_new_one_is_whole(self):
        self.take([entry(IN + 'SDKSettings.json', SETTINGS)])
        with self.assertRaises(xip_sdk.Refused):
            self.take([entry(IN + 'SDKSettings.json', b'{}')])
        self.assertEqual((self.dir / 'out/iPhoneSimulator.sdk/SDKSettings.json').read_bytes(), SETTINGS)

    def test_the_command(self):
        path = self.file('page.xip', b'<html>sign in first</html>' * 9)
        said = self.run_tool(sys.executable, '-I', ROOT / 'toolchain/lib/xip_sdk.py', path, self.dir / 'out', code=1)
        self.assertIn('this is not a .xip', said.stderr)
        self.assertNotIn('Traceback', said.stderr)


if __name__ == '__main__':
    unittest.main()
