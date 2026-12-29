"""The phone's name table has room for every service of the launch list, and a list that does not fit ends the launch with the reason.

With 256 entries a list of 18 more services had 64 names refused, most of them of iOS's own view services, which are reserved last: the
phone came up without them, and only its log said so (MEASURED on iOS 26.5). These tests compile the production table and the launcher's
own reserve_names, and call run.py's check before the launch. Host-only."""
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
DISPLAY = REPO / 'runtime/arm-display'
WIRE, LAUNCHER, PROVIDER = [(DISPLAY / n).read_text() for n in ('bootstrap_wire.h', 'launcher.c', 'display.c')]
spec = importlib.util.spec_from_file_location('runner_under_test', REPO / 'runtime/app-runner/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

PROGRAM = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define MACH_PORT_RIGHT_RECEIVE 1
#define MACH_MSG_TYPE_MAKE_SEND 20
#define MACH_PORT_TYPE_DEAD_NAME 0x100000u
#define MACH_PORT_TYPE_RECEIVE 0x20000u
typedef uint32_t mach_port_type_t;
static uint32_t next_port; static int no_port;
static uint32_t mach_task_self(void) { return 1; }
static int mach_port_allocate(uint32_t t, int r, uint32_t *p) { (void)t; (void)r; if (no_port) return 6; *p = ++next_port; return 0; }
static int mach_port_insert_right(uint32_t t, uint32_t n, uint32_t p, int k) { (void)t; (void)n; (void)p; (void)k; return 0; }
static int mach_port_mod_refs(uint32_t t, uint32_t n, int r, int d) { (void)t; (void)n; (void)r; (void)d; return 0; }
static int mach_port_deallocate(uint32_t t, uint32_t n) { (void)t; (void)n; return 0; }
static int mach_port_type(uint32_t t, uint32_t n, mach_port_type_t *k) { (void)t; (void)n; *k = 0; return 0; }
#include "bootstrap_wire.h"
@PROVIDER@
static void linux_display_reserve_owner(const char *name, long pid) { bootstrap_reserve_owner(name, pid); }
@LAUNCHER@
static int job(int i, int names) {   /* a job with that many services, as run.py writes one */
 static char list[1 << 16]; size_t used = 0; list[0] = 0;
 for (int k = 0; k < names; k++) used += (size_t)snprintf(list + used, sizeof(list) - used, "%scom.apple.job%d.service%d", k ? "," : "", i, k);
 return reserve_names(list, 0);
}
int main(void) {
 int full = 0, jobs = 0, right = 1;
 for (; jobs < 350; jobs++) if (job(jobs, 4) != 4) { full = 1; break; }   /* the runtime's whole job list */
 printf("jobs=%d full=%d ", jobs, full);
 for (int i = 0; i < jobs; i++) for (int k = 0; k < 4; k++) { char n[64]; snprintf(n, sizeof(n), "com.apple.job%d.service%d", i, k); right &= bootstrap_reserved_find(n) != NULL; }
 printf("all found=%d again=%d ", right, job(0, 4));
 printf("made=%u ", next_port); int held = atomic_load(&bootstrap_reserved_n), rc = 0;
 while ((rc = job(jobs, 1)) == 1) jobs++;
 printf("over the end=%d taken=%d first one kept=%d ", rc, atomic_load(&bootstrap_reserved_n) == BOOTSTRAP_RESERVED_MAX && held < BOOTSTRAP_RESERVED_MAX, bootstrap_reserved_find("com.apple.job0.service0") != NULL);
 bootstrap_reserved_n = 0; no_port = 1; printf("no port=%d ", job(1, 2)); no_port = 0; printf("too long=%d many=%d\n", job(2, 2000), job(3, 120));
 return 0;
}
'''


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}\n', start) + 3]


class NameRoom(unittest.TestCase):
    def test_the_table_holds_the_runtime_s_whole_job_list_and_says_no_when_it_is_full(self):
        cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        program = PROGRAM.replace('@PROVIDER@', function(PROVIDER, 'static int display_reserve_name(') + function(PROVIDER, 'int linux_display_reserve_service('))
        program = program.replace('@LAUNCHER@', re.search(r'(?m)^#define JOB_NAMES_BYTES \d+', LAUNCHER).group(0) + '\n' + function(LAUNCHER, 'static int reserve_names('))
        with tempfile.TemporaryDirectory() as d:
            c, exe = Path(d) / 't.c', Path(d) / 't'
            c.write_text(program)
            done = subprocess.run([cc, '-O1', '-Wall', '-Wno-unused-function', '-I', str(DISPLAY), '-o', str(exe), str(c)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-3000:])
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout, 'jobs=350 full=0 all found=1 again=4 made=0 over the end=-1 taken=1 first one kept=1 no port=2 too long=-1 many=120\n')
        self.assertIn('reason=table-full', out.stderr)

    def test_a_name_gets_its_right_when_somebody_needs_it(self):
        """A phone reserves 401 names while its app waits and needs some fifty. MEASURED: their rights were 46 ms of every start."""
        cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        program = PROGRAM[:PROGRAM.index('@PROVIDER@')] + r'''
int main(void) {
 static struct bootstrap_lookup r; const char *n[] = {"com.apple.a", "com.apple.b", "com.apple.c"};
 for (int i = 0; i < 3; i++) if (bootstrap_reserve_name(n[i])) return 1;
 printf("reserved=%u ", next_port);
 strcpy(r.name, n[1]); uint32_t p = bootstrap_lookup_port(&r), q = bootstrap_lookup_port(&r);
 printf("asked=%u same=%d both=%d ", next_port, p && p == q, bootstrap_reserved_find(n[1])->recv_port == p);
 strcpy(r.name, n[2]); no_port = 1; printf("none=%u refused=%d ", bootstrap_lookup_port(&r), bootstrap_lookup_error(804, &r));
 no_port = 0; printf("later=%d error=%d the first untouched=%d\n", bootstrap_lookup_port(&r) != 0, bootstrap_lookup_error(804, &r), !bootstrap_reserved_find(n[0])->send_port);
 return 0;
}
'''
        with tempfile.TemporaryDirectory() as d:
            c, exe = Path(d) / 't.c', Path(d) / 't'
            c.write_text(program)
            done = subprocess.run([cc, '-O1', '-Wall', '-Wno-unused-function', '-I', str(DISPLAY), '-o', str(exe), str(c)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-3000:])
            said = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=60)
        self.assertEqual(said.stdout, 'reserved=0 asked=1 same=1 both=1 none=0 refused=124 later=1 error=0 the first untouched=1\n')
        # without a line of its own the phone would only seem to lack the service; before, such a launch ended with this reason
        self.assertEqual(said.stderr, ''.join('linux-display reserve-refused name=com.apple.c reason=port-allocation rc=6 n=%d\n' % n for n in (1, 2)))

    def test_whoever_takes_a_name_s_right_makes_it_first(self):
        """The check-in moves the receive right, the watch of a job's names and DisplayHost's own clients copy one: none of them may take 0."""
        for head in ('int linux_display_job_watch_owner(', 'int linux_display_start_diagnosticd_stub(', 'int linux_display_reserved_send_right('):
            self.assertIn('bootstrap_reserved_right(', function(PROVIDER, head), head)
        self.assertIn('else if(re&&re->owner>0&&pid_owner_match((long)sender.val[5],re->owner)&&(re->moved||bootstrap_reserved_right(re))) {', PROVIDER)
        self.assertIn('if(none){ failed++; continue; }', function(PROVIDER, 'int linux_display_job_fail('))
        self.assertIn('if(!e->recv_port||mach_port_get_attributes(', function(PROVIDER, 'int linux_display_job_drain_orphans('))

    def test_a_job_s_record_keeps_every_name_that_was_reserved(self):
        """The first pass reserves from the launch list, the start of the job gives the names their owner from its record: a record that cuts
        the list short leaves names that answer and that nobody serves."""
        self.assertEqual(LAUNCHER.count('char nb[JOB_NAMES_BYTES];'), 1)
        self.assertIn('#define DAEMON_TEXT_BYTES (JOB_NAMES_BYTES+1)', LAUNCHER)   # and the '=' before them
        self.assertIn('daemon_text(&sp->plist,"%s",plist)||', LAUNCHER)
        self.assertGreaterEqual(int(re.search(r'(?m)^#define JOB_NAMES_BYTES (\d+)', LAUNCHER).group(1)), 8192)

    def test_a_job_s_record_is_as_long_as_its_texts(self):
        """As arrays of 4 KB the texts of a job took 27 KB in DisplayHost, 3.2 MB a phone for about 120 jobs (MEASURED on the host)."""
        cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        record = LAUNCHER[LAUNCHER.index('#define DAEMON_TEXT_BYTES'):LAUNCHER.index('static struct daemon_spec daemon_specs[MAX_DAEMONS];')]
        with tempfile.TemporaryDirectory() as d:
            c, exe = Path(d) / 't.c', Path(d) / 't'
            c.write_text('''#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
%s
%s
int main(void) {
 struct daemon_spec s; memset(&s, 0, sizeof(s)); char *names = malloc(9000);
 memset(names, 'n', 8192); names[8192] = 0; int whole = daemon_text(&s.plist, "=%%s", names + 1);
 int kept = strlen(s.plist) == 8192, over = daemon_text(&s.plist, "=%%s", names), still = strlen(s.plist) == 8192;
 const char *first; daemon_text(&s.d_out, "%%s.%%d", "out", 1); first = s.d_out; daemon_text(&s.d_out, "%%s.%%d", "out", 2);
 printf("whole=%%d kept=%%d over=%%d still=%%d %%s %%s small=%%d\\n", whole, kept, over, still, first, s.d_out, sizeof(s) < 3200);
 return 0;
}
''' % (re.search(r'(?m)^#define JOB_NAMES_BYTES \d+', LAUNCHER).group(0), record))
            done = subprocess.run([cc, '-O1', '-Wall', '-Werror', '-o', str(exe), str(c)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(out, 'whole=0 kept=1 over=-1 still=1 out.1 out.2 small=1\n')

    def test_the_launcher_ends_a_launch_whose_names_were_refused(self):
        spawn = function(LAUNCHER, 'static int spawn_daemons(')
        self.assertRegex(spawn, r'if\(rn<0\)\{ fprintf\(stderr,"linux-display daemon-list refused=names[^\n]*return 13; \}')

    def test_the_launcher_has_a_place_for_every_job(self):
        """The jobs of a plain start (the recorded launch plan), the runtime's 64 view services, and 64 more for the runner's own helpers and
        for extensions, which take a place each while the phone runs; and every service of iOS that an app may ask for by its name (382 in iOS 26.5,
        ui-runtime-inputs/service_table.py)."""
        argv = json.loads((Path(__file__).resolve().parent / 'fixtures/launch-plan-26.5.json').read_text())['plain']['argv']
        jobs = sum(argv.count(flag) for flag in ('--launchd-job', '--launchd-demand-job', '--framework-xpc-service'))
        self.assertGreater(jobs, 25)
        self.assertGreaterEqual(int(re.search(r'(?m)^#define MAX_DAEMONS (\d+)', LAUNCHER).group(1)), jobs + 64 + 64 + 400)

    def test_run_py_counts_before_the_launch(self):
        self.assertRegex((REPO / 'runtime/app-runner/run.py').read_text(),
                         r"record\['job_name_room'\] = job_name_room\(daemons, [^\n]*\n +env\['LINUX_DISPLAY_DAEMONS'\] = ':'\.join\(daemons\)")
        jobs = ['/bin/j%d|=com.a.j%d,com.a.shared|j%d' % (i, i, i) for i in range(100)] + ['/bin/none|=|none', '/bin/plist|/x.plist|plist']
        self.assertEqual(runner.job_name_room(jobs, WIRE), {'names': 101, 'table': int(re.search(r'BOOTSTRAP_RESERVED_MAX (\d+)', WIRE).group(1))})
        with self.assertRaisesRegex(RuntimeError, r'102 jobs name 101 services, the table holds 200 and 128 of them'):
            runner.job_name_room(jobs, '#define BOOTSTRAP_RESERVED_MAX 200\n')


if __name__ == '__main__':
    unittest.main()
