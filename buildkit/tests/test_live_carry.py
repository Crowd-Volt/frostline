"""The copy of an app that carries the helper."""
import json
import os
import plistlib
import struct
import tempfile
import unittest
from pathlib import Path

from support import load

flb = load('flb')
carry = flb.ours('live.carry')
UIKIT, FOUNDATION, SWIFT = (b'/System/Library/Frameworks/%s.framework/%s' % (name, name) for name in (b'UIKit', b'Foundation', b'SwiftUI'))


def program(*paths, magic=0xFEEDFACF):
    commands = [struct.pack('<2I', 0x1B, 24) + b'u' * 16]
    for path in paths:
        size = (24 + len(path) + 8) // 8 * 8
        commands.append(struct.pack('<6I', 0xC, size, 24, 2, 0x10000, 0x10000) + path.ljust(size - 24, b'\0'))
    return struct.pack('<8I', magic, 0x100000C, 0, 2, len(commands), sum(map(len, commands)), 0x85, 0) + b''.join(commands) + b'the code' * 9


class TheProgram(unittest.TestCase):
    def names(self, data):
        return [path for *_, path in carry.loads(data)]

    def test_ours_stands_where_uikit_stood_and_nothing_moves(self):
        before = program(SWIFT, UIKIT, FOUNDATION)
        after = carry.carry(before)
        self.assertEqual(self.names(after), [SWIFT, carry.NAME, FOUNDATION])
        self.assertEqual(len(after), len(before))
        self.assertEqual([x[:3] for x in carry.loads(after)], [x[:3] for x in carry.loads(before)])
        at, size, offset, _ = carry.loads(before)[1]
        self.assertEqual((after[: at + offset], after[at + size :]), (before[: at + offset], before[at + size :]))

    def test_foundation_when_there_is_no_uikit(self):
        self.assertEqual(self.names(carry.carry(program(SWIFT, FOUNDATION))), [SWIFT, carry.NAME])

    def test_a_second_time_changes_nothing(self):
        once = carry.carry(program(UIKIT, FOUNDATION))
        self.assertEqual(carry.carry(once), once)

    def test_what_cannot_be_done_is_said(self):
        for data, why in ((program(SWIFT), 'neither UIKit nor Foundation'), (program(UIKIT, magic=0xBEBAFECA), 'thin')):
            with self.assertRaisesRegex(carry.CannotCarry, why):
                carry.carry(data)


class TheCopy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.app = self.root / 'products/Demo.app'
        (self.app / 'Frameworks').mkdir(parents=True)
        (self.app / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='Demo')))
        (self.app / 'Demo').write_bytes(program(SWIFT, UIKIT))
        (self.app / 'Demo').chmod(0o755)
        (self.app / 'words.txt').write_text('one')
        (self.app / 'link').symlink_to('words.txt')
        self.library = self.root / 'lib'
        self.library.write_bytes(b'\xcf\xfa\xed\xfe flb_live_redraw')
        self.card = dict(copy='1', key='secret', port=5)

    def copy(self):
        return carry.copy(self.app, self.root / 'live/Demo.app', self.library, self.card)

    def test_the_build_holds_nothing_of_it(self):
        before = {str(p): (p.read_bytes() if p.is_file() else '', p.lstat().st_mtime_ns) for p in sorted(self.app.rglob('*'))}
        made = self.copy()
        self.assertEqual({str(p): (p.read_bytes() if p.is_file() else '', p.lstat().st_mtime_ns) for p in sorted(self.app.rglob('*'))}, before)
        self.assertFalse(carry.carries(self.app))
        self.assertTrue(carry.carries(made))
        (self.app / 'words.txt').write_text('two')
        self.assertEqual((made / 'words.txt').read_text(), 'one', 'a later build does not reach into the app that runs')

    def test_the_helper_is_found_wherever_it_is(self):
        for name, data in (
            ('Demo', carry.carry(program(UIKIT))),
            ('Frameworks/Other', b'\xcf\xfa\xed\xfe..flb_live_redraw..'),
            ('FLBLive.json', b'{}'),
            ('FLBLive.dylib', b''),
        ):
            path = self.app / name
            kept = path.read_bytes() if path.exists() else None
            path.write_bytes(data)
            self.assertTrue(carry.carries(self.app), name)
            path.unlink() if kept is None else path.write_bytes(kept)
        self.assertFalse(carry.carries(self.app))

    def test_the_key_is_for_this_account_alone(self):
        self.addCleanup(os.umask, os.umask(0o002))
        made = self.copy()
        self.assertEqual((made.parent.stat().st_mode & 0o777, (made / 'FLBLive.json').stat().st_mode & 0o777), (0o700, 0o600))
        self.assertEqual(json.loads((made / 'FLBLive.json').read_text()), self.card)
        self.assertEqual(((made / 'Demo').stat().st_mode & 0o777, os.readlink(made / 'link')), (0o755, 'words.txt'))

    def test_the_next_copy_takes_nothing_of_the_last(self):
        made = self.copy()
        (made / 'old').write_text('')
        self.copy()
        self.assertFalse((made / 'old').exists())


if __name__ == '__main__':
    unittest.main()
