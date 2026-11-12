"""lab 4 L4-0151: the scoreboard's secret scrub on an installed kit's run dirs (the service user's, mode 0700: the build stream's
run.py crashed reading them, canon4.25) and the one-flow mode's file check. Synthetic values only."""
import importlib.util, json, os, pathlib, stat, sys, tempfile, unittest

RUN = pathlib.Path(__file__).resolve().parents[2] / 'run.py'
spec = importlib.util.spec_from_file_location('sb_run_l40151', RUN)
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)
PW = 'Fl-' + 'y' * 20
ROOT = os.geteuid() == 0


def fresh_stats():
    return {'no_access': [], 'no_write': [], 'by_service_user': 0, 'service_user_checked': 0}


class InstalledScrub(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.runs = self.d / 'runs'
        (self.runs / 'r1').mkdir(parents=True)
        (self.runs / 'r1' / 'stderr.log').write_text('typed %s\n' % PW)
        (self.d / 'out').mkdir()
        R.CLI['gallery'] = str(self.d / 'gallery.html')
        R.SCRUB.clear()
        R.SCRUB.update(fresh_stats())

    def tearDown(self):
        for p in (self.runs, self.runs / 'r1', self.runs / 'r1' / 'stderr.log'):
            try:
                os.chmod(p, 0o700 if p.is_dir() else 0o600)
            except OSError:
                pass

    @unittest.skipIf(ROOT, 'root reads everything')
    def test_unreadable_dir_is_counted_not_raised(self):
        os.chmod(self.runs, 0)   # the service user's 0700 state, seen by another user
        st = fresh_stats()
        self.assertEqual(R.scrub_secrets([self.runs / 'r1', self.runs / 'r1' / 'stderr.log'], {PW}, st), 0)
        self.assertEqual(len(st['no_access']), 2)

    @unittest.skipIf(ROOT, 'root writes everything')
    def test_read_only_log_is_counted(self):
        os.chmod(self.runs / 'r1' / 'stderr.log', 0o444)
        st = fresh_stats()
        self.assertEqual(R.scrub_secrets([self.runs], {PW}, st), 1)
        self.assertEqual(st['no_write'], [str(self.runs / 'r1' / 'stderr.log')])

    @unittest.skipIf(ROOT, 'root reads everything')
    def test_audit_without_service_scrub_says_not_scrubbed(self):
        os.chmod(self.runs, 0)
        R.CLI['path'] = '/bin/false'   # a kit without `frostline _scrub`
        R.secret_audit(self.d / 'out', 'ts', {PW}, [self.runs / 'r1'])
        a = json.loads((self.d / 'out' / 'secret-audit.json').read_text())
        self.assertEqual(a['not_scrubbed_no_access'], 1)
        self.assertEqual(a['log_files_with_values_after_scrub'], 0)
        self.assertTrue(a['service_user_error'])

    @unittest.skipIf(ROOT, 'root reads everything')
    def test_service_user_path_scrubs_and_clears_the_count(self):
        os.chmod(self.runs, 0)
        cli = self.d / 'fake-frostline'
        # stands in for `frostline _scrub` (run as the service user): chmods back, redacts, answers like cmd_scrub
        cli.write_text('#!%s\nimport json, os, sys\nreq = json.load(sys.stdin)\nos.chmod(%r, 0o700)\nn = 0\n'
                       'for p in req["paths"]:\n    f = os.path.join(p, "stderr.log")\n    b = open(f).read()\n'
                       '    for v in req["values"]:\n        b = b.replace(v, "<redacted>")\n    open(f, "w").write(b); n += 1\n'
                       'print(json.dumps({"ok": True, "cmd": "_scrub", "files_checked": n, "files_redacted": n, "scrubbed": req["paths"]}))\n'
                       % (sys.executable, str(self.runs)))
        cli.chmod(0o755)
        R.CLI['path'] = str(cli)
        R.scrub_secrets([self.runs / 'r1'], {PW})
        self.assertEqual(R.service_scrub({PW}), 1)
        self.assertEqual(R.SCRUB['no_access'], [])
        self.assertNotIn(PW, (self.runs / 'r1' / 'stderr.log').read_text())


class FlowCheck(unittest.TestCase):
    def setUp(self):
        R.USER_SECRETS.clear()

    def test_every_scoreboard_flow_is_runnable(self):
        here = RUN.parent
        bad = {}
        for f in sorted((here / 'flows').glob('*.json')):
            errs = R.check_flow(json.loads(f.read_text()), here)
            if errs:
                bad[f.name] = errs
        self.assertEqual(bad, {})

    def test_unknown_step_and_unbacked_secret(self):
        errs = R.check_flow({'core': {'steps': [{'tapp': 1}, {'type': {'secret': 'nofx.key'}}]}}, RUN.parent)
        self.assertEqual(len(errs), 2)
        R.USER_SECRETS['nofx.key'] = 'v'
        self.assertEqual(len(R.check_flow({'core': {'steps': [{'type': {'secret': 'nofx.key'}}]}}, RUN.parent)), 0)

    def test_user_secrets_nested_and_flat(self):
        d = pathlib.Path(tempfile.mkdtemp())
        (d / 's.json').write_text(json.dumps({'totp': {'secret': 'A'}, 'x.y': 'B'}))
        R.load_user_secrets(str(d / 's.json'))
        self.assertEqual((R.fixture_value('totp.secret'), R.fixture_value('x.y')), ('A', 'B'))
        self.assertIn('A', R.fixture_secrets())


if __name__ == '__main__':
    unittest.main()
