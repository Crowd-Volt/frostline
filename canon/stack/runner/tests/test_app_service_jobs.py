"""iOS's services behind the frameworks an app calls: each starts from an app's question and from nothing else.

An app that uses none of them must run none: they are 30 to 100 MB each. MEASURED on iOS 26.5: securityd looks up accountsd in every start and
UIKit's keyboard the password service, so without the rule below two of them ran in every phone. The rule (launcher.c
linux_display_job_start_wanted) is compiled here as it stands and asked who may start what; how a service joins the phone's jobs is in
runtime/arm-display/tests/test_service_table.py. Host-only; nothing is launched.
Run: python3 -m unittest canon/stack/runner/tests/test_app_service_jobs.py"""
import ast
import importlib.util
import json
import os
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
RUN = HERE.parents[3] / 'runtime/app-runner/run.py'
sys.path.insert(0, str(HERE))
from test_apps_first_teardown import LAUNCHER, function, run_c   # noqa: E402

spec = importlib.util.spec_from_file_location('launch_for_app_services', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)

# Pids: 100 securityd, 200 calaccessd (the app's service, running), 300 the app's extension, 400 a view service, 500 the UI test's app,
# 900 the app itself. A job that does not run has a placeholder instead of its pid, as in launcher.c.
PROGRAM = r'''
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#define MAX_DAEMONS 16
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L
struct daemon_spec { const char *tag; int ext, live, service; const char *quiet; int for_app, without, by_app; };
static struct daemon_spec daemon_specs[MAX_DAEMONS] = {
 {"securityd",0,1}, {"calaccessd",0,1,'d',"",0,1}, {"x_share",1,1}, {"vs_mail",0,1}, {"app_t",0,1}, {"accountsd",0,0,'d',"com.apple.quiet,com.apple.loud"}, {"geod",0,0}, {"gone",0,0}, {"biomed",0,0,'d',"",1}};
static long daemon_pids[MAX_DAEMONS] = {100, 200, 300, 400, 500, DAEMON_DEMAND_PLACEHOLDER+5, DAEMON_DEMAND_PLACEHOLDER+6, 700, DAEMON_DEMAND_PLACEHOLDER+8};
static int daemon_count = 9;
%(top)s
%(listed)s
%(asked)s
%(wanted)s
static int is(long pid, long *up, int max) { int n=0; if(pid==666)return 0; up[n++]=pid; if(pid%%100)up[n++]=pid-pid%%100; return n; }   /* 101 is a child of 100; 666 is gone */
int main(void) {
 setenv("LINUX_DISPLAY_UITEST_APP_UI","1",1); setenv("LINUX_DISPLAY_JOB_LABELS","app_t=UIKitApplication:dev.example.t",1);
 const char *acc="com.apple.accountsd.accountmanager";
 long a=DAEMON_DEMAND_PLACEHOLDER+5, g=DAEMON_DEMAND_PLACEHOLDER+6;
 printf("the app %%d\n", linux_display_job_start_wanted(acc,a,900,is));
 printf("its extension %%d\n", linux_display_job_start_wanted(acc,a,300,is));
 printf("a view service %%d\n", linux_display_job_start_wanted(acc,a,400,is));
 printf("the UI test's app %%d\n", linux_display_job_start_wanted(acc,a,500,is));
 printf("a running app service %%d\n", linux_display_job_start_wanted(acc,a,200,is));
 printf("securityd %%d\n", linux_display_job_start_wanted(acc,a,100,is));
 printf("a child of the app's service %%d\n", linux_display_job_start_wanted(acc,a,201,is));
 printf("a process that is gone %%d\n", linux_display_job_start_wanted(acc,a,666,is));
 printf("a child of securityd %%d\n", linux_display_job_start_wanted(acc,a,101,is));
 printf("DisplayHost itself %%d\n", linux_display_job_start_wanted(acc,a,(long)getpid(),is));
 printf("the app, a quiet name %%d\n", linux_display_job_start_wanted("com.apple.quiet",a,900,is));
 printf("the app, a name that only begins like one %%d\n", linux_display_job_start_wanted("com.apple.quie",a,900,is));
 printf("securityd, another kind of job %%d\n", linux_display_job_start_wanted("com.apple.geod",g,100,is));
 printf("a pid whose job is gone %%d\n", linux_display_job_start_wanted(acc,a,700,is));
 printf("the app, a service for an app alone %%d\n", linux_display_job_start_wanted("com.apple.biome",DAEMON_DEMAND_PLACEHOLDER+8,900,is));
 printf("a running app service, a service for an app alone %%d\n", linux_display_job_start_wanted("com.apple.biome",DAEMON_DEMAND_PLACEHOLDER+8,200,is));
 setenv("LINUX_DISPLAY_SERVICE_NOT_FOR","com.apple.Preferences",1); setenv("LINUX_DISPLAY_APP_BUNDLE_ID","com.apple.Preferences.more",1);
 printf("another app %%d\n", linux_display_job_start_wanted(acc,a,900,is));
 setenv("LINUX_DISPLAY_APP_BUNDLE_ID","com.apple.Preferences",1);
 printf("Settings %%d\n", linux_display_job_start_wanted(acc,a,900,is));
 printf("Settings, another kind of job %%d\n", linux_display_job_start_wanted("com.apple.geod",g,900,is));
 return 0;
}
'''

