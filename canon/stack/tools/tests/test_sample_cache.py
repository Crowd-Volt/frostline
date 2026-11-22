"""Exercise the sampler loop against synthetic proc and device cgroup records."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


class Sampler(unittest.TestCase):
    unit = '/slice/ios-linux-app-h85-I-mine.service'
    other_unit = '/slice/ios-linux-app-h85-I-other.service'

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefix = self.root / 'dn-0123abcd' / 'p'
        self.pidfile = self.prefix / 'frames' / 'client-pid.txt'
        self.pidfile.parent.mkdir(parents=True)
        self.proc = self.root / 'proc'
        self.cgroups = self.root / 'cgroup'
        self.procs = self.cgroups / self.unit.lstrip('/') / 'cgroup.procs'
        self.procs.parent.mkdir(parents=True)

        self.process(100, ['/kit/darlingserver', str(self.prefix)], self.unit)
        self.process(200, ['/apps/Foo.app/Foo'], self.other_unit)
        self.process(300, ['/apps/Foo.app/Foo'], self.unit)
        self.process(400, ['/apps/Foo.app/Foo'], self.unit)
        self.procs.write_text('100\n')

    def process(self, pid, argv, cgroup):
        proc = self.proc / str(pid)
        task = proc / 'task' / str(pid)
        task.mkdir(parents=True)
        (proc / 'fd').mkdir()
        (proc / 'cmdline').write_bytes(('\0'.join(argv) + '\0').encode())
        (proc / 'cgroup').write_text(f'0::{cgroup}\n')
        (proc / 'status').write_text('VmRSS: 12 kB\n')
        for path in (proc / 'stat', task / 'stat'):
            path.write_text(self.stat_line(pid, 9000))

    @staticmethod
    def stat_line(pid, started):
        return f'{pid} (name with ) and spaces) S ' + '0 ' * 18 + f'{started} 0\n'

    def sample(self, between='', global_result='', periods=2, rescan=False):
        script = (HERE / 'sample.sh').read_text().replace('/proc/$', str(self.proc) + '/$')
        script = script.replace('/sys/fs/cgroup', str(self.cgroups))
        # Stub the old global search without ever invoking it, and advance the fixture at each real loop boundary.
        prelude = f'''umask 022
pgrep() {{
    if [[ "$1" == -x && "$2" == darlingserver ]]; then echo 100
    elif [[ "$1" == -f && "$2" == Foo.app/Foo && -n "$MOCK_GLOBAL" ]]; then echo "$MOCK_GLOBAL"; fi
}}
turn=0
sleep() {{
    ((turn += 1))
    if ((turn == 1)); then
        :
        {between}
    fi
    if ((turn >= {periods})); then exit; fi
}}
'''
        path = self.root / 'sample.jsonl'
        out = subprocess.run(['bash', '-c', prelude + script, 'sample.sh', str(self.prefix), str(path), '0'],
                             capture_output=True, text=True, timeout=3,
                             env=dict(os.environ, APP_MATCH='Foo.app/Foo', MOCK_GLOBAL=global_result,
                                      FROSTLINE_SAMPLE_RESCAN='1' if rescan else ''))
        self.assertEqual(out.returncode, 0, out.stderr)
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_foreign_global_match_stays_empty_until_local_receipt(self):
        samples = self.sample(f'echo 300 > "{self.pidfile}"', global_result='200')
        self.assertEqual([row['app'] for row in samples], [None, 300])
        self.assertIsNone(samples[0]['app_threads'])
        self.assertIsNone(samples[0]['app_cpu'])
        self.assertIsNone(samples[0]['main_cpu'])

    def test_new_valid_pidfile_takes_precedence_over_cached_local_fallback(self):
        self.procs.write_text('100\n300\n400\n')
        samples = self.sample(f'echo 400 > "{self.pidfile}"', global_result='300')
        self.assertEqual([row['app'] for row in samples], [300, 400])

    def test_same_pid_with_new_start_time_invalidates_cached_fallback(self):
        self.procs.write_text('100\n300\n400\n')
        stat = self.proc / '300' / 'stat'
        changed = self.stat_line(300, 9001).strip()
        between = f'printf "%s\\n" "{changed}" > "{stat}"; printf "%s\\n" 100 400 300 > "{self.procs}"'
        samples = self.sample(between, global_result='300')
        self.assertEqual([row['app'] for row in samples], [300, 400])

    def test_receipt_symlink_is_never_followed(self):
        target = self.root / 'elsewhere'
        target.write_text('300\n')
        self.pidfile.symlink_to(target)
        self.assertIsNone(self.sample(periods=1)[0]['app'])

    def test_receipt_fifo_does_not_block(self):
        os.mkfifo(self.pidfile)
        self.assertIsNone(self.sample(periods=1)[0]['app'])

    def test_receipt_rejects_pid_from_another_launch_unit(self):
        self.pidfile.write_text('200\n')
        self.assertIsNone(self.sample(periods=1, rescan=True)[0]['app'])

    def test_receipt_rejects_malformed_text(self):
        self.pidfile.write_text('pid=300\n')
        self.assertIsNone(self.sample(periods=1)[0]['app'])

    def test_rescan_switch_and_syntax(self):
        script = HERE / 'sample.sh'
        self.assertIn('FROSTLINE_SAMPLE_RESCAN', script.read_text())
        self.assertEqual(subprocess.run(['bash', '-n', str(script)]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
