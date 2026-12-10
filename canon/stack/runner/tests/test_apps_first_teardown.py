"""p-crashes (AUDIT-1207): at the end of a test generation the app under test dies before DisplayHost's connections close.

MEASURED on the 4.38.32 board (153 kept app runs): 133 ended in exit() called by BackBoardServices' invalidation handler
("backboardd must have unloaded, exiting") because DisplayHost closed its HID delivery/observer/BackBoard connections, or
died of run.py's killpg(SIGTERM), while the application job (own session) was still alive; 16 of those exits crashed
(C++ statics: "mutex lock failed: Invalid argument"; Darling's native exit: native-fault pc ..F158). On a Mac the end of
the test SIGKILLs the app. These tests compile launcher.c's own functions with a stand-in app that exit()s when its
provider connection closes, the way BackBoardServices does, and check that it is SIGKILLed first on both paths."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[4] / 'runtime/arm-display'
LAUNCHER = (SRC / 'launcher.c').read_text()
CHILD = (SRC / 'linux_child.c').read_text()


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}\n', start) + 3]


def run_c(program, *args):
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler')
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 't.c', Path(d) / 't'
        c.write_text(program)
        done = subprocess.run([cc, '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-pthread', '-o', str(exe), str(c)],
                              capture_output=True, text=True)
        if done.returncode:
            raise AssertionError('compile failed:\n' + done.stderr[-3000:])
        return subprocess.run([str(exe), *args, d], check=True, capture_output=True, text=True, timeout=60).stdout


# The stand-in provider: daemon slots as in launcher.c, one reaper thread per job (waitpid, then live=0, as daemon_reaper),
# an "app" job (top_app=1) and a plain daemon (top_app=0), each in its own session and each holding the read end of a pipe
# whose write end is the provider's "connection". A job that reads EOF writes <dir>/<name>.exited and calls exit(): the
# BackBoardServices invalidation path. Mode child-exit: the provider ends its child (linux_display_apps_first when armed),
# then closes the connections (linux_display_child_exited). Mode sigterm: the provider is SIGTERMed (run.py end_generation).
PROGRAM = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#define MAX_DAEMONS 8
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L
struct daemon_spec { int terminating; unsigned long long instance; int live; int top_app; };
static long daemon_pids[MAX_DAEMONS];
static int daemon_count;
static struct daemon_spec daemon_specs[MAX_DAEMONS];
static int status_of[MAX_DAEMONS];
static int conn[MAX_DAEMONS];
%(kill)s
%(first)s
%(handler)s
%(arm)s
static void *reaper(void *arg) {
 long i=(long)arg; int st=0; waitpid((pid_t)daemon_pids[i],&st,0); status_of[i]=st;
 __atomic_store_n(&daemon_specs[i].live,0,__ATOMIC_RELEASE); return NULL;
}
static void spawn(const char *dir,const char *name,int top_app) {
 int p[2]; if(pipe(p))exit(90);
 pid_t pid=fork();
 if(pid==0){ setsid(); close(p[1]); for(int k=0;k<daemon_count;k++)close(conn[k]);   /* a job holds only its own end */
  int null=open("/dev/null",O_WRONLY); if(null>=0){ dup2(null,1); close(null); }
  char b; while(read(p[0],&b,1)>0){}
  char path[512]; snprintf(path,sizeof path,"%%s/%%s.exited",dir,name);
  int fd=open(path,O_WRONLY|O_CREAT|O_TRUNC,0600); if(fd>=0)close(fd);
  exit(0); }
 close(p[0]); int i=daemon_count;
 daemon_pids[i]=pid; conn[i]=p[1]; daemon_specs[i].top_app=top_app; daemon_specs[i].live=1; daemon_count++;
 pthread_t th; pthread_create(&th,NULL,reaper,(void *)(long)i); pthread_detach(th);
}
static void close_connections(void){ for(int i=0;i<daemon_count;i++)close(conn[i]); }
/* No fixed sleep stands in for an exit: each check waits for the event it reads. HANG_MS only bounds a hang. */
#define HANG_MS 20000   /* two waits in a row stay under run_c's 60 s timeout, so a hang prints its failing line */
static int ended(long pid) {   /* a job that is not this process's child: 1 once it has ended (a zombie has: exit() is done) */
 int fd=(int)syscall(SYS_pidfd_open,(pid_t)pid,0); if(fd<0)return errno==ESRCH;
 struct pollfd p={fd,POLLIN,0}; int r=poll(&p,1,HANG_MS); close(fd); return r==1;
}
static void reaped(int i) {    /* this process's own job: until its reaper has seen it end */
 for(int ms=0;ms<HANG_MS&&__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE);ms++)usleep(1000);
}
static int exists(const char *dir,const char *name){ char p[512]; snprintf(p,sizeof p,"%%s/%%s.exited",dir,name); return !access(p,F_OK); }
int main(int argc,char **argv) {
 const char *mode=argv[1], *dir=argv[argc-1]; int armed=!strcmp(argv[2],"armed");
 if(!strcmp(mode,"child-exit")){
  spawn(dir,"app",1); spawn(dir,"lsd",0);
  usleep(100000);
  if(armed)linux_display_apps_first("child-exit");
  close_connections();                                   /* linux_display_child_exited: the provider's connections close */
  reaped(0); reaped(1);                                  /* each job has ended, killed or by its own exit() */
  printf("app exited=%%d killed=%%d terminating=%%d\n",exists(dir,"app"),
         !daemon_specs[0].live&&WIFSIGNALED(status_of[0])&&WTERMSIG(status_of[0])==SIGKILL,daemon_specs[0].terminating);
  printf("lsd exited=%%d terminating=%%d\n",exists(dir,"lsd"),daemon_specs[1].terminating);
  return 0;
 }
 /* sigterm: a provider process; this process stands in for run.py */
 int ready[2]; if(pipe(ready))return 91;
 pid_t provider=fork();
 if(provider==0){ close(ready[0]); fcntl(ready[1],F_SETFD,FD_CLOEXEC); if(armed)apps_first_sigterm_arm();
  spawn(dir,"app",1); spawn(dir,"lsd",0);
  char pidline[64]; int n=snprintf(pidline,sizeof pidline,"%%ld %%ld\n",daemon_pids[0],daemon_pids[1]);
  if(write(ready[1],pidline,n)!=n)_exit(92);
  for(;;)pause(); }
 close(ready[1]); char buf[64]={0}; if(read(ready[0],buf,sizeof buf-1)<=0)return 93;
 long app=0,lsd=0; sscanf(buf,"%%ld %%ld",&app,&lsd);
 usleep(100000);
 kill(provider,SIGTERM);                                 /* end_generation(proc, SIGTERM) */
 int st=0; waitpid(provider,&st,0);
 /* the jobs are orphans now: whoever adopts them reaps them when it gets to it, and kill(pid, 0) finds a zombie alive */
 int app_alive=!ended(app), lsd_ended=ended(lsd);
 printf("provider signaled=%%d sig=%%d\n",WIFSIGNALED(st),WIFSIGNALED(st)?WTERMSIG(st):0);
 printf("app exited=%%d alive=%%d\n",exists(dir,"app"),app_alive);
 printf("lsd exited=%%d\n",lsd_ended&&exists(dir,"lsd"));
 kill((pid_t)app,SIGKILL); kill((pid_t)lsd,SIGKILL);
 return 0;
}
'''


def program():
    return PROGRAM % dict(kill=function(LAUNCHER, 'static int apps_first_kill(int wait_ms) {'),
                          first=function(LAUNCHER, 'void linux_display_apps_first(const char *why) {'),
                          handler=function(LAUNCHER, 'static void apps_first_sigterm(int sig) {'),
                          arm=function(LAUNCHER, 'static void apps_first_sigterm_arm(void) {'))


class AppsFirst(unittest.TestCase):
    def test_child_exit_kills_the_app_before_the_connections_close(self):
        self.assertEqual(run_c(program(), 'child-exit', 'armed').splitlines(),
                         ['app exited=0 killed=1 terminating=1',   # SIGKILLed, an orderly stop for the reaper; it never ran exit()
                          'lsd exited=1 terminating=0'])           # every other job is left to the provider's own order

    def test_child_exit_without_it_the_app_runs_exit(self):
        """the model reproduces the board: the app's connection closes while it lives, and it calls exit()"""
        self.assertIn('app exited=1 killed=0 terminating=0', run_c(program(), 'child-exit', 'off'))

    def test_sigterm_kills_the_app_then_the_provider_ends_as_sigterm(self):
        out = run_c(program(), 'sigterm', 'armed').splitlines()
        self.assertEqual(out[:2], ['provider signaled=1 sig=15', 'app exited=0 alive=0'])

    def test_sigterm_without_it_the_app_outlives_the_provider_and_runs_exit(self):
        out = run_c(program(), 'sigterm', 'off').splitlines()
        self.assertEqual(out[:2], ['provider signaled=1 sig=15', 'app exited=1 alive=0'])