# Mach as far as a name's watch needs it: the kernel's answer is the test's.
WATCH = r'''
#include <pthread.h>
#include <stdio.h>
typedef unsigned mach_port_t; typedef int kern_return_t;
static kern_return_t answer; static mach_port_t moved;
static mach_port_t mach_task_self(void) { return 1; }
static kern_return_t mach_port_move_member(mach_port_t task,mach_port_t p,mach_port_t to) { (void)task; (void)to; moved=p; return answer; }
static mach_port_t job_demand_set; static pthread_once_t job_demand_once=PTHREAD_ONCE_INIT; static unsigned char job_demand_watched[4];
static void job_demand_init(void) { job_demand_set=9; }
%s
int main(void) {
 int first=job_demand_watch(1,7); printf("a right %%d %%u\n",first,moved);
 answer=17; printf("the kernel refuses %%d\n",job_demand_watch(2,8));
 answer=0; printf("no right here %%d\n",job_demand_watch(3,0));
 job_demand_set=0; printf("nothing to watch with %%d\n",job_demand_watch(1,7));
 return 0;
}
'''


class TheRule(unittest.TestCase):
    def test_who_may_start_an_app_service(self):
        out = run_c(PROGRAM % {'top': function(LAUNCHER, 'static int daemon_tag_is_top_app(const char *tag) {'),
                               'listed': function(LAUNCHER, 'static int tag_listed(const char *list,const char *s) {'),
                               'asked': function(LAUNCHER, 'static int services_for_app(') + function(LAUNCHER, 'static int job_of(') + function(LAUNCHER, 'static int asked_for_app('),
                               'wanted': function(LAUNCHER, 'int linux_display_job_start_wanted(')})
        self.assertEqual(dict(line.rsplit(' ', 1) for line in out.splitlines()), {
            "a child of the app's service": '1', 'a process that is gone': '0', 'the app': '1', 'its extension': '1', 'a view service': '1', "the UI test's app": '1', 'a running app service': '1',
            'securityd': '0', 'a child of securityd': '0', 'DisplayHost itself': '0', 'the app, a quiet name': '0',
            'the app, a name that only begins like one': '1', 'securityd, another kind of job': '1', 'a pid whose job is gone': '1',
            'the app, a service for an app alone': '1', 'a running app service, a service for an app alone': '0',
            'another app': '1', 'Settings': '-1', 'Settings, another kind of job': '1'})

    def test_the_lookup_asks_the_rule_before_it_starts_a_job(self):
        display = (RUN.parents[1] / 'arm-display/display.c').read_text()
        self.assertEqual(display.count('linux_display_job_demand_hook(old)'), 1)
        lookup = display[display.index('linux-display job-demand name=') - 700:display.index('linux-display job-demand name=')]
        self.assertIn('int wanted=linux_display_job_start_wanted(de->name,old,asker==device_host_pid?(long)getpid():asker,pid_chain);\n'
                      '     if(wanted<=0){ error=124; absent=wanted<0;', lookup)

    def test_a_service_that_the_app_never_gets_is_refused_at_once(self):
        """Settings asks for the Apple Account until it gives up. MEASURED: with an answer that waits a second it drew its first picture 3 s later."""
        display = (RUN.parents[1] / 'arm-display/display.c').read_text()
        self.assertEqual(display.count('ld_refusal_held(fe,'), 1)
        self.assertIn('if(error==124&&!absent&&', display[:display.index('ld_refusal_held(fe,')].rsplit('\n', 2)[1])


