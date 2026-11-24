"""L4-0179: `frostline report` scrubbing and audit.

Run: python3 -m unittest canon/stack/tools/tests/test_report.py

Every planted secret in this test is a fake `FAKE-…` value; none is real, and none is ever printed.
The module is loaded directly (not through frostline.py) with a throwaway FROSTLINE_HOME/STATE so the
scrub/audit helpers are exercised without the iOS runtime or a live session.
"""
from _scratch import scratch_dir
import hashlib
import hmac
import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from _names import LEGACY_STATE_DIR

_HOME = tempfile.TemporaryDirectory()
_STATE = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _HOME.name)
os.environ.setdefault('FROSTLINE_STATE', _STATE.name)
_spec = importlib.util.spec_from_file_location('frostline_report', Path(__file__).resolve().parents[1] / 'frostline_report.py')
FR = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(FR)


class ScrubShapes(unittest.TestCase):
    def test_value_hash_mirrors_l4_0175(self):
        # the observer's vh is HMAC-SHA256(key, text)[:16], as in frostline.value_hash (L4-0175)
        key, text = 'FAKE-key-material', 'FAKE-password-7f3a'
        expect = hmac.new(key.encode(), text.encode('utf-8'), hashlib.sha256).hexdigest()[:16]
        self.assertEqual(FR.value_hash(key, text), expect)
        # a FAKE planted secret's hash does not reveal the secret
        self.assertNotIn('FAKE-password', FR.value_hash(key, text))

    def test_redacts_planted_secret_values(self):
        data = b'hello FAKE-secret-value-123 world\npath=/home/u/FAKE-secret-value-123/x\n'
        out = FR.scrub_bytes(data, ['FAKE-secret-value-123'])
        self.assertNotIn(b'FAKE-secret-value-123', out)
        self.assertIn(b'<redacted>', out)

    def test_redacts_token_shapes(self):
        cases = [
            b'ghp_FAKE0000000000000000000000',
            b'AKI' + b'AFAKE000000000000',   # the fake tokens below are joined at run time: no token-shaped text sits in the tree
            b'sk' + b'-FAKEabcdefghijklmnopqrstuvwxyz123456',
            b'eyJFAKEabc.defgh.ijklm',
            b'-----BEGIN FAKE PRIV' + b'ATE KEY-----\nZmFrZQ==\n-----END FAKE PRIV' + b'ATE KEY-----',
        ]
        for c in cases:
            self.assertNotIn(b'FAKE', FR.scrub_bytes(c, ()), c)

    def test_redacts_email_and_public_ip_but_keeps_loopback(self):
        self.assertNotIn(b'@', FR.scrub_bytes(b'user@FAKE' + b'corp.com', ()))
        self.assertIn(b'user@example.com', FR.scrub_bytes(b'user@example.com', ()))
        self.assertIn(b'127.0.0.1', FR.scrub_bytes(b'127.0.0.1', ()))
        self.assertIn(b'192.0.2.5', FR.scrub_bytes(b'192.0.2.5', ()))
        self.assertIn(b'192.0.2.7', FR.scrub_bytes(b'192.0.2.7', ()))
        self.assertNotIn(b'8.8.8.8', FR.scrub_bytes(b'dns 8.8.8.8', ()))

    def test_redacts_authorization_and_assignment(self):
        self.assertNotIn(b'FAKE', FR.scrub_bytes(b'Authorization: Bearer FAKE-token-xyz', ()))
        self.assertNotIn(b'FAKE', FR.scrub_bytes(b'password=FAKE-pw-1', ()))

    def test_secure_json_field_plaintext_is_redacted_hash_kept(self):
        data = b'{"nodes":[{"label":"Pass","secureTextEntry":true,"value":"FAKE-password-9d2","vh":"abcdef0123456789"}]}'
        out = FR.redact_secure_json_fields(data)
        self.assertNotIn(b'FAKE-password-9d2', out)
        self.assertIn(b'abcdef0123456789', out)  # the keyed hash survives (it is not plaintext)


