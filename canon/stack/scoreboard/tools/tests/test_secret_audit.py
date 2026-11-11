"""lab 4 L4-0149 on canon4.26's security scrub: user-name shapes, logs up to 1 GiB, frames skipped, stderr.log counted.
Synthetic values only (the shapes of fixtures/_lib/fx.py new_password / new_user), never a real fixture secret."""
import importlib.util, json, pathlib, tempfile, unittest

RUN = pathlib.Path(__file__).resolve().parents[2] / 'run.py'
spec = importlib.util.spec_from_file_location('sb_run', RUN)
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)

PW = 'Fl-' + 'x' * 20          # the shape of fx.new_password()
USER = 'frosty' + 'a1b2c3'      # the shape of fx.new_user()


class SecretAudit(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        (self.d / 'app').mkdir()
        (self.d / 'out').mkdir()
        self.log = self.d / 'app' / 'stderr.log'
        R.CLI['gallery'] = str(self.d / 'gallery.html')

    def test_scrub_redacts_shapes_in_stderr_log(self):
        self.log.write_text('frostline-text-cmd verb=query responder=UITextField after=%s queued_ms=1\n%s.test\nkept\n' % (PW, USER))
        self.assertEqual(R.scrub_secrets([self.d / 'app'], set()), 1)
        text = self.log.read_text()
        self.assertNotIn(PW, text)
        self.assertNotIn(USER, text)
        self.assertIn('kept', text)

    def test_audit_counts_stderr_logs(self):
        self.log.write_text('clean\n')
        R.secret_audit(self.d / 'out', 'ts', set(), [self.d / 'app'])
        a = json.loads((self.d / 'out' / 'secret-audit.json').read_text())
        self.assertEqual((a['stderr_logs_checked'], a['log_files_with_values_after_scrub']), (1, 0))
        self.log.write_text('late %s\n' % PW)
        R.secret_audit(self.d / 'out', 'ts', set(), [self.d / 'app'])
        a = json.loads((self.d / 'out' / 'secret-audit.json').read_text())
        self.assertEqual(a['log_files_with_values_after_scrub'], 1)
        self.assertNotIn(PW, self.log.read_text())

    def test_frames_not_read(self):
        (self.d / 'app' / 'frame.png').write_bytes(PW.encode())
        self.assertEqual(R.scrub_secrets([self.d / 'app'], set()), 0)


if __name__ == '__main__':
    unittest.main()
