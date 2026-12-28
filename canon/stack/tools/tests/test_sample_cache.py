"""Exercise the sampler loop against synthetic proc and device cgroup records."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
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
        self.env = {}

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

    def sample(self, between='', global_result='', periods=2, rescan=False, each: str = '', period: str = '0'):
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
    {each or ':'}
    if ((turn == 1)); then
        :
        {between}
    fi
    if ((turn >= {periods})); then exit; fi
}}
'''
        path = self.root / 'sample.jsonl'
        # A hang guard only: nothing here is timed. A pass forks some 30 processes (python3 among them) and took 5.4 s at load
        # 106 (12-10) against the 3 s this had; that a FIFO receipt does not block is watched for, not timed (below)
        out = subprocess.run(['bash', '-c', prelude + script, 'sample.sh', str(self.prefix), str(path), period],
                             capture_output=True, text=True, timeout=60,
                             env=dict(os.environ, APP_MATCH='Foo.app/Foo', MOCK_GLOBAL=global_result,
                                      FROSTLINE_SAMPLE_RESCAN='1' if rescan else '', **self.env))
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
        # A reader of the FIFO waits in open() for a writer, and a writer's non-blocking open succeeds only while a reader is
        # there: so one that succeeds is the sampler opening the receipt to read it. Closing it gives that read EOF and lets the
        # sampler go on, so a blocking sampler fails here at once instead of at a timeout
        os.mkfifo(self.pidfile)
        readers, done = [0], threading.Event()

        def watch() -> None:
            while not done.is_set():
                try:
                    fd = os.open(self.pidfile, os.O_WRONLY | os.O_NONBLOCK)
                except OSError:   # ENXIO: no reader
                    done.wait(0.01)
                    continue
                readers[0] += 1
                os.close(fd)
        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            app = self.sample(periods=1)[0]['app']
        finally:
            done.set()
            watcher.join()
        self.assertEqual(readers[0], 0, 'the sampler opened the receipt FIFO to read it')
        self.assertIsNone(app)

    def test_receipt_rejects_pid_from_another_launch_unit(self):
        self.pidfile.write_text('200\n')
        self.assertIsNone(self.sample(periods=1, rescan=True)[0]['app'])

    def test_receipt_rejects_malformed_text(self):
        self.pidfile.write_text('pid=300\n')
        self.assertIsNone(self.sample(periods=1)[0]['app'])

    def test_a_look_says_what_the_records_hold(self) -> None:
        server = self.proc / '100'
        for number, target in enumerate(['/dev/null', '/memfd:darling-ool (deleted)', '/memfd:darling-memory-entry (deleted)', 'socket:[7]']):
            (server / 'fd' / str(number)).symlink_to(target)
        fields = ['0'] * 19
        fields[11], fields[12] = '70', '5'
        (server / 'stat').write_text(f"100 (a ) b) S {' '.join(fields[1:])} 9000 0\n")
        self.pidfile.write_text('300\n')
        (self.proc / '300' / 'task' / '301').mkdir()
        self.process(500, [f'{self.prefix}/runtime-resources/usr/libexec/trustd'], self.unit)
        self.procs.write_text('100\n300\n500\n')
        row = self.sample(periods=1)[0]
        self.assertEqual([row[k] for k in ('ds', 'ds_fds', 'ds_memfd', 'ds_memory_entry', 'ds_rss_kb', 'ds_cpu')], [100, 4, 2, 1, 12, 75])
        self.assertEqual([row[k] for k in ('app', 'app_threads', 'app_cpu', 'main_cpu', 'trustd_cpu', 'securityd_cpu')], [300, 2, 0, 0, 0, None])
        self.assertGreater(row['prefix_free_kb'], 0)
        self.assertIn(row['prefix_used_pct'], range(101))

    def test_a_long_list_is_not_read_from_a_pipe(self) -> None:
        # bash takes a pipe one byte a call: with the 300 descriptors of a device's server that was 13 ms a look instead of 6
        self.assertNotRegex((HERE / 'sample.sh').read_text(), r'(mapfile|readarray)[^\n]*<<<')

    def test_a_look_starts_few_programs(self) -> None:
        # every device pays for this as long as it lives: thirty programs a look were a quarter of what a resting device asks of the processor
        tools, log = self.root / 'bin', self.root / 'started'
        tools.mkdir()
        for name in ('awk', 'cat', 'date', 'df', 'grep', 'ls', 'ps', 'python3', 'readlink', 'rm', 'sed', 'stat', 'wc'):
            (tools / name).write_text(f'#!/bin/sh\necho {name} >> "{log}"\nexec "{shutil.which(name)}" "$@"\n')
            (tools / name).chmod(0o755)
        self.env = {'PATH': f'{tools}:/usr/bin:/bin'}
        self.pidfile.write_text('300\n')
        (self.proc / '100' / 'fd' / '0').symlink_to('/dev/null')
        self.assertEqual([row['app'] for row in self.sample(f': > "{log}"')], [300, 300])
        self.assertEqual(log.read_text().split(), ['readlink', 'df'])
        # the receipt itself is read again now and then, whatever its time says
        self.sample(f': > "{log}"', periods=40)
        self.assertEqual(log.read_text().split().count('python3'), 2)

    def test_a_device_that_does_nothing_is_looked_at_more_rarely(self) -> None:
        # the looks are a tenth of what a resting device asks of the processor
        self.pidfile.write_text('300\n')
        waits, app = self.root / 'waits', self.proc / '300' / 'stat'
        busy = self.root / 'busy'
        busy.write_text(f"300 (Foo) S {'0 ' * 10}900 0 {'0 ' * 6}9000 0\n")
        between = f'echo "$1" >> "{waits}"; if ((turn == 7)); then cp "{busy}" "{app}"; fi'
        self.sample(periods=10, each=between, period='15')
        self.assertEqual(waits.read_text().split(), ['15', '30', '45', '60', '60', '60', '60', '15', '30', '45'])

    def test_a_device_without_an_app_is_looked_at_as_ever(self) -> None:
        waits = self.root / 'waits'
        self.sample(periods=4, each=f'echo "$1" >> "{waits}"', period='15')
        self.assertEqual(waits.read_text().split(), ['15'] * 4)

    def test_rescan_switch_and_syntax(self):
        script = HERE / 'sample.sh'
        self.assertIn('FROSTLINE_SAMPLE_RESCAN', script.read_text())
        self.assertEqual(subprocess.run(['bash', '-n', str(script)]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
