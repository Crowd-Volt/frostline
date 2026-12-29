"""iOS's own services by name: the table that the Python side makes from a runtime's launch lists, read by DisplayHost's own reader.

Before, a phone knew the services that a list in launch.py named, and an app that asked for another one was refused without a word."""
import importlib.util
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_held_refusal import DISPLAY, LAUNCHER, SRC, function, run_c  # noqa: E402

spec = importlib.util.spec_from_file_location('service_table', SRC.parent / 'ui-runtime-inputs/service_table.py')
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)

READ = r'''
#include <stdio.h>
#include <fcntl.h>
#include "service_table.h"
int main(void) {
 static char text[1<<20]; FILE *f=fopen("%(table)s","rb"); size_t n=fread(text,1,sizeof(text),f); struct service_table t; struct service_job j; char out[4096]; int quiet;
 const char *ask[]={%(ask)s,NULL};
 printf("open %%d\n",service_table_open(&t,text,n));
 for(int i=0;ask[i];i++){ const char *line=service_table_find(&t,ask[i],&quiet);
  if(!line||service_job_read(&t,line,&j)){ printf("%%s nobody\n",ask[i]); continue; }
  printf("%%s quiet=%%d",ask[i],quiet);
  for(int k=0;k<SVC_FIELDS;k++){ service_field(&j,k,out,sizeof(out)); printf(" [%%s]",out); }
  printf("\n"); }
 struct service_table bad; char *copy=text; char keep=copy[n-1];
 printf("cut %%d",service_table_open(&bad,text,n-1)); copy[n-1]='x'; printf(" no end %%d",service_table_open(&bad,text,n)); copy[n-1]=keep;
 copy[0]='F'; printf(" another file %%d",service_table_open(&bad,text,n)); printf(" empty %%d\n",service_table_open(&bad,text,0));
 return 0;
}
'''


