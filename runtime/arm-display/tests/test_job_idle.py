"""job_idle.h: the Metal daemons' idle exit (launcher.c daemon_idle_main), built with the host cc under AddressSanitizer and
UndefinedBehaviorSanitizer. No Apple frameworks or Mach calls."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#include <stdio.h>
#include "job_idle.h"

int main(int argc, char **argv) {
    printf("seconds %d\n", JIDLE_S);

    unsigned long long t = 0;
    { int rc = jidle_parse_stat("42 (iconservicesag) S 1 42 42 0 -1 4194560 10 0 0 0 150 25 0 0 20 0 9 0 5", &t); printf("parse-plain %d %llu\n", rc, t); }
    t = 0;
    { int rc = jidle_parse_stat("43 (a) b) (c) R 1 43 43 0 -1 0 0 0 0 0 7 3 0 0", &t); printf("parse-paren %d %llu\n", rc, t); }
    t = 0;
    { int rc = jidle_parse_stat("44 (x) S 1 44", &t); printf("parse-short %d %llu\n", rc, t); }
    printf("parse-none %d\n", jidle_parse_stat("no parenthesis here", &t));
    printf("parse-null %d\n", jidle_parse_stat(NULL, &t));

    /* a job sampled every 5 s with a 60 s idle time */
    struct jidle s = {0};
    int fired = -1;
    unsigned long long ticks = 1000;
    for (int k = 0; k <= 20; k++) {   /* idle from the first sample: fires at 60 s */
        if (jidle_step(&s, ticks, 10000 + k * 5000ULL, 60)) { fired = k * 5; break; }
    }
    printf("idle-fires-at %d\n", fired);
    struct jidle b = {0};
    fired = -1;
    for (int k = 0; k <= 40; k++) {   /* busy (100 ticks per 5 s) until 50 s, then idle: fires 60 s after the last busy sample */
        if (k <= 10) ticks += 100;
        if (jidle_step(&b, ticks, 10000 + k * 5000ULL, 60)) { fired = k * 5; break; }
    }
    printf("busy-then-idle-fires-at %d\n", fired);
    struct jidle q = {0};
    fired = -1;
    for (int k = 0; k <= 40; k++) {   /* a timer's tick every 10 s stays inside the slack: still idle */
        if (k % 2 == 0) ticks += 1;
        if (jidle_step(&q, ticks, 10000 + k * 5000ULL, 60)) { fired = k * 5; break; }
    }
    printf("slack-fires-at %d\n", fired);
    struct jidle o = {0};
    { int a = jidle_step(&o, 5, 1000, 0), b2 = jidle_step(&o, 5, 999999, 0); printf("off %d %d\n", a, b2); }
    struct jidle r = {0};   /* a counter that went backwards (a new process in the slot) opens a new window */
    jidle_step(&r, 500, 1000, 60);
    { int a = jidle_step(&r, 10, 70000, 60); int b2 = jidle_step(&r, 10, 131000, 60); printf("backwards %d %d\n", a, b2); }

    if (argc > 1) {   /* this process's own /proc stat */
        printf("self %d\n", jidle_ticks(argv[1], (long)getpid(), &t));
        printf("missing %d\n", jidle_ticks(argv[1], 0x7ffffffeL, &t));
    }
    return 0;
}
'''


class JobIdleTest(unittest.TestCase):
    def build_and_run(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'job_idle_test.c', Path(tmp) / 'job_idle_test'
            src.write_text('#include <unistd.h>\n' + PROGRAM)
            build = subprocess.run(['cc', '-std=c11', '-D_DEFAULT_SOURCE', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g',
                                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(HERE.parent),
                                    str(src), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=60,
                                 env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return dict(line.split(' ', 1) for line in run.stdout.splitlines())

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_idle_time_parse_and_window(self):
        got = self.build_and_run()
        self.assertEqual(got, {
            'seconds': '60',
            'parse-plain': '0 175', 'parse-paren': '0 10', 'parse-short': '-1 0', 'parse-none': '-1', 'parse-null': '-1',
            'idle-fires-at': '60', 'busy-then-idle-fires-at': '110', 'slack-fires-at': '60', 'off': '0 0', 'backwards': '0 1',
        })

    @unittest.skipUnless(shutil.which('cc') and os.path.isdir('/proc/self'), 'no host cc or /proc')
    def test_reads_a_live_process(self):
        got = self.build_and_run('/proc')
        self.assertEqual(got, {**{k: v for k, v in got.items() if k not in ('self', 'missing')}, 'self': '0', 'missing': '-1'})

    def test_the_launcher_wires_it_to_metal_daemons_only(self):
        src = (HERE.parent / 'launcher.c').read_text()
        self.assertIn('sp->idle_exit_s=dind?JIDLE_S:0;', src)
        self.assertNotIn('IDLE_EXIT_S', src)   # no knob: nothing claims an off switch
        self.assertIn('if(pid>0&&sp->relaunch&&sp->idle_exit_s)daemon_idle_start();', src)
        body = re.search(r'static void \*daemon_idle_main\(void \*arg\) \{(.*?)\n\}\n', src, re.S).group(1)
        # stopped as a RunningBoard terminate: marked terminating before the kill, so the reaper idles it instead of relaunching
        self.assertIn('daemon_end_to_demand(sp,pid,inst)', body)
        end = re.search(r'^static int daemon_end_to_demand\(.*?^\}', src, re.M | re.S).group(0)
        self.assertLess(end.index('__atomic_store_n(&sp->terminating,1'), end.index('kill((pid_t)pid,SIGKILL)'))
        for guard in ('!sp->relaunch', '!__atomic_load_n(&sp->live', '__atomic_load_n(&sp->state,__ATOMIC_ACQUIRE)!=0',
                      'st[i].instance!=inst', '"/Volumes/SystemRoot/proc"'):
            self.assertIn(guard, body)


if __name__ == '__main__':
    unittest.main()
