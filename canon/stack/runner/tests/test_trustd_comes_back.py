"""trustd is started again on every phone when it has ended, not only on one from the warm pool: it ends by itself when its list of revoked certificates
is damaged, and makes a new one at its next start. The rule is run.py's jobs_started_again; the launcher reads it as LINUX_DISPLAY_JOB_RELAUNCH_TAGS."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUN = (ROOT / 'runtime/app-runner/run.py').read_text()
LAUNCHER = (ROOT / 'runtime/arm-display/launcher.c').read_text()


def rule():
    want = {'STANDBY_HOME_JOBS', 'jobs_started_again'}
    body = [n for n in ast.parse(RUN).body if getattr(n, 'name', None) in want
            or isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in want for t in n.targets)]
    ns = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'run.py', 'exec'), ns)
    return ns['jobs_started_again']


class TrustdComesBack(unittest.TestCase):
    def test_on_every_phone_that_has_it(self):
        claimed = ['containermanagerd', 'containermanagerd_system', 'securityd', 'trustd']
        for claim, trustd, want in ((None, True, ['trustd']), (None, False, []), ('fd', True, claimed), ('fd', False, claimed)):
            with self.subTest(claim=claim, trustd=trustd):
                self.assertEqual(rule()(claim, trustd), want)

    def test_the_launch_asks_the_rule_and_names_the_daemon_by_the_same_word(self):
        self.assertIn('relaunch_tags = jobs_started_again(args.standby_claim, args.trustd_daemon)\n', RUN)
        daemon = re.search(r"if args\.trustd_daemon:.*?daemons\.append\('([^']+)'\)", RUN, re.S)
        self.assertEqual(daemon and daemon[1].split('|')[2], 'trustd')   # program|plist|tag
        self.assertIn("env['LINUX_DISPLAY_JOB_RELAUNCH_TAGS'] = ','.join(relaunch_tags)\n", RUN)

    def test_a_clean_end_waits_for_the_next_caller(self):
        """the launcher: only a job with that word is kept for its next lookup, any other job's names fail for good"""
        reaper = LAUNCHER[LAUNCHER.index('if(sp->relaunch&&!daemons_stopping&&w==pid) {'):]
        kept, gone = reaper.split('} else if(!sp->relaunch&&!daemons_stopping&&w==pid) {', 1)
        self.assertIn('int loop=end.loop,demand=end.demand;', kept)
        self.assertIn('struct daemon_end end={!crashed,0};', LAUNCHER)   # tests/test_held_refusal.py runs that rule
        self.assertIn('linux_display_job_demand_arm((long)pid);', kept)
        self.assertIn('linux_display_job_fail((long)pid,-1);', gone)


if __name__ == '__main__':
    unittest.main()