def runtime(folder, jobs, services=()):
    """a small runtime: launch lists and the programs they name"""
    root = Path(folder)
    for where, doc in jobs:
        file = root / 'System/Library' / where / ('%s.plist' % doc['Label'])
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(plistlib.dumps(doc))
        program = doc.get('Program') or (doc.get('ProgramArguments') or [''])[0]
        if program and not doc['Label'].endswith('.gone'):
            (root / program.lstrip('/')).parent.mkdir(parents=True, exist_ok=True)
            (root / program.lstrip('/')).write_bytes(b'')
    for bundle, name in services:
        (root / bundle).mkdir(parents=True)
        (root / bundle / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': name, 'CFBundleExecutable': 'run'}))
        (root / bundle / 'run').write_bytes(b'')
    return root


JOBS = [
    ('LaunchDaemons', {'Label': 'com.apple.cald', 'Program': '/usr/libexec/cald', 'ProgramArguments': ['cald', '--one', 'two words'], 'UserName': 'mobile',
                       'MachServices': {'com.apple.cal': True, 'com.apple.cal.more': {'ResetAtClose': True}, 'com.apple.cal.view': {'_ExperimentalNonLaunching': True}},
                       'EnvironmentVariables': {'A': '1', 'B': 'x=y'}, 'EnableTransactions': True}),
    ('LaunchDaemons', {'Label': 'com.apple.rtcreportingd', 'Program': '/usr/libexec/rtcreportingd', 'MachServices': {'com.apple.rtcreportingd': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.nothing.gone', 'Program': '/usr/libexec/nothing', 'MachServices': {'com.apple.nothing': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.off', 'Program': '/usr/libexec/off', 'Disabled': True, 'MachServices': {'com.apple.off': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.fontservicesd', 'Program': '/usr/libexec/fonts', 'MachServices': {'com.apple.everybody': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.mobile.installd', 'Program': '/usr/libexec/installd', 'MachServices': {'com.apple.mobile.installd': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.biomed', 'Program': '/usr/libexec/biomed', 'MachServices': {'com.apple.biome': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.akd', 'Program': '/usr/libexec/akd', 'MachServices': {'com.apple.akd': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.cloudd', 'Program': '/usr/libexec/cloudd',
                       'MachServices': {'com.apple.cloudasset.cloudd': True, 'com.apple.cloudd': True, 'com.apple.cloudd.cache-delete': True}}),
    ('LaunchDaemons', {'Label': 'com.apple.nameless', 'Program': '/usr/libexec/nameless'}),
    ('LaunchDaemons', {'Label': 'com.apple.pass', 'Program': '/usr/libexec/pass', 'MachServices': {'com.apple.AuthenticationServices.AutoFill': True, 'com.apple.pass': True}}),
    ('LaunchAgents', {'Label': 'com.apple.second', 'ProgramArguments': ['/usr/libexec/other/cald'], 'MachServices': {'com.apple.second': True, 'com.apple.cal': True}}),
    ('LaunchAgents', {'Label': 'com.apple.second.sync', 'ProgramArguments': ['/usr/libexec/other/cald'], 'LimitLoadToSessionType': 'PostLogOutSync',
                      'MachServices': {'com.apple.sync': True}}),
    ('LaunchAngels', {'Label': 'com.apple.sheet', 'Program': '/System/Library/CoreServices/Sheet.app/Sheet', 'MachServices': {'com.apple.sheet': True}}),
]
SERVICES = [('System/Library/Frameworks/Maps.framework/XPCServices/Draw.xpc', 'com.apple.maps.draw')]


class ReadByTheDisplayHost(unittest.TestCase):
    def ask(self, *names):
        with tempfile.TemporaryDirectory() as d:
            root = runtime(Path(d) / 'root', JOBS, SERVICES)
            (Path(d) / 't').write_bytes(T.table(T.jobs(root)))
            return run_c(READ % {'table': Path(d) / 't', 'ask': ', '.join('"%s"' % n for n in names)})

    def test_every_name_finds_its_job_and_no_other(self):
        got = self.ask('com.apple.cal', 'com.apple.cal.view', 'com.apple.second', 'com.apple.maps.draw', 'com.apple.ca', 'com.apple.cal.more.x', 'a', 'z', '')
        cal = '[%s] [com.apple.cald] [cald] [/usr/libexec/cald] [com.apple.cal,com.apple.cal.more,com.apple.cal.view] [--one|two words] [A=1|B=x=y] [] []'
        self.assertEqual(got[:-1], [
            'open 0',
            'com.apple.cal quiet=0 ' + cal % 'dsi--',
            'com.apple.cal.view quiet=1 ' + cal % 'dsi--',
            'com.apple.second quiet=0 [ds---] [com.apple.second] [cald_2] [/usr/libexec/other/cald] [com.apple.second] [] [] [] []',
            'com.apple.maps.draw quiet=0 [xsi--] [com.apple.maps.draw] [run] [/System/Library/Frameworks/Maps.framework/XPCServices/Draw.xpc/run] [com.apple.maps.draw] [] [] [Maps] []',
            'com.apple.ca nobody', 'com.apple.cal.more.x nobody', 'a nobody', 'z nobody', ' nobody'])

    def test_what_does_not_start_is_there_with_its_reason(self):
        got = self.ask('com.apple.rtcreportingd', 'com.apple.nothing', 'com.apple.sheet', 'com.apple.off', 'com.apple.sync', 'com.apple.AuthenticationServices.AutoFill', 'com.apple.pass')
        self.assertIn('[dn---] ', got[1])
        self.assertTrue(got[1].endswith('[it sends usage reports to Apple]'), got[1])
        self.assertIn('[dm---] ', got[2])
        self.assertIn('[an---] ', got[3])
        self.assertEqual(got[4:6], ['com.apple.off nobody', 'com.apple.sync nobody'])
        self.assertIn('AutoFill quiet=1 [ds---] ', got[6])
        self.assertIn('com.apple.pass quiet=0 ', got[7])

    def test_a_file_that_is_no_table_is_refused(self):
        self.assertEqual(self.ask('a')[-1], 'cut -1 no end -1 another file -1 empty -1')

    def test_every_name_of_a_large_table_is_found(self):
        jobs = [('LaunchDaemons', {'Label': 'com.apple.j%d' % i, 'Program': '/usr/libexec/j%d' % i, 'MachServices': {'com.apple.j%d%s' % (i, '.x' * k): True for k in range(4)}})
                for i in range(400)]
        with tempfile.TemporaryDirectory() as d:
            rows = T.jobs(runtime(Path(d) / 'root', jobs))
            (Path(d) / 't').write_bytes(T.table(rows))
            names = [n for r in rows for n in r['names'] if r['program']]
            got = run_c(READ % {'table': Path(d) / 't', 'ask': ', '.join('"%s"' % n for n in names)})
            self.assertEqual(len(names), 1600)
            self.assertEqual([line.split(' ')[0] for line in got[1:-1] if ' nobody' not in line], names)
            for line in got[1:-1]:
                self.assertIn('[com.apple.%s]' % line.split(' ')[0].split('.')[2], line)


PROGRAM = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include "service_table.h"
#define JOB_NAMES_BYTES %(names_bytes)s
#define DAEMON_TEXT_BYTES (JOB_NAMES_BYTES+1)
#define MAX_DAEMONS 12
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000
%(record)s
static struct daemon_spec daemon_specs[MAX_DAEMONS];
static long daemon_pids[MAX_DAEMONS]; static int daemon_count, device_host, daemons_stopping;
static const char *daemon_status_paths[MAX_DAEMONS], *daemon_image="/image", *daemon_prefix="/prefix";
static pthread_mutex_t ext_spawn_lock=PTHREAD_MUTEX_INITIALIZER;
static int daemon_tag_is_top_app(const char *tag) { return !strcmp(tag,"uitarget"); }
/* the name table of display.c, in small */
static struct { char name[128]; long owner; } table[64]; static int table_n; static const char *served="com.apple.mine";
int linux_display_name_served(const char *n) { if(!strcmp(n,served))return 1; for(int i=0;i<table_n;i++)if(!strcmp(table[i].name,n))return 1; return 0; }
int linux_display_reserve_service(const char *n) { snprintf(table[table_n++].name,128,"%%s",n); return 0; }
void linux_display_reserve_owner(const char *n,long owner) { for(int i=0;i<table_n;i++)if(!strcmp(table[i].name,n))table[i].owner=owner; }
int linux_display_job_reclaim(long owner,int stopping,int relaunch) { int k=0; for(int i=0;i<table_n;i++)k+=table[i].owner==owner; printf("reclaim names=%%d relaunch=%%d\n",k,relaunch); return k; }
static int daemon_prewarm_start(int idx,int ms) { printf("start %%d in %%d\n",idx,ms); return 1; }
static const char *resolve(const char *p) { return !strncmp(p,"/Volumes/SystemRoot",19)?p+19:p; }
#define access(p,m) access(resolve(p),m)
%(code)s
#undef access
/* 900 the app, 901 its child, 300 its extension, 400 a view service, 500 a UI test's app, 100 securityd, 101 its child; a pid from 600 on: a service that joined */
static int looked;
static int chain(long pid,long *out,int max) { int n=0; __atomic_add_fetch(&looked,1,__ATOMIC_RELAXED); if(pid==777)return 0; out[n++]=pid; if(pid==901)out[n++]=900; if(pid==101)out[n++]=100; if(pid==601)out[n++]=600; return n; }
static int job(const char *tag,long pid,int live,int ext) { int i=daemon_count++; snprintf(daemon_specs[i].tag,sizeof(daemon_specs[i].tag),"%%s",tag); daemon_pids[i]=pid; daemon_specs[i].live=live; daemon_specs[i].ext=ext; return i; }
static void ask(const char *who,const char *name,long pid) { fflush(stdout); int r=linux_display_service_take_in(name,pid,chain); if(!r)linux_display_service_missing(name,pid,chain); printf("%%s %%s -> %%d jobs=%%d\n",who,name,r,daemon_count); }
__attribute__((unused)) static void *tell_all(void *unused) { char name[64]; for(int i=0;i<100;i++){ snprintf(name,sizeof(name),"com.apple.thread.%%d",i); linux_display_service_missing(name,900,chain); } return unused; }
int main(void) {
 dup2(1,2); setvbuf(stdout,NULL,_IONBF,0);
 job("securityd",100,1,0); job("mail",300,1,1); job("vs_safari",400,1,0); job("uitarget",500,1,0); job("gone",900,0,0);
 setenv("LINUX_DISPLAY_SERVICE_TABLE","%(table)s",1); setenv("LINUX_DISPLAY_SERVICE_ROOT","%(root)s",1);
%(body)s
 return 0;
}
'''


@unittest.skipUnless(os.name == 'posix', 'compiles a program')
class TakenIn(unittest.TestCase):
    """launcher.c linux_display_service_take_in and who may start what, as they stand there, with a name table in small"""

    def run_with(self, body):
        import re
        with tempfile.TemporaryDirectory() as d:
            root = runtime(Path(d) / 'root', JOBS, SERVICES)
            for f in root.rglob('*'):
                if f.is_file() and f.suffix != '.plist':
                    f.chmod(0o755)
            (Path(d) / 't').write_bytes(T.table(T.jobs(root)))
            code = LAUNCHER[LAUNCHER.index('static struct service_table services;'):LAUNCHER.index('/* lab 2 C95: the running extension job whose service name')]
            text = PROGRAM % {
                'names_bytes': re.search(r'(?m)^#define JOB_NAMES_BYTES (\S+)', LAUNCHER + DISPLAY + (SRC / 'bootstrap_wire.h').read_text()).group(1),
                'record': function(LAUNCHER, 'static int daemon_text(') + LAUNCHER[LAUNCHER.index('struct daemon_spec {'):LAUNCHER.index('static struct daemon_spec daemon_specs[MAX_DAEMONS];')],
                'code': function(LAUNCHER, 'static int tag_listed(const char *list,const char *s) {') + function(LAUNCHER, 'static int services_for_app(') + function(LAUNCHER, 'static int job_of(') +
                        function(LAUNCHER, 'static int asked_for_app(') + function(LAUNCHER, 'int linux_display_service_kept_in(') +
                        function(LAUNCHER, 'int linux_display_job_start_wanted(') + code,
                'table': Path(d) / 't', 'root': root, 'body': body}
            return [line.replace(d, '') for line in run_c(text)]

    def test_the_app_s_question_brings_the_job_and_the_others_bring_none(self):
        got = self.run_with(r'''
 ask("securityd","com.apple.cal",100); ask("its child","com.apple.cal",101); ask("DisplayHost","com.apple.cal",getpid()); ask("a process that is gone","com.apple.cal",777);
 ask("a quiet name","com.apple.cal.view",900);
 ask("the app","com.apple.cal.more",900);
 struct daemon_spec *s=&daemon_specs[daemon_count-1];
 printf("%s %s %s %s args=%s|%s|%s env=%s quiet=%s kind=%c idle=%d state=%d demand=%d relaunch=%d placeholder=%d out=%s\n",s->tag,s->label,s->ppath,s->plist,s->dargv[1],s->dargv[2],s->dargv[3],s->jobenv,s->quiet,
        s->service,s->may_end,s->state,s->on_demand,s->relaunch,daemon_pids[daemon_count-1]==DAEMON_DEMAND_PLACEHOLDER+daemon_count-1,s->d_out);
 ask("again","com.apple.cal",900);
''')
        self.assertEqual([x for x in got if '->' in x or 'args=' in x or 'reclaim' in x], [
            'securityd com.apple.cal -> 0 jobs=5', 'its child com.apple.cal -> 0 jobs=5', 'DisplayHost com.apple.cal -> 0 jobs=5',
            'a process that is gone com.apple.cal -> 0 jobs=5', 'a quiet name com.apple.cal.view -> 0 jobs=5',
            'reclaim names=3 relaunch=1', 'the app com.apple.cal.more -> 1 jobs=6',
            'cald com.apple.cald /root/usr/libexec/cald =com.apple.cal,com.apple.cal.more,com.apple.cal.view args=/root/usr/libexec/cald|--one|two words '
            'env=A=1|B=x=y quiet=com.apple.cal.view kind=d idle=1 state=1 demand=1 relaunch=1 placeholder=1 out=/prefix/frames/cald.stdout',
            'again com.apple.cal -> 0 jobs=6'])
        self.assertEqual(len([x for x in got if 'service-joined' in x]), 1)

    def test_all_who_ask_for_the_app_may(self):
        got = self.run_with(r'''
 ask("its child","com.apple.cal",901); ask("its extension","com.apple.second",300); ask("a view service","com.apple.pass",400); ask("a UI test's app","com.apple.maps.draw",500);
 printf("tags %s %s %s %s\n",daemon_specs[5].tag,daemon_specs[6].tag,daemon_specs[7].tag,daemon_specs[8].tag);
 daemon_pids[5]=600; daemon_specs[5].live=1; daemon_count=6; table_n=3;
 ask("a service that an app started","com.apple.pass",600); ask("its child","com.apple.second",601);
''')
        self.assertEqual([x.rsplit(' ', 1)[0] for x in got if '->' in x], [
            'its child com.apple.cal -> 1', 'its extension com.apple.second -> 1', 'a view service com.apple.pass -> 1', "a UI test's app com.apple.maps.draw -> 1",
            'a service that an app started com.apple.pass -> 1', 'its child com.apple.second -> 1'])
        self.assertIn('tags cald cald_2 pass run', got)

    def test_whether_the_app_itself_asked_is_kept(self):
        """a service that does not stay up is said in the app's log for the app's own question alone (launcher.c service_given_up)"""
        got = self.run_with(r'''
 int first=job("cald",600,1,0); daemon_specs[first].service='d'; daemon_specs[first].label="com.apple.cald";
 ask("a service","com.apple.pass",600); int pass=daemon_count-1; printf("a service asked %d\n",daemon_specs[pass].by_app);
 linux_display_job_start_wanted("com.apple.pass",daemon_pids[pass],600,chain); printf("and again %d\n",daemon_specs[pass].by_app);
 linux_display_job_start_wanted("com.apple.pass",daemon_pids[pass],900,chain); printf("then the app %d\n",daemon_specs[pass].by_app);
 ask("the app","com.apple.second",900); printf("the app at once %d\n",daemon_specs[daemon_count-1].by_app);
''')
        self.assertEqual([x for x in got if ' asked ' in x or x.startswith(('and again', 'then the app', 'the app at once'))],
                         ['a service asked 0', 'and again 0', 'then the app 1', 'the app at once 1'])

    def test_what_starts_for_an_app_alone_is_refused_to_a_service_and_not_said_to_people(self):
        got = self.run_with(r'''
 int cal=job("cald",600,1,0); daemon_specs[cal].service='d'; daemon_specs[cal].label="com.apple.cald"; daemon_specs[cal].plist="=com.apple.cal"; daemon_specs[cal].without=1; ask("a service","com.apple.biome",600);
 ask("the app","com.apple.biome",900); long b=daemon_pids[6];
 printf("then %d %d\\n",linux_display_job_start_wanted("com.apple.biome",b,600,chain),linux_display_job_start_wanted("com.apple.biome",b,900,chain));
 daemon_specs[cal].without=0; printf("a service nobody tried without %d\\n",linux_display_job_start_wanted("com.apple.biome",b,600,chain));
'''.replace('\\\\', '\\'))
        self.assertEqual([x for x in got if 'service-table' not in x and 'reclaim' not in x and 'joined' not in x], [
            'linux-display service-refused name=com.apple.biome sender=600 asker=service label=com.apple.biomed reached="AppIntents (donations)" why="it starts for an app; the service that asks does without it"',
            'a service com.apple.biome -> 0 jobs=6', 'the app com.apple.biome -> 1 jobs=7', 'then 0 1', 'a service nobody tried without 1'])

    def test_a_service_that_the_app_declares_starts_at_its_word_and_stays_longer(self):
        got = self.run_with(r'''
 printf("another name %d\\n",linux_display_service_declared("com.apple.cal",900,chain));
 printf("securityd %d jobs=%d\\n",linux_display_service_declared("dev.frostline.declared.com.apple.cal",100,chain),daemon_count);
 printf("the app %d jobs=%d\\n",linux_display_service_declared("dev.frostline.declared.com.apple.cal.more",900,chain),daemon_count);
 printf("declared %d by itself %d\\n",daemon_specs[5].declared,daemon_specs[4].declared);
 printf("again %d jobs=%d\\n",linux_display_service_declared("dev.frostline.declared.com.apple.cal",900,chain),daemon_count);
 printf("one that never starts %d jobs=%d\\n",linux_display_service_declared("dev.frostline.declared.com.apple.rtcreportingd",900,chain),daemon_count);
'''.replace('\\\\', '\\'))
        self.assertEqual([x for x in got if 'service-table' not in x and 'reclaim' not in x and 'joined' not in x], [
            'another name 0', 'securityd 1 jobs=5', 'start 5 in 0', 'linux-display service-declared name=com.apple.cal.more sender=900 label=com.apple.cald', 'the app 1 jobs=6',
            'declared 1 by itself 0', 'start 5 in 0', 'linux-display service-declared name=com.apple.cal sender=900 label=com.apple.cald', 'again 1 jobs=6',
            'linux-display service-declared name=com.apple.rtcreportingd sender=900 label=-', 'one that never starts 1 jobs=6'])
        spawn = function(LAUNCHER, 'static long daemon_spawn(int idx) {')
        self.assertIn('if(ends&&sp->declared&&ends<SERVICE_DECLARED_IDLE_S)ends=SERVICE_DECLARED_IDLE_S;', spawn)

    def test_what_does_not_start_is_said_once_and_only_to_the_app(self):
        got = self.run_with(r'''
 ask("securityd","com.apple.rtcreportingd",100); ask("securityd","com.apple.nobody",100);
 ask("the app","com.apple.rtcreportingd",900); ask("the app","com.apple.rtcreportingd",900); ask("the app","com.apple.nobody",900); ask("the app","com.apple.nobody",900);
 int cal=job("cald",600,1,0); daemon_specs[cal].service='d'; daemon_specs[cal].label="com.apple.cald"; ask("a service","com.apple.nobody",600); ask("a service","com.apple.nobody",600); daemon_specs[cal].live=0;
 ask("the app","group.dev.example",900); ask("the app","com.apple.AuthenticationServices.AutoFill",900); ask("the app","com.apple.everybody",900);
 ask("a part of the phone","com.apple.mobile.installd",900); setenv("LINUX_DISPLAY_SERVICE_TRY","all",1); ask("a part of the phone","com.apple.mobile.installd",900);
 unsetenv("LINUX_DISPLAY_SERVICE_TRY"); ask("the app","com.apple.metal.simulator.My App",900); ask("the app","com.apple.metal.simulator",900); ask("the app","com.apple.metrickit.xpc",900);
 setenv("LINUX_DISPLAY_SERVICE_TRY","com.apple.other,com.apple.rtcreportingd",1); ask("a trial","com.apple.rtcreportingd",900); ask("a trial","com.apple.nothing",900);
''')
        self.assertEqual([x for x in got if x.startswith('Frostline: ')], [
            "Frostline: the app asked iOS for com.apple.rtcreportingd, which does not run on this phone: it sends usage reports to Apple. What needs it ends with the framework's own error.",
            "Frostline: the app asked iOS for com.apple.nobody, and this iOS has no service of that name. What needs it ends with the framework's own error.",
            "Frostline: the app asked iOS for com.apple.metrickit.xpc (MetricKit), which does not run on this phone: a simulator has no reports of its use, on a Mac neither. "
            "What needs it ends with the framework's own error.",
            "Frostline: the app asked iOS for com.apple.nothing, which does not run on this phone: this iOS brings no program for it. What needs it ends with the framework's own error."])
        self.assertEqual([x for x in got if 'linux-display service-' in x], [
            'linux-display service-table open=1 bytes=%s' % got[0].split('=')[-1],
            'linux-display service-refused name=com.apple.rtcreportingd sender=900 asker=app label=com.apple.rtcreportingd reached="-" why="it sends usage reports to Apple"',
            'linux-display service-unknown name=com.apple.nobody sender=900 asker=app label=- reached="-" why="-"',
            'linux-display service-unknown name=com.apple.nobody sender=600 asker=service label=- reached="-" why="-"',
            'linux-display service-unknown name=group.dev.example sender=900 asker=app label=- reached="-" why="-"',
            'linux-display service-refused name=com.apple.metrickit.xpc sender=900 asker=app label=com.apple.metrickit.xpc reached="MetricKit" '
            'why="a simulator has no reports of its use, on a Mac neither"',
            'linux-display service-joined name=com.apple.rtcreportingd sender=900 label=com.apple.rtcreportingd tag=rtcreportingd names=1 idx=6',
            'linux-display service-refused name=com.apple.nothing sender=900 asker=app label=com.apple.nothing.gone reached="-" why="this iOS brings no program for it"'])

    def test_a_service_without_business_on_the_internet_finds_no_servers_name(self):
        """iOS's name client looks for the name service at DNSSD_UDS_PATH; what lies there answers at once that there is none."""
        import re
        block = LAUNCHER[LAUNCHER.index('#include <sys/socket.h>\n#include <sys/un.h>\n#define SERVICE_DECLARED_IDLE_S'):LAUNCHER.index('static long daemon_spawn(int idx) {')]
        with tempfile.TemporaryDirectory() as d:
            block = re.sub(r'(#define NAMES_OF_NOBODY) .*', r'\1 "%s/none"' % d, block)
            got = run_c("""#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
%s
int main(void) {
 dup2(1,2); setvbuf(stdout,NULL,_IONBF,0); int next=dup(0); close(next); (void)names_of_nobody(); if(!(fcntl(next,F_GETFD)&FD_CLOEXEC))printf("every service would inherit the place\\n");
 for(int i=0;i<3;i++){ struct sockaddr_un a; memset(&a,0,sizeof(a)); a.sun_family=AF_UNIX; snprintf(a.sun_path,sizeof(a.sun_path),"%%s",names_of_nobody()); int fd=socket(AF_UNIX,SOCK_STREAM,0);
  int there=connect(fd,(struct sockaddr *)&a,sizeof(a)); char c; long n=recv(fd,&c,1,0); printf("there %%d, says %%ld\\n",there,n); close(fd); }
 return 0;
}
""" % block)
        self.assertEqual([re.sub(r'path=\S+ ', '', x) for x in got], ['linux-display names-of-nobody ok=1 errno=0'] + ['there 0, says 0'] * 3)
        spawn = function(LAUNCHER, 'static long daemon_spawn(int idx) {')
        self.assertIn('if(!sp->online&&denv_set(&e,"DNSSD_UDS_PATH",names_of_nobody())){goto env_fail;}\n', spawn)
        self.assertLess(spawn.index('if(sp->service){ const char *shared='), spawn.index('DNSSD_UDS_PATH'))
        got = self.run_with('''
 ask("the app","com.apple.cal",900); ask("the app","com.apple.akd",900); printf("online %d %d without %d %d\\n",daemon_specs[5].online,daemon_specs[6].online,daemon_specs[5].without,daemon_specs[6].without);
''')
        self.assertIn('online 0 1 without 0 1', got)

    def test_nobody_fetches_for_a_service_that_finds_no_servers_name(self):
        """MEASURED on iOS 26.5: the service behind the iCloud folder had nsurlsessiond fetch a file of Apple's servers."""
        got = self.run_with('''
 ask("the app","com.apple.cal",900); ask("the app","com.apple.akd",900); daemon_pids[5]=600; daemon_specs[5].live=1; daemon_pids[6]=700; daemon_specs[6].live=1;
 long who[]={600,601,700,900,300,100,(long)getpid(),777}; printf("kept in"); for(int i=0;i<8;i++)printf(" %d%d",linux_display_service_kept_in("com.apple.nsurlsessiond",who[i],chain),linux_display_service_kept_in("com.apple.second",who[i],chain));
 printf(" and %d\\n",linux_display_service_kept_in("com.apple.nsurlsessiond-launchondemand",600,chain));
''')
        self.assertIn('kept in 10 10 00 00 00 00 00 00 and 1', got, 'the service and its child; not one that may, the app, its extension, a job of the phone')
        lookup = DISPLAY[DISPLAY.index('linux_display_service_take_in(request.name'):]
        self.assertLess(lookup.index('if(!error&&decoded&&(routine==207||routine==804)&&linux_display_service_kept_in(request.name'), lookup.index('linux_display_job_demand_hook) {'),
                        'before the look-up could start it')

    def test_icloud_s_service_starts_for_nobody_and_the_app_is_told_once(self):
        """MEASURED on iOS 26.5: with it, phones asked gateway.icloud.com, which they never did before. Whoever asks gets the refusal at once."""
        got = self.run_with(r'''
 int cal=job("cald",600,1,0); daemon_specs[cal].service='d'; daemon_specs[cal].label="com.apple.cald";
 ask("the app","com.apple.cloudd",900); ask("the app again","com.apple.cloudd",900); ask("its extension","com.apple.cloudd",300); ask("a view service","com.apple.cloudd",400);
 ask("a UI test's app","com.apple.cloudd",500); ask("a service that an app started","com.apple.cloudd",600); ask("securityd","com.apple.cloudd",100);
 ask("by another name","com.apple.cloudasset.cloudd",900); ask("by the third","com.apple.cloudd.cache-delete",900);
 printf("declared %d jobs=%d\n",linux_display_service_declared("dev.frostline.declared.com.apple.cloudd",900,chain),daemon_count);
''')
        self.assertEqual([x for x in got if '->' in x or x.startswith('declared')], [
            'the app com.apple.cloudd -> 0 jobs=6', 'the app again com.apple.cloudd -> 0 jobs=6', 'its extension com.apple.cloudd -> 0 jobs=6', 'a view service com.apple.cloudd -> 0 jobs=6',
            "a UI test's app com.apple.cloudd -> 0 jobs=6", 'a service that an app started com.apple.cloudd -> 0 jobs=6', 'securityd com.apple.cloudd -> 0 jobs=6',
            'by another name com.apple.cloudasset.cloudd -> 0 jobs=6', 'by the third com.apple.cloudd.cache-delete -> 0 jobs=6', 'declared 1 jobs=6'])
        self.assertFalse([x for x in got if 'service-joined' in x or x.startswith('start ')], got)
        self.assertEqual([x for x in got if x.startswith('Frostline: ') and ' com.apple.cloudd ' in x], [
            "Frostline: the app asked iOS for com.apple.cloudd (CloudKit), which does not run on this phone: it would ask Apple's iCloud servers, and nobody is signed in here. "
            "What needs it ends with the framework's own error."])

    def test_what_the_phone_hosts_already_joins_no_second_time(self):
        got = self.run_with(r'''
 setenv("LINUX_DISPLAY_JOB_LABELS","other=com.apple.x,k=com.apple.cald",1); ask("by its label","com.apple.cal",900); unsetenv("LINUX_DISPLAY_JOB_LABELS");
 setenv("LINUX_DISPLAY_DAEMONS","//a/b|=n,m|pass|daemon:/c|=o|run",1); ask("by its tag","com.apple.pass",900); ask("the last one","com.apple.maps.draw",900);
 setenv("LINUX_DISPLAY_DAEMONS","//a/b|=n,m|passe|pass:/c|=o|ru",1); ask("another tag","com.apple.pass",900);
 served="com.apple.cal"; ask("a job whose name has an owner","com.apple.cal.more",900); printf("%s\n",daemon_specs[6].plist);
 device_host=1; ask("full of names","com.apple.second",900);
''')
        self.assertEqual([x for x in got if '->' in x or x.startswith('=')], [
            'by its label com.apple.cal -> 0 jobs=5', 'by its tag com.apple.pass -> 0 jobs=5', 'the last one com.apple.maps.draw -> 0 jobs=5', 'another tag com.apple.pass -> 1 jobs=6',
            'a job whose name has an owner com.apple.cal.more -> 1 jobs=7', '=com.apple.cal.more,com.apple.cal.view', 'full of names com.apple.second -> 1 jobs=8'])

    def test_an_app_that_gets_none_is_not_told_of_them_either(self):
        """iOS's own Settings on a warm phone: a name of the table is one that nobody has, answered at once, without a word in its log"""
        got = self.run_with(r'''
 setenv("LINUX_DISPLAY_SERVICE_NOT_FOR","com.apple.Preferences",1); setenv("LINUX_DISPLAY_APP_BUNDLE_ID","com.apple.Preferences",1);
 ask("Settings","com.apple.cal",900); ask("Settings","com.apple.rtcreportingd",900); ask("Settings","com.apple.nobody",900);
 setenv("LINUX_DISPLAY_APP_BUNDLE_ID","com.apple.Preferences.more",1); ask("another app","com.apple.cal",900); long s=daemon_pids[5];
 setenv("LINUX_DISPLAY_APP_BUNDLE_ID","com.apple.Preferences",1); printf("Settings then %d\n",linux_display_job_start_wanted("com.apple.cal",s,900,chain));
''')
        self.assertEqual([x for x in got if 'service-table' not in x and 'service-joined' not in x and 'reclaim' not in x], [
            'Settings com.apple.cal -> 0 jobs=5', 'Settings com.apple.rtcreportingd -> 0 jobs=5', 'Settings com.apple.nobody -> 0 jobs=5',
            'another app com.apple.cal -> 1 jobs=6', 'Settings then -1'])

    def test_no_table_and_a_full_list_end_nothing(self):
        got = self.run_with(r'''
 setenv("LINUX_DISPLAY_SERVICE_TABLE","/nowhere",1); ask("no table","com.apple.cal",900); ask("no table","com.apple.cal",900);
''')
        self.assertEqual(got, ['linux-display service-table refused=open errno=2 path=/nowhere', 'no table com.apple.cal -> 0 jobs=5', 'no table com.apple.cal -> 0 jobs=5'])
        got = self.run_with(' daemon_count=MAX_DAEMONS; ask("a full list","com.apple.cal",900);\n')
        self.assertIn('linux-display service-failed name=com.apple.cal label=com.apple.cald reason=full number=12', got)
        got = self.run_with(' daemon_count=MAX_DAEMONS; for(int i=0;i<200;i++)(void)linux_display_service_take_in("com.apple.cal",900,chain);\n')
        self.assertEqual(len([x for x in got if 'service-failed' in x]), 64, 'it is asked again without a pause, and the log is not filled by it')

    def test_a_phone_s_own_job_starts_for_all_and_an_app_s_service_for_the_app(self):
        got = self.run_with(r'''
 int own=job("geod",DAEMON_DEMAND_PLACEHOLDER+5,0,0); long o=daemon_pids[own]; ask("the app","com.apple.cal",900); long s=daemon_pids[6]; long who[]={900,300,400,500,100,101,getpid(),777};
 for(int i=0;i<8;i++)printf(" %d%d%d",linux_display_job_start_wanted("com.apple.geod",o,who[i],chain),linux_display_job_start_wanted("com.apple.cal",s,who[i],chain),linux_display_job_start_wanted("com.apple.cal.view",s,who[i],chain));
 printf("\n"); (void)linux_display_job_is_service; daemon_pids[6]=600; printf("service %d %d\n",linux_display_job_is_service(600),linux_display_job_is_service(100));
''')
        self.assertEqual(got[-2:], [' 110 110 110 110 100 100 100 100', 'service 1 0'])

    def test_names_that_somebody_makes_up_do_not_fill_the_log(self):
        """`look` reads that log: a program with a new number behind each name got a line for each question, for as long as it asked."""
        got = self.run_with(r"""
 int cal=job("cald",600,1,0); daemon_specs[cal].service='d'; daemon_specs[cal].label="com.apple.cald"; char name[64];
 for(int turn=0;turn<2;turn++)for(int i=0;i<300;i++){ snprintf(name,sizeof(name),"com.apple.of-a-service.%d",i); linux_display_service_missing(name,600,chain); }
 for(int turn=0;turn<2;turn++)for(int i=0;i<300;i++){ snprintf(name,sizeof(name),"com.apple.made-up.%d",i); linux_display_service_missing(name,900,chain); }
""")
        count = {what: len([x for x in got if what in x]) for what in ('asker=service', 'asker=app', 'Frostline: the app asked iOS for com.apple.made-up.', 'service-missing-full')}
        self.assertEqual(list(count.values()), [128, 128, 128, 1], count)
        self.assertEqual(len(set(got)), len(got), 'each once')

    def test_a_name_that_starts_nothing_costs_no_look_at_the_asker(self):
        """MEASURED on iOS 26.5: a program asks for com.apple.logd with each line it logs, and the asker's parents take 0.2 to 0.4 ms to read."""
        got = self.run_with(r'''
 ask("the app","com.apple.cal.view",900); ask("the app","com.apple.AuthenticationServices.AutoFill",900); ask("the app","com.apple.metal.simulator",900); printf("looked %d\n",looked);
 ask("the app","com.apple.nobody",900); printf("looked %d\n",looked);
''')
        self.assertEqual([x for x in got if 'looked' in x], ['looked 0', 'looked 1'])
        self.assertFalse([x for x in got if 'service-refused' in x or 'Frostline:' in x and 'nobody' not in x], got)

    def test_two_threads_tell_each_name_once(self):
        """the registry's thread and those that asked the device host come at once"""
        got = self.run_with(r'''
 pthread_t th[8]; for(long i=0;i<8;i++)pthread_create(&th[i],NULL,tell_all,NULL); for(int i=0;i<8;i++)pthread_join(th[i],NULL);
''')
        self.assertEqual(len([x for x in got if 'service-table open=1' in x]), 1)
        told = [x.split(' name=')[1].split(' ')[0] for x in got if 'service-unknown' in x]
        self.assertEqual(sorted(told), sorted('com.apple.thread.%d' % i for i in range(100)))
        # the race is a few instructions wide, so the threads above may miss it: the list is read and written behind one lock
        body = function(LAUNCHER, 'void linux_display_service_missing(')
        locked = body[body.index('pthread_mutex_lock(&telling);'):body.index('pthread_mutex_unlock(&telling);')]
        for part in ('told=said[i]==h;', 'said[said_n++]=h;', 'said_n==256;'):
            self.assertEqual((body.count(part), locked.count(part)), (1, 1), part)
        opens = function(LAUNCHER, 'static int services_open(void) {')
        self.assertIn('if(!state)__atomic_store_n(&state,service_table_load()?1:-1,__ATOMIC_RELEASE);', opens[opens.index('pthread_mutex_lock(&once);'):opens.index('pthread_mutex_unlock(&once);')])

    def test_the_process_that_hosts_the_devices_has_no_services(self):
        got = self.run_with(' device_host=1; ask("the device host","com.apple.cal",900); ask("the device host","com.apple.rtcreportingd",900);\n')
        self.assertEqual(got, ['the device host com.apple.cal -> 0 jobs=5', 'the device host com.apple.rtcreportingd -> 0 jobs=5'])


class AtItsStart(unittest.TestCase):
    """What a service of the table gets when it is started (launcher.c daemon_spawn)."""

    SPAWN = function(LAUNCHER, 'static long daemon_spawn(int idx) {')

    def test_its_launch_list_sets_nothing_of_ours_nor_of_the_loader(self):
        loop = self.SPAWN[self.SPAWN.index('for(const char *q=sp->service?sp->jobenv:NULL;'):]
        loop = loop[:loop.index('/* lab 2 C153')]
        got = run_c(r"""#include <stdio.h>
#include <string.h>
struct daemon_spec { int service; const char *jobenv; }; struct env { int n; };
static int denv_set(struct env *e,const char *k,const char *v) { e->n++; printf("%%s is %%s\n",k,v); return 0; }
%s
static int spawn(struct daemon_spec *sp) {
 struct env e={0};
 %s
 return e.n;
env_fail: return -1;
}
int main(void) {
 struct daemon_spec a={'d',"A=1|DYLD_INSERT_LIBRARIES=/x|FROSTLINE_SERVICE_PAUSES=0|LINUX_DISPLAY_SERVICE_TRY=all|XPC_SERVICE_NAME=y|=z|none|B=x=y"},b={0,"A=1"},c={'d',""};
 printf("%%d\n",spawn(&a)); printf("%%d\n",spawn(&b)); printf("%%d\n",spawn(&c)); return 0; }
""" % (function(LAUNCHER, 'static int daemon_opt_env_refused('), loop))
        self.assertEqual(got, ['A is 1', 'B is x=y', '2', '0', '0'])

    def test_what_only_such_a_service_gets(self):
        for line in (
                # launchd ends it when idle only if its own launch list lets it; the list of tags is the phone's own jobs'
                'sp->service?(sp->may_end?tag:NULL):denv_get(&e,"LINUX_DISPLAY_JOB_IDLE_END_TAGS")',
                # mediaremoted ends at its start without it
                'if(shared&&!denv_get(&e,"IPHONE_SHARED_RESOURCES_DIRECTORY")&&denv_set(&e,"IPHONE_SHARED_RESOURCES_DIRECTORY",shared)){goto env_fail;}',
                # a service inside a framework is started as what it is
                'else if(sp->service==\'x\'){ xsrole="/bin/FrostlineXPCServiceRole.dylib"; if(denv_set(&e,"FROSTLINE_XPC_SERVICE",sp->label)){goto env_fail;} }'):
            self.assertEqual(self.SPAWN.count(line), 1, line)


class TheLookUp(unittest.TestCase):
    """display.c, where a name is asked for that nobody has, and who asks"""

    def test_an_unknown_name_joins_first_and_is_told_last(self):
        body = function(DISPLAY, 'static void *registry_main(void *unused) {')
        asker = '(long)sender.val[5]==device_host_pid?(long)getpid():(long)sender.val[5],pid_chain)'   # a job of the device host asks as the phone itself
        joins = ('   if(error==124&&decoded&&(routine==207||routine==804)&&!bootstrap_service_find(request.name)&&\n'
                 '      !(told=linux_display_service_declared(request.name,(long)sender.val[5],pid_chain))&&\n'
                 '      linux_display_service_take_in(request.name,' + asker + ') {\n')
        elsewhere = 'registry_try_forward(&raw.h,request.name,(uint32_t)routine,(long)sender.val[5])'
        told = '   linux_display_service_missing(request.name,' + asker + ';\n'
        waits = ('   if(linux_display_job_is_service((long)sender.val[5])&&raw.h.msgh_remote_port&&ld_unknown_held(request.name,raw.h.msgh_remote_port,sender.val[5])){\n'
                 '    raw.h.msgh_remote_port=MACH_PORT_NULL; mach_msg_destroy(&raw.h); continue; } }\n')
        places = [body.index(x) for x in (joins, elsewhere, told, waits)]
        self.assertEqual(places, sorted(places))

    def test_a_kept_phone_tells_at_the_first_question(self):
        """There the device host is asked too, and its answer goes straight to whoever asked: the app asks once, so what it did not get is told on that way."""
        forward = function(DISPLAY, 'static void *registry_forward_main(void *arg) {')
        got = run_c(r"""#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef unsigned mach_port_t; typedef int kern_return_t, mach_msg_size_t; typedef void *xpc_object_t;
typedef struct { unsigned msgh_bits,msgh_size; mach_port_t msgh_remote_port,msgh_local_port,msgh_voucher_port; int msgh_id; } mach_msg_header_t;
enum { MACH_PORT_NULL, MACH_PORT_RIGHT_RECEIVE, MACH_MSG_TYPE_COPY_SEND, MACH_MSG_TYPE_MAKE_SEND_ONCE, MACH_MSG_TYPE_MOVE_SEND_ONCE, MACH_SEND_MSG=1, MACH_RCV_MSG=2, MACH_SEND_TIMEOUT=0, MACH_RCV_TIMEOUT=0 };
#define MACH_MSGH_BITS(a,b) 0u
#define MACH_MSGH_BITS_COMPLEX 0x80000000u
#define REGISTRY_NEG_MAX 4
static int has, silent; static int mach_task_self(void) { return 0; }
static int mach_port_allocate(int t,int r,mach_port_t *p) { (void)t; (void)r; *p=7; return 0; }
static int mach_port_mod_refs(int t,mach_port_t p,int r,int d) { (void)t; (void)p; (void)r; (void)d; return 0; }
static int mach_port_deallocate(int t,mach_port_t p) { (void)t; (void)p; return 0; }
static int mach_msg(mach_msg_header_t *h,int o,int s,int r,mach_port_t rp,int ms,mach_port_t n) { (void)s; (void)r; (void)rp; (void)ms; (void)n;
 if(o&MACH_RCV_MSG){ if(silent)return 1; h->msgh_bits=has?MACH_MSGH_BITS_COMPLEX:0; return 0; } printf("answered\n"); return 0; }
static void mach_msg_destroy(mach_msg_header_t *h) { (void)h; }
static xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t p) { (void)p; return (void *)1; }
static void xpc_dictionary_set_int64(xpc_object_t r,const char *k,long v) { (void)r; printf("%%s %%ld\n",k,v); }
static int xpc_pipe_routine_reply(xpc_object_t r) { (void)r; return 0; } static void xpc_release(xpc_object_t r) { (void)r; }
static int pid_chain(long pid,long *out,int max) { (void)pid; (void)out; (void)max; return 0; }
static void linux_display_service_missing(const char *name,long sender,int (*chain)(long,long *,int)) { printf("told %%s %%ld %%d\n",name,sender,chain==pid_chain); }
struct registry_forward { mach_port_t target, reply; uint32_t routine; long sender; int down; char name[128]; uint32_t size; unsigned char msg[8192]; };
static unsigned long long registry_forwarded[2], registry_forward_failed[2]; static struct { char name[128]; int down; } registry_neg[REGISTRY_NEG_MAX]; static int registry_neg_n, registry_forward_live;
static pthread_mutex_t device_lock=PTHREAD_MUTEX_INITIALIZER; static int registry_neg_find_locked(const char *n,int d) { (void)n; (void)d; return 0; }
%s
static void ask(const char *name,int served,int down,int no_answer) { struct registry_forward *f=calloc(1,sizeof(*f)); f->sender=900; f->down=down; snprintf(f->name,sizeof(f->name),"%%s",name); has=served; silent=no_answer; registry_forward_main(f); }
int main(void) { ask("com.apple.nobody",0,0,0); ask("com.apple.lsd",1,0,0); ask("com.apple.of-the-app",0,1,0); ask("com.apple.slow",0,0,1); return 0; }
""" % forward.replace('fprintf(stderr,', 'if(0)fprintf(stderr,'))
        self.assertEqual(got, ['told com.apple.nobody 900 1', 'answered', 'answered', 'answered', 'error 124'])

    def test_an_asker_is_known_by_its_parents_and_they_are_read_once(self):
        """A helper that a service started asks as that service, and a process that is gone as nobody. MEASURED on iOS 26.5: read for each name of the
        phone, the parents took 40 ms of the one thread that answers every question, 114 times while a hundred services ran."""
        chain, owns = function(DISPLAY, 'static int pid_chain(long pid,long *out,int max) {'), function(DISPLAY, 'static int pid_owns_a_name(long pid) {')
        self.assertIn('"/Volumes/SystemRoot/proc/%ld/stat"', chain)
        got = run_c(r"""#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>
static int opened;
static FILE *counted(const char *path,const char *how) { opened++; return fopen(path,how); }
#define fopen counted
%s
static _Atomic int bootstrap_reserved_n; static struct { long owner; } bootstrap_reserved[500];
%s
static int owns(long owner,long pid) { bootstrap_reserved[499].owner=owner; return pid_owns_a_name(pid); }
int main(void) {
 long up[8]; pid_t child=fork(); if(!child){ prctl(PR_SET_NAME,") R 1 (x"); pause(); _exit(0); } usleep(100000);
 int n=pid_chain(child,up,8); printf("child %%d\n",n>=2&&up[0]==child&&up[1]==getpid()&&(n<3||up[2]==getppid())); printf("at most %%d\n",pid_chain(child,up,1));
 bootstrap_reserved_n=500; for(int i=0;i<500;i++)bootstrap_reserved[i].owner=i%%2?0x7f000000L+i:-child;
 opened=0; printf("another's %%d",owns(0,child)); printf(", read at most eight times %%d\n",opened<=8);
 printf("its own %%d, its parent's %%d, one that waits for it %%d, nobody %%d %%d\n",owns(child,child),owns(getpid(),child),owns(-getpid(),child),owns(0,0),owns(1,1));
 kill(child,SIGKILL); waitpid(child,NULL,0); printf("gone %%d, its name %%d\n",pid_chain(child,up,8),owns(child,child)); return 0; }
""" % (chain.replace('/Volumes/SystemRoot', ''), owns))
        self.assertEqual(got, ['child 1', 'at most 1', "another's 0, read at most eight times 1", "its own 1, its parent's 1, one that waits for it 0, nobody 0 0", 'gone 0, its name 1'])
        self.assertNotRegex(DISPLAY, r'for\([^\n]*\n?[^\n]*pid_owner_match\([^\n]*bootstrap_reserved\[i\]', 'no walk to the parents for each name')

    def test_messages_that_a_job_never_took_are_counted(self):
        got = run_c(r"""#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
typedef unsigned mach_port_t, mach_msg_type_number_t; typedef int *mach_port_info_t; typedef struct { unsigned mps_msgcount; } mach_port_status_t;
#define MACH_PORT_RECEIVE_STATUS_COUNT 1
#define MACH_PORT_RECEIVE_STATUS 2
static mach_port_t mach_task_self(void) { return 1; }
static int mach_port_get_attributes(mach_port_t t,mach_port_t p,int what,mach_port_info_t out,mach_msg_type_number_t *n) { (void)t; (void)what; (void)n; if(p==9)return 1; ((mach_port_status_t *)(void *)out)->mps_msgcount=p; return 0; }
static _Atomic int bootstrap_reserved_n=5;
static struct { long owner; int moved; mach_port_t recv_port; } bootstrap_reserved[]={{70,0,2},{-70,0,3},{70,1,4},{71,0,5},{70,0,9}};
%s
int main(void) { printf("%%d %%d %%d %%d\n",linux_display_job_waiting(70),linux_display_job_waiting(71),linux_display_job_waiting(72),linux_display_job_waiting(0)); return 0; }
""" % function(DISPLAY, 'int linux_display_job_waiting(long pid) {'))
        self.assertEqual(got, ['5 5 0 0'])


if __name__ == '__main__':
    unittest.main()
