"""canon4.37.8: the runtime unpack mode. stream-APFS is the default; the DMG route is one flag or variable away, and the
setup record names what was asked for and by whom (unpack_mode_asked feeds prov['unpack_mode'])."""
import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_setup as S  # noqa: E402


def ns(**kw):
    return argparse.Namespace(stream_apfs=kw.get('stream', False), no_stream_apfs=kw.get('no', False))


class UnpackModeDefault(unittest.TestCase):
    def asked(self, env=None, **kw):
        clean = {k: v for k, v in os.environ.items() if k not in ('FROSTLINE_STREAM_APFS', 'FROSTLINE_NO_STREAM_APFS')}
        clean.update(env or {})
        with mock.patch.dict(os.environ, clean, clear=True):
            return S.unpack_mode_asked(ns(**kw))

    def test_default_is_stream_apfs(self):
        self.assertEqual(self.asked(), ('stream-apfs', 'default'))

    def test_flag_and_variables_take_the_dmg_route(self):
        self.assertEqual(self.asked(no=True), ('dmg', '--no-stream-apfs'))
        self.assertEqual(self.asked(env={'FROSTLINE_NO_STREAM_APFS': '1'}), ('dmg', 'FROSTLINE_NO_STREAM_APFS'))
        self.assertEqual(self.asked(env={'FROSTLINE_STREAM_APFS': '0'}), ('dmg', 'FROSTLINE_STREAM_APFS=0'))

    def test_no_wins_over_the_old_opt_in(self):
        self.assertEqual(self.asked(no=True, stream=True)[0], 'dmg')
        self.assertEqual(self.asked(stream=True), ('stream-apfs', '--stream-apfs'))
        self.assertEqual(self.asked(env={'FROSTLINE_STREAM_APFS': '1'}), ('stream-apfs', 'FROSTLINE_STREAM_APFS=1'))

    def test_layout_gate_follows_the_asked_mode(self):
        clean = {k: v for k, v in os.environ.items() if k not in ('FROSTLINE_STREAM_APFS', 'FROSTLINE_NO_STREAM_APFS')}
        with mock.patch.dict(os.environ, clean, clear=True):
            self.assertEqual(S.apfs_layout({}, None, ns(no=True)), (None, 'off (--no-stream-apfs)'))
            self.assertEqual(S.apfs_layout({}, None, ns()), (None, 'no layout for this build'))   # default: past the switch

    def test_installer_passes_the_flag(self):
        t = (Path(__file__).resolve().parents[2] / 'kit' / 'install.sh').read_text()
        self.assertIn('--no-stream-apfs) NO_STREAM_APFS=1 ;;', t)
        self.assertIn('$([ "$NO_STREAM_APFS" = 1 ] && echo --no-stream-apfs)', t)


if __name__ == '__main__':
    unittest.main()