class TheAppRuns(unittest.TestCase):
    def test_a_lookup_alone_starts_nothing(self):
        """launchd starts a job for its first message. MEASURED: Expo Go looks remindd up at each start and never sends it one."""
        display = (HERE.parents[3] / 'runtime/arm-display/display.c').read_text()
        path = display[display.index('if(de&&de->owner<0){ long old=-de->owner'):]
        path = path[:path.index('linux_display_job_demand_hook(old);')]
        refused, watched, started = (path.index(x) for x in ('job-demand-quiet name=', 'else if(!de->moved&&job_demand_watch(de-bootstrap_reserved,de->recv_port)){', 'linux-display job-demand name='))
        self.assertTrue(refused < watched < started, 'who may not start it is refused first; a job starts by a lookup only where no message can be waited for')
        self.assertNotIn('linux_display_job_demand_hook', path)

    def test_a_name_that_cannot_be_watched_is_not_said_to_be(self):
        """The look-up starts the job itself then (above): said to be watched, its name would wait for a message that nobody sees."""
        display = (HERE.parents[3] / 'runtime/arm-display/display.c').read_text()
        said = run_c(WATCH % function(display, 'static int job_demand_watch('))
        self.assertEqual(said.splitlines(), ['a right 1 7', 'the kernel refuses 0', 'no right here 0', 'nothing to watch with 0'])

    def test_a_waiting_message_is_looked_for_among_the_watched_names(self):
        """Not among all 409 of a phone, with a question to the kernel for each: MEASURED, up to 0.2 s for every service while an app starts."""
        display = (HERE.parents[3] / 'runtime/arm-display/display.c').read_text()
        loop, watch = (function(display, head) for head in ('static void *job_demand_main(void *unused) {', 'static int job_demand_watch('))
        self.assertIn('if((all||__atomic_load_n(&job_demand_watched[i],__ATOMIC_ACQUIRE))&&', loop)
        self.assertLess(watch.index('job_demand_watched[i],1'), watch.index('mach_port_move_member'), 'the name is marked before its message can wake the loop')

    def test_an_application_is_a_reported_process(self):
        """Services find an app by RBSProcessBKSLegacyPredicate, which takes only a handle with manageFlags (MEASURED iOS 26.5: a workout session
        ended with HealthKit's error 3 and an outgoing call with CallKit's error 6 while the app was not one)."""
        stub = (RUN.parents[1] / 'arm-display/runningboard_stub.m').read_text()
        flags = re.search(r'NSNumber \*flags = (.*);', stub)[1]
        self.assertRegex(flags, r'^bundleID && source && .* \? @2 : @0$')
        self.assertIn('@[instance, token, source ?: (id)[NSNull null], flags,', stub)


class AViewService(unittest.TestCase):
    def test_its_launch_does_not_wait_for_a_scene(self):
        """MEASURED iOS 26.5: Health's permission sheet (no scene manifest) never answered the app that asked for it, because UIKit let the
        service wait for a first scene; with UIKit's own flag for view services it comes up."""
        flag = 'denv_set(&e,"FEATUREFLAGS_ENABLED","UIKit/app_viewservices_independence")'
        self.assertEqual(LAUNCHER.count('FEATUREFLAGS_ENABLED'), 1)
        self.assertIn('if(!strncmp(tag,"vs_",3)&&%s){goto env_fail;}' % flag, LAUNCHER)


class ThePolicysAnswer(unittest.TestCase):
    ALERT = (RUN.parents[1] / 'arm-display/system_alert.m').read_text()

    def test_allow_and_deny_find_their_button(self):
        """0 Default, 1 Alternate, 2 Other, 3 cancel. The whole calendar has Allow on Alternate and Don't Allow on Other (turned)."""
        out = run_c('#include <stdio.h>\n' + function(self.ALERT, 'static int sa_policy_answer(') + '''
int main(void) {
 static const int prompts[][4] = {{0,1,1,0}, {0,1,1,1}, {1,1,1,0}, {1,1,0,0}, {1,0,0,0}};   /* default, alternate, other, turned */
 for (int i = 0; i < 5; i++) { const int *p = prompts[i];
  printf("%d %d %d\\n", sa_policy_answer(10,p[0],p[1],p[2],p[3]), sa_policy_answer(11,p[0],p[1],p[2],p[3]), sa_policy_answer(1,p[0],p[1],p[2],p[3])); }
 return 0;
}
''')
        # camera and contacts, the whole calendar, photos, OK and Cancel, OK alone: allow, deny, the raw choice Alternate
        self.assertEqual(out.splitlines(), ['2 1 1', '1 2 1', '2 0 1', '0 1 1', '0 3 1'])

    def test_only_two_buttons_whose_other_is_the_refusal_are_turned(self):
        self.assertIn('BOOL turned = sa_policy >= 10 && !def && alt && oth && sa_refuses(oth) && !sa_refuses(alt);', self.ALERT)
        self.assertIn('sa_policy_answer(sa_policy, def != nil, alt != nil, oth != nil, turned)', self.ALERT)


