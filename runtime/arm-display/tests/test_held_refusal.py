"""A job that crashes: how often it is started, and what its callers cost meanwhile. Compiled from the device host's own source.

MEASURED (iOS 26.5): healthd without sleepd, and ScreenTimeAgent without dmd, looked the missing name up 100,000 times in 35 s, a
processor's worth of work for nothing. And a job that crashed half a minute after each start was started again at once, for ever."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
LAUNCHER = (SRC / 'launcher.c').read_text()
DISPLAY = (SRC / 'display.c').read_text()


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}\n', start) + 3]


def defines(*names):
    return '\n'.join(re.search(r'^#define %s .*$' % name, LAUNCHER, re.M).group(0) for name in names) + '\n'


def run_c(program):
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler')
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 't.c', Path(d) / 't'
        c.write_text(program)
        done = subprocess.run([cc, '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-I', str(SRC), '-o', str(exe), str(c)], capture_output=True, text=True)
        if done.returncode:
            raise AssertionError('compile failed:\n' + done.stderr[-2000:])
        return subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30).stdout.split('\n')[:-1]


ENDS = '#include <stdio.h>\n' + defines('DAEMON_RELAUNCH_MAX', 'DAEMON_CRASH_RESET_S', 'DAEMON_LATE_CRASHES_MAX', 'DAEMON_UNSERVED_MAX') + (
    'struct daemon_end { int demand, loop; };\n' + function(LAUNCHER, 'static struct daemon_end daemon_end_of(') + function(LAUNCHER, 'static int daemon_left_it(')) + r'''
static void run(const char *what,int crashed,long up,int on_demand,int times) {
 int crashes=0,late=0; printf("%s",what);
 for(int i=0;i<times;i++){ struct daemon_end e=daemon_end_of(crashed,up,on_demand,&crashes,&late); if(e.loop)crashes=0; printf(" %c",e.loop?'L':e.demand?'d':'r'); }
 printf("\n");
}
int main(void) {
 run("clean",0,1,1,3); run("soon",1,2,1,6); run("late",1,40,1,12); run("kept",1,40,0,12);
 int crashes=0,late=0; daemon_end_of(1,2,1,&crashes,&late); daemon_end_of(1,2,1,&crashes,&late); daemon_end_of(1,40,1,&crashes,&late); printf("mixed %d %d\n",crashes,late);
 int left=0, waits[]={1,1,1,1,1,1,0,1,0,1,1,0,1,1,1}; printf("left"); for(int i=0;i<15;i++)printf(" %d",daemon_left_it(waits[i],&left)); printf("\n");
 return 0;
}
'''

HELD = r'''
#include <stdio.h>
#include "held_refusal.h"
int main(void) {
 struct refusals r={0}; unsigned asked=0,held=0; unsigned long long now=5;
 /* an asker that asks again the moment it is answered: how often in ten seconds */
 while(now<10005){ unsigned w=refusal_wait_ms(&r,now); asked++; if(w)held++; now+=w; if(!w&&asked%3==0)now++; }
 printf("spinning %u %u\n",asked,held);
 struct refusals reads={0}; held=0; for(int k=0;k<20;k++)for(int i=0;i<15;i++)held+=refusal_wait_ms(&reads,50+k*40ull+i)>0; printf("reads widgets %u\n",held);
 struct refusals slow={0}; held=0; for(int i=0;i<600;i++)held+=refusal_wait_ms(&slow,1000+i*100ull)>0; printf("ten a second %u\n",held);
 struct refusals once={0}; held=0; for(int k=0;k<5;k++)for(int i=0;i<REFUSALS_AT_ONCE;i++)held+=refusal_wait_ms(&once,1+k*2000ull)>0; printf("bursts %u\n",held);
 struct held_refusals h={0}; unsigned long long wait=9;
 printf("empty %u %llu\n",held_refusal_due(&h,0,&wait),wait);
 held_refusal_add(&h,7,1000); held_refusal_add(&h,8,1200);
 unsigned a=held_refusal_due(&h,400,&wait); printf("early %u %llu\n",a,wait);
 a=held_refusal_due(&h,1000,&wait); unsigned b=held_refusal_due(&h,1100,&wait); printf("due %u %u %llu\n",a,b,wait);
 a=held_refusal_due(&h,1300,&wait); printf("then %u %u\n",a,h.n);
 unsigned kept=0; for(unsigned i=0;i<HELD_REFUSALS+5;i++)kept+=(unsigned)held_refusal_add(&h,i+1,1); unsigned out=0,last=0,ordered=1;
 while((a=held_refusal_due(&h,2,&wait))){ ordered&=a==last+1; last=a; out++; }
 printf("full %u %u %u\n",kept,out,ordered);
 return 0;
}
'''


class Ends(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.said = {line.split(' ')[0]: line.split(' ')[1:] for line in run_c(ENDS)}

    def test_a_clean_end_waits_for_the_next_message(self):
        self.assertEqual(self.said['clean'], ['d'] * 3)

    def test_a_job_that_dies_at_once_is_started_five_times(self):
        self.assertEqual(self.said['soon'], ['r'] * 4 + ['L', 'r'])

    def test_a_job_that_crashes_later_is_started_by_a_message_only_and_not_for_ever(self):
        self.assertEqual(self.said['late'], ['d'] * 9 + ['L', 'd', 'd'])

    def test_a_job_that_is_kept_running_comes_back_as_before(self):
        self.assertEqual(self.said['kept'], ['r'] * 12)

    def test_a_late_crash_starts_the_count_of_quick_ones_anew(self):
        self.assertEqual(self.said['mixed'], ['1', '1'])

    def test_a_job_that_leaves_its_message_is_started_three_times(self):
        """MEASURED on iOS 26.5: managedappdistributiond ended well 1,614 times in 190 s and never took the message that started it."""
        self.assertEqual(self.said['left'], [str(int(i in (2, 5, 14))) for i in range(15)])
        reaper = function(LAUNCHER, 'static void *daemon_reaper(void *arg) {')
        waiting, counted, failed = (reaper.index(x) for x in ('int left=!crashed&&!terminated&&sp->on_demand?linux_display_job_waiting((long)pid):0;',
                                                              'if(!crashed&&daemon_left_it(left,&sp->unserved))loop=1;', 'int k=linux_display_job_fail((long)pid,cool);'))
        self.assertTrue(reaper.index('linux_display_job_reclaim((long)pid,2000,demand);') < waiting < counted < failed)
        self.assertLess(reaper.index('if(left)daemon_relaunch_throttle(sp);'), reaper.index('linux_display_job_demand_arm((long)pid);'), 'a second between two starts')

    def test_the_reaper_goes_by_it(self):
        reaper = function(LAUNCHER, 'static void *daemon_reaper(void *arg) {')
        self.assertIn('sp->on_demand&&!daemon_tag_is_top_app(sp->tag)', reaper)
        self.assertIn('int loop=end.loop,demand=end.demand;', reaper)
        self.assertIn('sp->relaunch=1; sp->on_demand=1; sp->state=1;', LAUNCHER, 'a job that is armed for its first message is one on demand: only those have the bound for late crashes')


class Held(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.said = {re.match(r'\D+', line).group(0).strip(): [int(n) for n in re.findall(r'\d+', line)] for line in run_c(HELD)}

    def test_one_that_asks_without_pause_asks_once_a_second(self):
        asked, held = self.said['spinning']
        self.assertLess(asked, 540, 'a fifth of a second of asking, then once a second')
        self.assertGreaterEqual(held, 9)

    def test_a_service_that_asks_often_and_works_in_between_waits_for_nothing(self):
        """MEASURED on iOS 26.5: the widgets' service asks about 15 times for each widget extension it reads; 15 of them took 15 s each."""
        self.assertEqual(self.said['reads widgets'], [0])

    def test_who_asks_now_and_then_waits_for_nothing(self):
        self.assertEqual(self.said['bursts'], [0])
        self.assertEqual(self.said['ten a second'], [0], 'a minute of ten questions a second')

    def test_answers_go_out_in_order_when_they_are_due(self):
        self.assertEqual(self.said['empty'], [0, 0])
        self.assertEqual(self.said['early'], [0, 600])
        self.assertEqual(self.said['due'], [7, 0, 100])
        self.assertEqual(self.said['then'], [8, 0])
        self.assertEqual(self.said['full'], [256, 256, 1])

    def test_only_a_refused_name_of_a_hosted_job_waits(self):
        line = next(l for l in DISPLAY.split('\n') if 'ld_refusal_held(fe,' in l)
        where = DISPLAY.index(line)
        self.assertIn('if(error==124&&!absent&&decoded&&(routine==207||routine==804)&&sender.val[5]!=(uint32_t)getpid())', DISPLAY[where - 300:where])
        self.assertLess(where, DISPLAY.index('registry_try_forward(&raw.h,request.name'))


