"""lab 3 v196: how long a hosted launchd job is down after it dies, compiled from the device host's own source.

MEASURED (lab 3 v195): a warm claim stopped securityd, trustd and containermanagerd (up ~10 s) and each was back 3.07 s later:
job_reclaim waited its full 2000 ms for receive rights whose ports had died with the job (no port-destroyed notification
returned a right in 479 Lab 3 runs), then the reaper slept a fixed 1 s. These tests pin the two rules that replaced that:
- job_reclaim waits only while a moved right can still come back (its name is not yet a dead name);
- the relaunch throttle spaces spawns (launchd's ThrottleInterval), it is not a pause after every exit."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[4] / 'runtime/arm-display'
LAUNCHER = (SRC / 'launcher.c').read_text()
DISPLAY = (SRC / 'display.c').read_text()
WIRE = (SRC / 'bootstrap_wire.h').read_text()


def function(source, signature):
    start = source.index(signature)
    line = source[start:source.index('\n', start)]
    if line.rstrip().endswith('}'):   # a one-line definition
        return line + '\n'
    return source[start:source.index('\n}\n', start) + 3]


def _cc(cc, exe, c):
    done = subprocess.run([cc, '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-o', str(exe), str(c)], capture_output=True, text=True)
    if done.returncode:
        raise AssertionError('compile failed:\n' + done.stderr[-2000:])


def run_c(program):
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler')
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 't.c', Path(d) / 't'
        c.write_text(program)
        _cc(cc, exe, c)
        return subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30).stdout


THROTTLE = r'''
#include <stdio.h>
#include <time.h>
#include <unistd.h>
struct daemon_spec { unsigned long long started_ms; };
%(define)s
%(mono)s
%(throttle)s
int main(void) {
 struct daemon_spec sp;
 sp.started_ms=0; printf("never %%u\n",daemon_relaunch_throttle(&sp));
 sp.started_ms=daemon_mono_ms()-10000; printf("long %%u\n",daemon_relaunch_throttle(&sp));
 sp.started_ms=daemon_mono_ms()-300;
 unsigned long long t=daemon_mono_ms(); unsigned slept=daemon_relaunch_throttle(&sp);
 printf("short %%u %%llu\n",slept,daemon_mono_ms()-t);
 return 0;
}
'''

RECLAIM = r'''
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef unsigned mach_port_t; typedef unsigned mach_port_type_t; typedef int kern_return_t;
#define MACH_PORT_TYPE_DEAD_NAME 0x100000u
#define MACH_PORT_RIGHT_RECEIVE 1
#define MACH_MSG_TYPE_MAKE_SEND 20
struct bootstrap_reserved_entry { char name[64]; long owner; int moved; mach_port_t recv_port, send_port; };
static struct bootstrap_reserved_entry bootstrap_reserved[4];
static atomic_int bootstrap_reserved_n;
static mach_port_t dead[8]; static int ndead, slept_ms, next_port=100, die_after_ms=-1;
static mach_port_t mach_task_self(void){ return 1; }
static kern_return_t mach_port_type(mach_port_t task,mach_port_t name,mach_port_type_t *type) {
 (void)task; *type=0;
 for(int i=0;i<ndead;i++) if(dead[i]==name)*type=MACH_PORT_TYPE_DEAD_NAME;
 if(die_after_ms>=0&&slept_ms>=die_after_ms&&name==11)*type=MACH_PORT_TYPE_DEAD_NAME;
 return 0;
}
static kern_return_t mach_port_allocate(mach_port_t t,int r,uint32_t *p){ (void)t; (void)r; *p=(uint32_t)next_port++; return 0; }
static kern_return_t mach_port_insert_right(mach_port_t t,uint32_t a,uint32_t b,int c){ (void)t; (void)a; (void)b; (void)c; return 0; }
static kern_return_t mach_port_deallocate(mach_port_t t,mach_port_t p){ (void)t; (void)p; return 0; }
static int fake_usleep(unsigned us){ slept_ms+=(int)(us/1000); return 0; }
#define usleep fake_usleep
%(dead)s
%(reclaim)s
static void entry(int i,long owner,int moved,mach_port_t port){
 memset(&bootstrap_reserved[i],0,sizeof(bootstrap_reserved[i])); snprintf(bootstrap_reserved[i].name,64,"svc%%d",i);
 bootstrap_reserved[i].owner=owner; bootstrap_reserved[i].moved=moved; bootstrap_reserved[i].recv_port=port; bootstrap_reserved[i].send_port=port;
}
int main(void) {
 /* both moved rights died with the job: no wait, both replaced */
 entry(0,42,1,10); entry(1,42,1,11); atomic_store(&bootstrap_reserved_n,2); dead[0]=10; dead[1]=11; ndead=2; slept_ms=0;
 int back=linux_display_job_reclaim(42,2000,0);
 printf("dead slept=%%d back=%%d fresh_moved=%%d,%%d\n",slept_ms,back,bootstrap_reserved[0].moved,bootstrap_reserved[1].moved);
 /* one right is still alive (in flight back): wait for it, to the bound */
 entry(0,42,1,10); entry(1,42,1,11); ndead=1; dead[0]=10; slept_ms=0;
 linux_display_job_reclaim(42,2000,0);
 printf("live slept=%%d\n",slept_ms);
 /* the live one dies while we wait: stop then */
 entry(0,42,1,10); entry(1,42,1,11); ndead=1; dead[0]=10; slept_ms=0; die_after_ms=300;
 linux_display_job_reclaim(42,2000,0);
 printf("dies slept=%%d\n",slept_ms);
 /* a right the job never took is returned as it is, at once */
 die_after_ms=-1; entry(0,42,0,10); atomic_store(&bootstrap_reserved_n,1); ndead=0; slept_ms=0;
 back=linux_display_job_reclaim(42,2000,1);
 printf("held slept=%%d back=%%d owner=%%ld\n",slept_ms,back,bootstrap_reserved[0].owner);
 return 0;
}
'''


class RelaunchThrottle(unittest.TestCase):
    def test_throttle_spaces_spawns_instead_of_pausing_after_every_exit(self):
        define = re.search(r'#define DAEMON_RELAUNCH_THROTTLE_S \d+', LAUNCHER)[0]
        out = run_c(THROTTLE % {'define': define, 'mono': function(LAUNCHER, 'static unsigned long long daemon_mono_ms(void)'),
                                'throttle': function(LAUNCHER, 'static unsigned daemon_relaunch_throttle(')})
        lines = dict(line.split(' ', 1) for line in out.splitlines())
        self.assertEqual(lines['never'], '0')
        self.assertEqual(lines['long'], '0', 'a job up longer than the interval relaunches at once')
        slept, elapsed = map(int, lines['short'].split())
        self.assertTrue(600 <= slept <= 700 and elapsed >= slept, out)

    def test_crash_relaunch_uses_it(self):
        reaper = function(LAUNCHER, 'static void *daemon_reaper(void *arg) {')
        self.assertNotIn('sleep(DAEMON_RELAUNCH_THROTTLE_S)', reaper)
        self.assertIn('daemon_relaunch_throttle(sp)', reaper)
        self.assertIn('sp->started_ms=daemon_mono_ms();', LAUNCHER)


class Reclaim(unittest.TestCase):
    def test_waits_only_for_rights_that_can_still_come_back(self):
        out = run_c(RECLAIM % {'dead': function(WIRE, 'static inline int reserved_port_dead(uint32_t name)'),
                               'reclaim': function(DISPLAY, 'int linux_display_job_reclaim(long pid,int wait_ms,int demand)')})
        lines = dict(line.split(' ', 1) for line in out.splitlines())
        self.assertEqual(lines['dead'], 'slept=0 back=0 fresh_moved=0,0', 'dead rights are replaced at once')
        self.assertEqual(lines['live'], 'slept=2000', 'a right still in flight is waited for up to the bound')
        self.assertEqual(lines['dies'], 'slept=300', 'the wait ends when the last pending right dies')
        self.assertEqual(lines['held'], 'slept=0 back=1 owner=-42')


if __name__ == '__main__':
    unittest.main()