class ThePhone(unittest.TestCase):
    def test_settings_is_left_out_by_its_bundle_id_alone(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(launch.is_settings(d))
            for bundle, want in (('com.apple.Preferences', True), ('com.apple.preferences', False), ('dev.example.app', False)):
                (Path(d) / 'receipt.json').write_text(json.dumps({'bundle_id': bundle}))
                self.assertEqual(launch.is_settings(d), want)

    def test_settings_gets_none_on_a_warm_phone_either(self):
        """A warm phone has the services for whatever app claims it; Settings on it is told as on a phone of its own (is_settings) that there are none."""
        run = RUN.read_text()
        apps = next(ast.literal_eval(n.value) for n in ast.parse(run).body
                    if isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'SERVICES_NOT_FOR' for t in n.targets))
        for app in apps:
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / 'receipt.json').write_text(json.dumps({'bundle_id': app}))
                self.assertTrue(launch.is_settings(d))
        self.assertEqual(apps, ('com.apple.Preferences',))
        self.assertIn("'LINUX_DISPLAY_SERVICE_NOT_FOR': ','.join(SERVICES_NOT_FOR)", run)
        for block in ('int linux_display_service_take_in(', 'void linux_display_service_missing(', 'int linux_display_job_start_wanted('):
            self.assertIn('services_for_app()', function(LAUNCHER, block))

    def test_which_phone_gets_them(self):
        """A warm phone is started with Settings when no app is named, and then handed to any app: without the services that app's calendar,
        health data and purchases failed although the same app's own start had them."""
        with tempfile.TemporaryDirectory() as d:
            for bundle, tokens, want in (('dev.example.app', set(), True), ('dev.example.app', {'noappsvc'}, False), ('dev.example.app', {'device', 'standby'}, True),
                                         ('com.apple.Preferences', set(), False), ('com.apple.Preferences', {'device', 'standby'}, True),
                                         ('com.apple.Preferences', {'device', 'standby', 'noappsvc'}, False)):
                (Path(d) / 'receipt.json').write_text(json.dumps({'bundle_id': bundle}))
                with self.subTest(bundle=bundle, tokens=sorted(tokens)):
                    self.assertEqual(launch.services_on_demand(tokens, d), want)

    def test_no_service_of_an_app_stands_in_a_list(self):
        """The runtime's own launch lists say what there is (service_table.py): a list here would be the one that lacks the next service."""
        self.assertFalse(hasattr(launch, 'APP_SERVICE_JOBS'))
        self.assertIn('noappsvc', launch.ACCEPTED_TOKENS)

    def test_run_gives_the_display_host_the_table_and_the_folder_of_the_programs(self):
        tree = ast.parse(RUN.read_text())
        made = next(n for n in tree.body if getattr(n, 'name', '') == 'services_on_demand')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / 'layer/RuntimeRoot/System/Library/LaunchDaemons').mkdir(parents=True)
            (root / 'layer/RuntimeRoot/System/Library/LaunchDaemons/a.plist').write_bytes(
                plistlib.dumps({'Label': 'com.apple.a', 'Program': '/a', 'MachServices': {'com.apple.a': True}}))
            for tried, want in (('', None), ('com.apple.b,com.apple.c', 'com.apple.b,com.apple.c')):
                source = RUN.parents[1]
                said = {'os': os, 'Path': Path, 're': re, 'sha': lambda p: 'sum', 'SERVICES_NOT_FOR': ('dev.example.none', 'dev.example.more'), 'fl_switch': lambda name, default='1': tried}

                def load(name, path):
                    spec = importlib.util.spec_from_file_location(name, path)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    return module
                said['load'] = load
                exec(compile(ast.Module(body=[made], type_ignores=[]), 'run.py', 'exec'), said)
                record = {}
                env = said['services_on_demand'](SimpleNamespace(runtime_base_layer=root / 'layer', runtime_base_layer_receipt='seal', service_table=root / 'kept'), record, source)
                table = Path(env['LINUX_DISPLAY_SERVICE_TABLE'].removeprefix('/Volumes/SystemRoot'))
                self.assertEqual((table.parent, env['LINUX_DISPLAY_SERVICE_ROOT']), (root / 'kept', str(root / 'layer/RuntimeRoot')))
                self.assertIn(b'com.apple.a\t', table.read_bytes())
                self.assertEqual(env['LINUX_DISPLAY_SERVICE_NOT_FOR'], 'dev.example.none,dev.example.more')
                self.assertEqual((env.get('LINUX_DISPLAY_SERVICE_TRY'), record['services_on_demand']['cache']), (want, 'hit' if tried else 'made'))
            said['fl_switch'] = lambda name, default='1': 'com.apple.b com.apple.c'
            with self.assertRaisesRegex(SystemExit, 'divided by commas'):
                said['services_on_demand'](SimpleNamespace(runtime_base_layer=root / 'layer', runtime_base_layer_receipt='seal', service_table=root / 'kept'), {}, source)

    def test_launch_asks_for_them_and_a_switch_leaves_them_out(self):
        source, run = (HERE.parent / 'launch.py').read_text(), RUN.read_text()
        self.assertIn("if services_on_demand(tokens, args.app_directory):\n            flags += ['--service-table', ", source)
        self.assertIn("if args.service_table is not None and fl_switch('FROSTLINE_LAZY_SERVICES') != '0':\n                env.update(services_on_demand(args, record, SRC))", run)
        # their idle end has no list of tags: the time alone reaches the launcher, in a phone whose own jobs never end too
        self.assertIn("if idle_tags or 'LINUX_DISPLAY_SERVICE_TABLE' in env:\n                env['LINUX_DISPLAY_JOB_IDLE_END'] = str(JOB_IDLE_END_S)", run)