GIVEN_UP = ("Frostline: the app asked iOS for the service com.apple.cald, which %s. What needs it ends with the framework's own error; "
            "a later question may start it again.")


class NotStarted(unittest.TestCase):
    """A job that somebody waits for, when the machine has no thread or no process left for it (launcher.c daemon_demand, daemon_start)."""

    def test_the_askers_hear_it_and_the_next_question_tries_again(self):
        got = run_c(r'''
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L
#define DAEMON_CRASH_COOLDOWN_S 10
static struct daemon_spec { char tag[16]; int state, relaunch, relaunches, service, by_app, given_up; const char *label; unsigned long long let_in_ms; } daemon_specs[2]={{"other",0,1,0,0,0,0,0,0},{"cald",1,1,0,'d',1,0,"com.apple.cald",0}};
static long daemon_pids[2]={70,DAEMON_DEMAND_PLACEHOLDER+1}, answer; static int daemon_count=2, ends_at_once, no_thread;
static int linux_display_job_fail(long owner,int cooldown) { printf("failed %ld for %d\n",owner>=DAEMON_DEMAND_PLACEHOLDER?owner-DAEMON_DEMAND_PLACEHOLDER:owner,cooldown); return 2; }
static long daemon_spawn(int idx) { daemon_pids[idx]=answer; if(ends_at_once)daemon_specs[idx].state=1; return answer; }
static int at_once(pthread_t *th,void *a,void *(*run)(void *),void *arg) { (void)a; memset(th,0,sizeof(*th)); if(no_thread)return 11; run(arg); return 0; }
#define pthread_create at_once
#define pthread_detach(th) (void)(th)
#undef stderr
#define stderr stdout
''' + ''.join(function(LAUNCHER, x) for x in ('static void service_given_up(', 'static void daemon_not_started(')) + 'static int service_has_room(int idx,long *now,long *most) { (void)idx; *now=*most=0; return 1; }\n' +
                    ''.join(function(LAUNCHER, x) for x in ('static long daemon_start(', 'static void *daemon_relaunch_main(', 'static void daemon_demand(long old_owner) {')) + r'''
static void ask(const char *what,long owner,long says) { answer=says; printf("%s\n",what); daemon_demand(owner); printf("state %d pid %ld\n",daemon_specs[1].state,daemon_pids[1]>=DAEMON_DEMAND_PLACEHOLDER?-1:daemon_pids[1]); }
int main(void) {
 long first=daemon_pids[1];
 ask("no process",first,-11); no_thread=1; ask("no thread",first,80); no_thread=0; ask("again",first,80); ask("while it runs",80,81);
 daemon_specs[1].state=1; ask("no process, and it ran before",80,-11);
 ends_at_once=1; ask("one that ends before we look",80,82); ends_at_once=0; ask("and is asked again",82,83);
 daemon_specs[1].state=1; ask("not confined",83,-96); return 0; }
''')
        self.assertEqual([x for x in got if not x.startswith('linux-display job-relaunch')], [
            'no process', 'failed 1 for 10', 'linux-display job-not-started tag=cald idx=1 error=-11 names_failed=2 cooldown_s=10', GIVEN_UP % 'could not be started', 'state 1 pid -1',
            'no thread', 'failed 1 for 10', 'linux-display job-not-started tag=cald idx=1 error=-1 names_failed=2 cooldown_s=10', 'state 1 pid -1',
            'again', 'state 0 pid 80', 'while it runs', 'state 0 pid 80',
            'no process, and it ran before', 'failed 80 for 10', 'linux-display job-not-started tag=cald idx=1 error=-11 names_failed=2 cooldown_s=10', 'state 1 pid 80',
            'one that ends before we look', 'state 1 pid 82', 'and is asked again', 'state 0 pid 83',
            'not confined', 'state 0 pid -96'])   # daemon_spawn has refused its names for good

    def test_a_burst_of_services_leaves_the_app_its_threads(self):
        """MEASURED on iOS 26.5: a hundred services in one moment took all 4,096 threads and processes that a phone may have, and the
        kernel then refused the app its own. All of them have started before their threads are there."""
        with tempfile.TemporaryDirectory() as d:
            got = run_c(r'''
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#define SERVICE_FILES "%s"
#define DAEMON_CRASH_COOLDOWN_S 10
struct daemon_spec { char tag[16]; int state, service, by_app, given_up; const char *label; unsigned long long let_in_ms; };
static struct daemon_spec daemon_specs[120]; static long daemon_pids[120]; static int daemon_count=120; static unsigned long long at=100000;
static unsigned long long daemon_mono_ms(void) { return at; }
static int linux_display_job_fail(long owner,int cooldown) { (void)owner; (void)cooldown; return 1; }
static int spawned; static long daemon_spawn(int idx) { spawned++; daemon_pids[idx]=1000+idx; return 1000+idx; }
#undef stderr
#define stderr stdout
''' % d + LAUNCHER[LAUNCHER.index('static void service_given_up('):LAUNCHER.index('static void *daemon_relaunch_main(')] + r'''
static void file(const char *name,const char *text) { char p[600]; snprintf(p,sizeof(p),SERVICE_FILES "%s",name); for(char *q=p+1;(q=strchr(q,'/'));q++){ *q=0; mkdir(p,0700); *q='/'; } FILE *f=fopen(p,"w"); fputs(text,f); fclose(f); }
static void burst(const char *what,int from,int n) { int before=spawned,refused=0; for(int i=from;i<from+n;i++)refused+=daemon_start(i)==-95; printf("%s: %d started, %d refused\n",what,spawned-before,refused); }
int main(void) {
 for(int i=0;i<120;i++){ daemon_specs[i].service=i<110?'d':0; daemon_specs[i].label="com.apple.cald"; daemon_specs[i].by_app=i==70; daemon_pids[i]=5000+i; }
 burst("nobody can say",0,1); at+=60000;
 char own[80]; snprintf(own,sizeof(own),"/proc/%ld/cgroup",(long)getpid()); file(own,"0::/a.slice/phone.service\n");
 file("/sys/fs/cgroup/a.slice/phone.service/pids.max","4096\n"); file("/sys/fs/cgroup/a.slice/phone.service/pids.current","500\n");
 burst("three",0,3); at+=60000;
 burst("a hundred",0,100); printf("asked again, pid %ld\n",daemon_pids[99]); burst("the phone's own jobs",110,10);
 at+=20000; burst("while they are young",100,5); at+=10000; burst("half a minute later",100,5); at+=60000;
 file("/sys/fs/cgroup/a.slice/phone.service/pids.current","3040\n"); burst("near the limit",0,1);
 file("/sys/fs/cgroup/a.slice/phone.service/pids.current","3032\n"); burst("one place left",0,1); at+=60000;
 file("/sys/fs/cgroup/a.slice/phone.service/pids.max","max\n"); burst("no limit",0,100);
 return 0; }
''')
        self.assertEqual([x for x in got if not x.startswith('linux-display') and 'Frostline' not in x], [
            'nobody can say: 1 started, 0 refused', 'three: 3 started, 0 refused', 'a hundred: 64 started, 36 refused', 'asked again, pid 5099',
            "the phone's own jobs: 10 started, 0 refused", 'while they are young: 0 started, 5 refused', 'half a minute later: 5 started, 0 refused',
            'near the limit: 0 started, 1 refused', 'one place left: 1 started, 0 refused', 'no limit: 100 started, 0 refused'])
        self.assertIn('linux-display service-no-room label=com.apple.cald tasks=500 started_lately=64 limit=4096', got)
        self.assertEqual([x for x in got if 'Frostline' in x], [GIVEN_UP % 'was not started: too many run at once, and this phone has 500 of the 4096 threads and processes it may have'])

    def test_what_does_not_stay_up_is_said_once_and_only_when_the_app_asked_for_it(self):
        got = run_c(r'''
#include <stdio.h>
#undef stderr
#define stderr stdout
struct daemon_spec { int service, by_app, given_up; const char *label; };
''' + function(LAUNCHER, 'static void service_given_up(') + r'''
int main(void) {
 struct daemon_spec app={'d',1,0,"com.apple.cald"}, partner={'d',0,0,"com.apple.partner"}, own={0,1,0,"com.apple.own"};
 for(int i=0;i<2;i++){ service_given_up(&partner,"x"); service_given_up(&own,"x"); service_given_up(&app,"ended with an error again and again"); }
 return 0; }
''')
        self.assertEqual(got, [GIVEN_UP % 'ended with an error again and again'])
        reaper = function(LAUNCHER, 'static void *daemon_reaper(void *arg) {')
        loop = reaper[reaper.index('if(loop) {'):reaper.index('} else if(!demand) {')]
        self.assertIn('service_given_up(sp,crashed?"ended with an error again and again":"ended again and again without an answer");', loop)

    def test_one_that_crashed_is_started_the_same_way(self):
        self.assertIn('sp->relaunches++; long np=daemon_start((int)idx);', function(LAUNCHER, 'static void *daemon_reaper(void *arg) {'))


if __name__ == '__main__':
    unittest.main()
