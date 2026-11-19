"""lab 4 t86: `frostline doctor --bundle` redaction. Every planted secret is a fake FAKE-… value, never printed.
The bundle is built through frostline_report.build_report, the path `doctor --bundle` uses (host check + run doctor as
EXTRA, optional run), and every member of the finished .tar.gz is searched for the planted values."""
from _scratch import scratch_dir
import importlib.util
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

_HOME = tempfile.TemporaryDirectory()
_STATE = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _HOME.name)
os.environ.setdefault('FROSTLINE_STATE', _STATE.name)
_spec = importlib.util.spec_from_file_location('frostline_report', Path(__file__).resolve().parents[1] / 'frostline_report.py')
FR = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(FR)

SECURE = b'FAKE-typed-password-9q'
PLANTED = [SECURE, b'FAKE-flow-env-token-31', b'eyJFAKEhdr.eyJFAKEbody.FAKEsig', b'ghp_FAKE0000000000000000000000']


def members(path):
    with tarfile.open(path) as t:
        return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


class TextCmdLines(unittest.TestCase):
    def test_old_text_lines_lose_the_text_and_keep_the_rest(self):
        line = b'frostline-text-cmd n=7 verb=type status=ok responder=UITextField after=' + SECURE + b' queued_ms=3\n'
        out = FR.scrub_bytes(line, ())
        self.assertNotIn(SECURE, out)
        self.assertIn(b'after=<redacted> queued_ms=3', out)
        self.assertIn(b'verb=type status=ok responder=UITextField', out)

    def test_length_form_and_nil_are_kept(self):
        for tail in (b'after=<12 chars> queued_ms=1', b'after=<nil> queued_ms=0'):
            line = b'frostline-text-cmd n=1 verb=query status=ok responder=x ' + tail
            self.assertEqual(FR.scrub_bytes(line, ()), line)

    def test_text_with_spaces_and_line_end(self):
        out = FR.scrub_bytes(b'frostline-text-cmd n=2 verb=type after=FAKE two words\nnext line\n', ())
        self.assertEqual(out, b'frostline-text-cmd n=2 verb=type after=<redacted>\nnext line\n')


class Bundle(unittest.TestCase):
    def build(self, run, extra, secrets=()):
        out = Path(scratch_dir())
        res = FR.build_report(run, out, secrets, extra=extra)
        self.assertTrue(res['ok'])
        self.assertEqual(res['audit_files_with_values'], 0)
        return members(res['path'])

    def test_planted_secrets_never_reach_the_bundle(self):
        run = Path(scratch_dir(self.addCleanup)) / '20261116T050000Z-ab12'
        (run / 'run').mkdir(parents=True)
        (run / 'run' / 'launch.stderr').write_bytes(
            b'frostline-text-cmd n=4 verb=type status=ok responder=UITextField after=' + SECURE + b' queued_ms=2\n'
            b'GET /api Authorization: Bearer FAKEbearerbearer12345\n'
            b'session=' + PLANTED[1] + b'\n' + PLANTED[2] + b'\n')
        (run / 'agent-calls.jsonl').write_text(json.dumps({'argv': ['type', '--secret'], 'note': 'password=FAKE-pw-in-json'}) + '\n')
        (run / 'doctor').mkdir()
        (run / 'doctor' / 'doctor.json').write_text(json.dumps({'findings': [{'title': 'token ' + PLANTED[3].decode()}]}))
        extra = {'host-check.json': json.dumps({'env': {'API_KEY': 'FAKE-api-key-777'}, 'ok': True}),
                 'doctor-run.json': json.dumps({'runs': [{'stderr_tail': 'frostline-text-cmd n=9 verb=type after=' + SECURE.decode()}]})}
        files = self.build(run, extra, secrets=[PLANTED[1].decode()])
        self.assertIn('20261116T050000Z-ab12/doctor/host-check.json', files)
        self.assertIn('20261116T050000Z-ab12/doctor/doctor-run.json', files)
        blob = b'\n'.join(files.values())
        for v in PLANTED + [b'FAKEbearerbearer12345', b'FAKE-pw-in-json', b'FAKE-api-key-777']:
            self.assertNotIn(v, blob, v)

    def test_no_run_still_bundles_the_host_check(self):
        files = self.build(None, {'host-check.json': json.dumps({'ok': False, 'why': 'no gcc', 'password': 'FAKE-x-1'})})
        names = list(files)
        self.assertTrue(any(n.endswith('doctor/host-check.json') for n in names))
        self.assertTrue(any(n.endswith('report.json') for n in names))
        self.assertNotIn(b'FAKE-x-1', b'\n'.join(files.values()))

    def test_a_raw_copy_with_a_known_secret_refuses_the_bundle(self):
        # a collector that copied a file without scrubbing it: the audit over the staging tree refuses the whole bundle
        run = Path(scratch_dir(self.addCleanup)) / '20261116T050100Z-cd34'
        run.mkdir()
        out = Path(scratch_dir(self.addCleanup))
        orig = FR.neutralize_dir

        def leaky(root):
            (Path(root) / 'raw-copy.txt').write_text('FAKE-only-caller-knows')
            return orig(root)
        FR.neutralize_dir = leaky
        try:
            with self.assertRaises(RuntimeError):
                FR.build_report(run, out, ['FAKE-only-caller-knows'], extra={'host-check.json': '{}'})
        finally:
            FR.neutralize_dir = orig
        self.assertEqual(list(out.iterdir()), [])   # no archive left behind


if __name__ == '__main__':
    unittest.main()