class TheJobsFile(unittest.TestCase):
    """run.py's own lines that find a job's file, run against a runtime that has two"""

    def jobs(self, wanted):
        tree, names = ast.parse(RUN.read_text()), {'_view_host_path', 'LAUNCHD_JOB_FILES'}
        loop = next(n for n in ast.walk(tree) if isinstance(n, ast.For) and ast.unparse(n.iter) == 'args.launchd_job')
        end = next(i for i, line in enumerate(loop.body) if ast.unparse(line).startswith("assert job.get('Label') == label"))
        loop.body = [*loop.body[:end + 1], *ast.parse('found.append(label)').body]
        known = [n for n in tree.body if getattr(n, 'name', '') in names or any(getattr(t, 'id', '') in names for t in getattr(n, 'targets', ()))]
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d).resolve() / 'p/runtime-resources/System/Library/LaunchDaemons'
            folder.mkdir(parents=True)
            for file, label in (('com.apple.calaccessd', 'com.apple.calaccessd'), ('com.apple.Maps.pushdaemon', 'com.apple.Maps.mapspushd')):
                (folder / (file + '.plist')).write_bytes(plistlib.dumps({'Label': label}))
            said = {'os': os, 'Path': Path, 'plistlib': plistlib, 're': re, 'prefix': Path(d).resolve() / 'p', 'record': {}, 'found': [],
                    'args': SimpleNamespace(launchd_job=wanted, runtime_base_layer=d)}
            exec(compile(ast.Module(body=[*known, loop], type_ignores=[]), 'run.py', 'exec'), said)
        return said['found'], said['record']

    def test_a_job_of_the_phone_itself_is_never_left_out(self):
        with self.assertRaises(AssertionError):
            self.jobs(['com.apple.not-in-this-ios'])

    def test_a_job_whose_file_has_another_name_is_found_beside_them(self):
        self.assertEqual(self.jobs(['com.apple.Maps.mapspushd', 'com.apple.calaccessd']),
                         (['com.apple.Maps.mapspushd', 'com.apple.calaccessd'], {}))


if __name__ == '__main__':
    unittest.main()
