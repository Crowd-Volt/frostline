"""The streaming and file setup entry points only resolve ipsw for legacy AEA decryption."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

import frostline_setup as setup
import frostline_fetch as F


class SetupIpsw(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.cache = self.root / 'cache'
        self.data = self.root / 'setup'
        self.platform = 'linux-arm64'
        self.table = setup.load_tools_table()
        self.spec = self.table['tools']['ipsw']
        self.row = self.spec[self.platform]
        self.binary = b'fake ipsw executable'
        self.row['binary_sha256'] = hashlib.sha256(self.binary).hexdigest()
        self.archive = self.archive_for(self.binary)
        self.row['archive_sha256'] = hashlib.sha256(self.archive).hexdigest()
        self.dest = self.cache / 'tools/ipsw' / ('%s-%s' % (self.spec['version'], self.platform)) / 'ipsw'
        for module in (setup, F):   # the download route (frostline_fetch) holds its own names for the shared machinery
            self.enterContext(patch.object(module, 'SETUP_DATA', self.data))
            self.enterContext(patch.object(module, 'load_tools_table', return_value=self.table))
        self.enterContext(patch.object(setup, 'machine', return_value=self.platform))
        self.enterContext(patch.dict(os.environ, {'FROSTLINE_CACHE': str(self.cache)}))
        self.urlopen = self.enterContext(patch('urllib.request.urlopen', side_effect=self.response))

    @staticmethod
    def archive_for(data, member_type=tarfile.REGTYPE):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode='w:gz') as archive:
            member = tarfile.TarInfo('ipsw')
            member.mode = 0o777
            member.type = member_type
            if member_type == tarfile.REGTYPE:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
            else:
                member.linkname = '../outside'
                archive.addfile(member)
        return out.getvalue()

    def response(self, request, **_):
        self.assertEqual(request.full_url,
                         'https://github.com/blacktop/ipsw/releases/download/v3.1.742/ipsw_3.1.742_linux_arm64.tar.gz')
        self.assertFalse(self.dest.exists())
        return io.BytesIO(self.archive)

    def resolve(self):
        return setup.pinned_tool('ipsw', self.spec, self.cache)

    def run_cli(self, *args: str, expected_rc: int = 2):
        tools = self.table['tools']
        manifest = self.data / setup.BUILDS[setup.DEFAULT_KEY]['manifest']
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.touch()
        sevenz = self.data / 'vendor/7zip/7zzs'
        sevenz.parent.mkdir(parents=True)
        sevenz.write_bytes(b'fake 7zzs')
        sevenz.chmod(0o755)
        tools['7zip'][self.platform]['binary_sha256'] = setup.sha_file(sevenz)
        out = io.StringIO()
        with patch.object(F, 'apple_root', return_value=sevenz), patch.object(F, 'apple_ctx'), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(setup.main(['--json', '--log', str(self.root / 'setup.log'), *args]), expected_rc)
        return json.loads(out.getvalue())

    def test_fetch_tools_leaves_ipsw_to_file_based_setup(self):
        result = self.run_cli('--fetch-tools', expected_rc=0)
        self.assertIn('7zip', result)
        self.assertNotIn('ipsw', result)
        self.urlopen.assert_not_called()

    def test_default_stream_apfs_does_not_resolve_ipsw(self):
        fs = SimpleNamespace(LZFSE_SRC={'url': 'unused', 'sha256': 'unused'},
                             stream_to_dmg=Mock(side_effect=setup.SetupError('fixture reached stream')),
                             Unsupported=type('Unsupported', (Exception,), {}),
                             StreamError=type('StreamError', (Exception,), {}))
        apfs = SimpleNamespace(ApfsSink=Mock(), LayoutError=type('LayoutError', (Exception,), {}))
        with patch.object(F, 'stream_available', return_value=(fs, None)), \
             patch.object(F, 'apfs_layout', return_value=((apfs, object()), None)), \
             patch.object(F, 'load_manifest_mtimes', return_value={}), patch.object(F, 'need'), \
             patch.object(setup, 'pinned_tool', wraps=setup.pinned_tool) as tool, patch.object(F, 'pinned_tool', tool), \
             patch.object(F, 'decrypt') as decrypt:
            self.assertIn('fixture reached stream', str(self.run_cli()))
        fs.stream_to_dmg.assert_called_once()
        self.assertIs(fs.stream_to_dmg.call_args.kwargs['sink'], apfs.ApfsSink.return_value)
        self.assertEqual([call.args[0] for call in tool.call_args_list], ['7zip'])
        decrypt.assert_not_called()
        self.urlopen.assert_not_called()
        self.assertFalse((self.cache / 'tools/ipsw').exists())

    def test_unavailable_stream_fetches_ipsw_before_decrypt(self):
        def decrypt(binary, *_):
            self.assertEqual(binary, self.dest)
            self.assertEqual(binary.read_bytes(), self.binary)
            self.assertTrue(os.access(binary, os.X_OK))
            raise setup.SetupError('fixture reached decrypt')

        with patch.object(F, 'stream_available', return_value=(None, None)) as stream, \
             patch.object(F, 'load_manifest_mtimes', return_value={}), patch.object(F, 'need'), \
             patch.object(F, 'download'), patch.object(F, 'resolve', return_value=({}, 'apple', 'fixture-key')), \
             patch.object(F, 'decrypt', side_effect=decrypt) as called:
            self.assertIn('fixture reached decrypt', str(self.run_cli()))
        stream.assert_called_once()
        called.assert_called_once()
        self.urlopen.assert_called_once()
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    def test_atomic_publication_and_verified_cache_reuse(self):
        replace = os.replace

        def observe(src, dest):
            if dest == self.dest:
                self.assertFalse(dest.exists())
                self.assertEqual(setup.sha_file(src), self.row['binary_sha256'])
                self.assertEqual(stat.S_IMODE(src.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE(src.parent.stat().st_mode), 0o700)
                self.assertEqual(src.parent.parent, dest.parent)
            replace(src, dest)

        with patch.object(os, 'replace', side_effect=observe) as publish:
            self.assertEqual(self.resolve(), self.dest)
        self.assertEqual(sum(c.args[1] == self.dest for c in publish.call_args_list), 1)
        self.assertEqual(self.resolve(), self.dest)
        self.urlopen.assert_called_once()
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    def test_uses_verified_bundled_binary_offline(self):
        bundled = self.data / 'vendor/ipsw/ipsw'
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(self.binary)
        bundled.chmod(0o755)
        self.assertEqual(self.resolve(), bundled)
        self.urlopen.assert_not_called()

    def test_archive_sha_mismatch_is_refused_before_opening_tar(self):
        self.row['archive_sha256'] = '0' * 64
        with patch.object(tarfile, 'open') as unpack:
            self.assert_refused(r'sha256 .*pinned.*Offline')
        unpack.assert_not_called()

    def test_binary_sha_mismatch_is_refused_before_chmod(self):
        self.row['binary_sha256'] = '0' * 64
        with patch.object(Path, 'chmod') as chmod:
            self.assert_refused(r'binary sha256 differs from pin.*Offline')
        chmod.assert_not_called()

    def test_archive_symlink_is_refused(self):
        self.archive = self.archive_for(self.binary, member_type=tarfile.SYMTYPE)
        self.row['archive_sha256'] = hashlib.sha256(self.archive).hexdigest()
        self.assert_refused(r'not a regular file.*Offline')

    def assert_refused(self, pattern):
        with self.assertRaisesRegex(setup.SetupError, pattern):
            self.resolve()
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_network_failure_cleans_partial_download(self):
        class InterruptedResponse(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise ConnectionResetError('fixture disconnected')
                return super().read(16)

        self.urlopen.side_effect = None
        self.urlopen.return_value = InterruptedResponse(self.archive)
        self.assert_refused(r'fixture disconnected.*Offline.*--tools-dir')

    def test_tampered_cache_is_refused_when_offline(self):
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(b'tampered')
        self.dest.chmod(0o755)
        self.urlopen.side_effect = urllib.error.URLError('fixture offline')
        with self.assertRaisesRegex(setup.SetupError, r'fixture offline.*Offline.*--tools-dir'):
            self.resolve()
        self.urlopen.assert_called_once()
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])
        self.assertEqual(self.dest.read_bytes(), b'tampered')
