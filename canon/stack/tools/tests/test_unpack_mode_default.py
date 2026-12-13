"""APFS setup uses a DMG when it cannot verify a streaming layout."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_fetch as S
import frostline_setup as setup


class UnpackModeDefault(unittest.TestCase):
    def test_missing_layout_uses_dmg(self):
        self.assertEqual(S.apfs_layout({}), (None, 'no layout for this build'))

    def test_layout_with_wrong_digest_uses_dmg(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(S, 'SETUP_DATA', Path(folder)):
            (Path(folder) / 'layout').write_bytes(b'wrong layout')
            row = {'apfs_layout': 'layout', 'apfs_layout_sha256': '0' * 64}
            self.assertEqual(S.apfs_layout(row), (None, 'layout file differs from its pin'))

    def test_layout_and_pin_come_from_setup_data(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(S, 'SETUP_DATA', Path(folder)), \
                patch.object(setup, 'SETUP_DATA', Path(folder)):
            pinned = Path(folder) / 'layout'
            alternate = Path(folder) / 'alternate'
            pinned.write_bytes(b'pinned layout')
            alternate.write_bytes(b'other layout')
            (Path(folder) / 'manifest').write_bytes(b'manifest')   # the layout route checks every file against it
            row = {'apfs_layout': pinned.name, 'apfs_layout_sha256': hashlib.sha256(pinned.read_bytes()).hexdigest(),
                   'manifest': 'manifest'}
            with patch.dict(os.environ, {
                'FROSTLINE_APFS_LAYOUT': str(alternate),
                'FROSTLINE_APFS_LAYOUT_SHA256': hashlib.sha256(alternate.read_bytes()).hexdigest(),
            }), patch('frostline_apfs.Layout') as layout:
                self.assertIs(S.apfs_layout(row)[0][1], layout.return_value)
                layout.assert_called_once_with(b'pinned layout')
                pinned.write_bytes(b'changed layout')
                self.assertEqual(S.apfs_layout(row), (None, 'layout file differs from its pin'))