class Wiring(unittest.TestCase):
    def test_every_generation_end_kills_the_apps_first(self):
        wait = function(CHILD, 'int linux_display_wait_child(long child) {')
        self.assertLess(wait.index('linux_display_apps_first("child-exit");'), wait.index('linux_display_child_exited(child);'))
        loop = function(LAUNCHER, 'static int app_child_wait_loop(')
        ends = [m.start() for m in re.finditer(r'linux_display_child_exited\(child\);', loop)]
        self.assertTrue(ends)
        for at in ends:
            self.assertTrue(loop[:at].rstrip().endswith('linux_display_apps_first("child-exit");'), loop[at - 120:at + 40])

    def test_the_sigterm_handler_is_armed_with_daemons_stop(self):
        self.assertIn('   if(daemon_count>0)apps_first_sigterm_arm();', LAUNCHER)
        self.assertIn('atexit(daemons_stop)', LAUNCHER[LAUNCHER.index('if(daemon_count>0)apps_first_sigterm_arm();'):][:300])

    def test_a_spawned_job_records_whether_it_is_an_application(self):
        spawn = LAUNCHER[LAUNCHER.index('daemon_pids[idx]=pid; sp->started=daemon_mono_s();'):]
        self.assertIn('__atomic_store_n(&sp->top_app,daemon_tag_is_top_app(tag),__ATOMIC_RELEASE);', spawn[:400])


if __name__ == '__main__':
    unittest.main()