class Audit(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        (self.d / 'clean.txt').write_text('nothing to see')

    def _audit(self, secrets):
        return FR.audit_dir(self.d, secrets)

    def test_audit_is_zero_when_clean(self):
        self.assertEqual(self._audit(())['files_with_values'], 0)

    def test_audit_detects_a_planted_secret(self):
        (self.d / 'leak.log').write_text('token FAKE-audit-secret-77\n')
        self.assertEqual(self._audit(('FAKE-audit-secret-77',))['files_with_values'], 1)

    def test_audit_detects_a_shape(self):
        (self.d / 'leak.log').write_text('sk' + '-FAKEaaaaabbbbbcccccdddddeeeeefffff\n')
        self.assertGreaterEqual(self._audit(())['files_with_values'], 1)

    def test_audit_skips_binary(self):
        (self.d / 'shot.png').write_bytes(b'\x89PNG FAKE-audit-secret-77')
        r = self._audit(('FAKE-audit-secret-77',))
        self.assertEqual(r['files_with_values'], 0)


class LiveFrame(unittest.TestCase):
    def setUp(self) -> None:
        # these frames folders hold a frame and no DisplayHost: the report's request for a fresh one is not under test here
        patcher = mock.patch.dict(os.environ, {'FROSTLINE_DEMAND': '0'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_frame_to_png_is_a_valid_png(self):
        raw = bytes(FR.FRAME_W * FR.FRAME_H * 4)
        png = FR._frame_to_png(raw)
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack('>I', png[16:20])[0], FR.FRAME_W)   # IHDR width
        self.assertEqual(struct.unpack('>I', png[20:24])[0], FR.FRAME_H)   # IHDR height

    def test_collect_live_frame_writes_only_when_launching_and_frame_present(self):
        with tempfile.TemporaryDirectory() as d:
            shots = Path(d) / 'shots'
            shots.mkdir()
            frames = Path(d) / 'frames'
            frames.mkdir()
            (frames / 'display.rgba').write_bytes(bytes(FR.FRAME_BYTES))
            self.assertEqual(FR.collect_live_frame({'state': 'launching', 'frames': str(frames)}, shots), 1)
            self.assertTrue((shots / 'live-launching.png').is_file())

    def test_collect_live_frame_skips_ready_and_missing_frame(self):
        with tempfile.TemporaryDirectory() as d:
            shots = Path(d) / 'shots'
            shots.mkdir()
            self.assertEqual(FR.collect_live_frame({'state': 'ready', 'ui': True, 'frames': '/nonexistent'}, shots), 0)
            self.assertEqual(FR.collect_live_frame({'state': 'launching', 'frames': '/nonexistent'}, shots), 0)
            self.assertEqual(list(shots.iterdir()), [])

    def test_collect_live_frame_includes_ready_but_no_first_ui(self):
        # the supervisor marks a never-drew launch ready(ui=False): still a stuck launch, frame included
        with tempfile.TemporaryDirectory() as d:
            shots = Path(d) / 'shots'
            shots.mkdir()
            frames = Path(d) / 'frames'
            frames.mkdir()
            (frames / 'display.rgba').write_bytes(bytes(FR.FRAME_BYTES))
            self.assertEqual(FR.collect_live_frame({'state': 'ready', 'ui': False, 'frames': str(frames)}, shots), 1)
            self.assertTrue((shots / 'live-ready-no-first-ui.png').is_file())


class InternalNames(unittest.TestCase):
    """L4-0189 (dogfood 4.34 #10): the runner's internal run-record directory (LEGACY_STATE_DIR) never reaches a bundle."""
    WORD = LEGACY_STATE_DIR.split('-')[0]   # the part of the name that must not appear anywhere
    def test_scrub_rewrites_the_launch_dir(self):
        t = FR.scrub_text('stderr at /var/lib/frostline/%s/r/20261113T183100Z-ab12/stderr.log' % LEGACY_STATE_DIR)
        self.assertEqual(t, 'stderr at /var/lib/frostline/launch/r/20261113T183100Z-ab12/stderr.log')
        self.assertNotIn(self.WORD, FR.scrub_text(LEGACY_STATE_DIR.title()).lower())
        self.assertNotIn(self.WORD, FR.scrub_text(LEGACY_STATE_DIR.upper()).lower())

    def test_audit_bans_the_name_in_contents_and_names(self):
        d = Path(scratch_dir(self.addCleanup))
        (d / 'a.json').write_text('{"run": "/x/%s/r/1"}' % LEGACY_STATE_DIR)
        self.assertEqual(FR.audit_dir(d)['files_with_values'], 1)
        (d / 'a.json').write_text('{}')
        (d / LEGACY_STATE_DIR).mkdir()
        self.assertEqual(FR.audit_dir(d)['files_with_values'], 1)

    def test_neutralize_dir_fixes_copied_files(self):
        d = Path(scratch_dir(self.addCleanup))
        (d / 'crash').mkdir()
        (d / 'crash' / 'doctor.json').write_text('{"run": "/s/%s/r/1"}' % LEGACY_STATE_DIR)
        (d / 'shot.png').write_bytes(b'\x89PNG ' + LEGACY_STATE_DIR.encode())
        self.assertEqual(FR.neutralize_dir(d), 1)
        self.assertEqual((d / 'crash' / 'doctor.json').read_text(), '{"run": "/s/launch/r/1"}')
        self.assertEqual(FR.audit_dir(d)['files_with_values'], 0)

    def test_bundle_has_no_internal_name(self):
        import tarfile
        run = Path(scratch_dir(self.addCleanup)) / '20261113T183100Z-ab12'
        run.mkdir()
        (run / 'agent-calls.jsonl').write_text(json.dumps({'argv': ['logs'], 'result': {
            'path': '/var/lib/frostline/%s/r/20261113T183100Z-ab12/stderr.log' % LEGACY_STATE_DIR}}) + '\n')
        (run / 'flow-x.json').write_text('{"log": "/var/lib/frostline/%s/r/x"}' % LEGACY_STATE_DIR)
        out = Path(scratch_dir(self.addCleanup))
        res = FR.build_report(run, out)
        self.assertTrue(res['ok'])
        with tarfile.open(res['path']) as t:
            for m in t.getmembers():
                self.assertNotIn(self.WORD, m.name.lower())
                if m.isfile():
                    self.assertNotIn(LEGACY_STATE_DIR.encode(), t.extractfile(m).read().lower())


if __name__ == '__main__':
    unittest.main()
