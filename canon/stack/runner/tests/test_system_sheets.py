"""iOS's own sheets above the app (launch.py SYSTEM_SHEETS, run.py --system-sheet, runtime/arm-display/system_sheet.h): Face ID's, and on iOS 27
the second page of the question for the contacts.

The job comes from the runtime's own LaunchAngels plist and starts with the first question; only such a job gets a place above the app, and only
when its program has Apple's entitlement for that. The contacts' page is an app of iOS's without a plist, and tccd asks for it. Host-only; nothing is
launched. On a phone only: that the page is there and its answer reaches the app.
Run: python3 -m unittest canon/stack/runner/tests/test_system_sheets.py"""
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

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
sys.path.insert(0, str(HERE))
from test_apps_first_teardown import LAUNCHER, function, run_c   # noqa: E402

FACE = 'com.apple.LocalAuthenticationUIService'
PAGE = '/Applications/LimitedAccessPromptView.app'
SHEET = RUNTIME / 'arm-display/system_sheet.h'


def from_run_py(*names):
    tree = ast.parse((RUNTIME / 'app-runner/run.py').read_text())
    scope = {'re': re, 'os': os, 'Path': Path}
    exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names], []), 'run.py', 'exec'), scope)
    return scope


class TheJob(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.view = Path(folder.name)
        self.job = from_run_py('_view_host_path', 'system_sheet_job')['system_sheet_job']
        program = self.view / 'Applications/LocalAuthenticationUIService.app/LocalAuthenticationUIService'
        program.parent.mkdir(parents=True)
        program.write_bytes(b'')
        self.plist({'Label': FACE, 'Program': '/Applications/LocalAuthenticationUIService.app/LocalAuthenticationUIService', 'MachServices': {'b.two': True, 'a.one': True}})

    def plist(self, job, label=FACE):
        path = self.view / ('System/Library/LaunchAngels/%s.plist' % label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps(job))

    def test_it_is_the_runtimes_own(self):
        job = self.job(self.view, FACE)
        self.assertEqual((job['program'], job['services'], job['tag']), ('/Applications/LocalAuthenticationUIService.app/LocalAuthenticationUIService', ['a.one', 'b.two'], 'vs_localauthenticationuiservice'))

    def test_a_runtime_without_it_has_none(self):
        self.assertIsNone(self.job(self.view, 'com.apple.Other'))
        (self.view / 'Applications/LocalAuthenticationUIService.app/LocalAuthenticationUIService').unlink()
        self.assertIsNone(self.job(self.view, FACE))

    def test_what_is_no_such_job_is_refused(self):
        good = {'Label': FACE, 'Program': '/Applications/LocalAuthenticationUIService.app/LocalAuthenticationUIService', 'MachServices': {'a.one': True}}
        for bad in (dict(good, Label='com.apple.Other'), dict(good, Program='relative'), dict(good, MachServices={}), dict(good, MachServices={'a one': True})):
            with self.subTest(bad), self.assertRaises(RuntimeError):
                self.plist(bad)
                self.job(self.view, FACE)
        with self.assertRaises(RuntimeError):
            self.job(self.view, '../' + FACE)

    def test_a_sheet_that_is_an_app_of_ios(self):
        """It is found by the question's bundle id (launcher.c looks for UIKitApplication:<bundle id>); the plist's sheet keeps its label."""
        self.assertEqual(self.job(self.view, FACE)['label'], FACE)
        self.assertIsNone(self.job(self.view, PAGE))
        app = self.view / PAGE.lstrip('/')
        app.mkdir(parents=True)
        info = {'CFBundleIdentifier': 'com.example.Page', 'CFBundleExecutable': 'Page_View'}
        (app / 'Info.plist').write_bytes(plistlib.dumps(info))
        self.assertIsNone(self.job(self.view, PAGE))
        (app / 'Page_View').write_bytes(b'')
        self.assertEqual(self.job(self.view, PAGE), {'spec': PAGE + '/Page_View', 'program': PAGE + '/Page_View', 'services': ['com.example.Page'],
                                                     'label': 'UIKitApplication:com.example.Page', 'tag': 'vs_page_view'})
        for bad in (dict(info, CFBundleIdentifier='a b'), dict(info, CFBundleIdentifier=''), dict(info, CFBundleExecutable='../x'), {}):
            with self.subTest(bad), self.assertRaises(RuntimeError):
                (app / 'Info.plist').write_bytes(plistlib.dumps(bad))
                self.job(self.view, PAGE)
        for bad in ('/Applications/../x.app', '/usr/x.app', '/Applications/a/b.app'):
            with self.subTest(bad), self.assertRaises(RuntimeError):
                self.job(self.view, bad)


class TheLaunch(unittest.TestCase):
    def test_every_phone_has_face_ids(self):
        plans = json.loads((HERE / 'fixtures/launch-plan-26.5.json').read_text())
        for name, plan in plans.items():
            argv = plan['argv']
            with self.subTest(name):
                self.assertEqual([argv[i + 1] for i, word in enumerate(argv) if word == '--system-sheet'], [FACE])

    def test_the_contacts_page_from_ios_27_on(self):
        spec = importlib.util.spec_from_file_location('launch_for_sheets', HERE.parent / 'launch.py')
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
        for runtime, want in ((None, (FACE,)), ('ios-26.5-23F77-arm64', (FACE,)), ('ios-27.2-24B8117-arm64', (FACE, PAGE))):
            with self.subTest(runtime):
                self.assertEqual(launch.system_sheets(runtime), want)
        self.assertIn("for label in system_sheets(runtime) for x in ('--system-sheet', label)", (HERE.parent / 'launch.py').read_text())

    def test_tccd_may_ask_on_a_phone_with_the_page_and_on_no_other(self):
        asker = from_run_py('system_sheet_asker')['system_sheet_asker']
        tccd = {'com.apple.tccd': {'tag': 'tccd'}}
        self.assertEqual([asker(*x) for x in (({FACE: {}, PAGE: {}}, tccd), ({FACE: {}}, tccd), ({PAGE: {}}, {}), ({}, tccd))], ['tccd', '', '', ''])
        text = (RUNTIME / 'app-runner/run.py').read_text()
        self.assertIn("            if asker:\n                env['LINUX_DISPLAY_SHEET_ASKERS'] = asker\n", text)


class WhoGetsAPlace(unittest.TestCase):
    PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L
struct daemon_spec { const char *tag; };
static struct daemon_spec daemon_specs[] = {{"securityd"}, {"vs_face"}, {"vs_facebook"}, {"app_t"}, {"vs_idle"}};
static long daemon_pids[] = {100, 200, 300, 400, DAEMON_DEMAND_PLACEHOLDER+5};
static int daemon_count = 5;
%s
int main(void) {
 int none=linux_display_job_is_sheet(200);
 setenv("LINUX_DISPLAY_SHEET_TAGS","vs_other,vs_face,vs_idle",1);
 printf("%%d %%d %%d %%d %%d %%d %%d %%d\n", none, linux_display_job_is_sheet(200), linux_display_job_is_sheet(100), linux_display_job_is_sheet(300), linux_display_job_is_sheet(400),
        linux_display_job_is_sheet(900), linux_display_job_is_sheet(0), linux_display_job_is_sheet(DAEMON_DEMAND_PLACEHOLDER+5));
 return 0;
}
'''

    def test_only_a_running_job_of_the_list(self):
        """200 is the sheet's program; the app (900), a UI test's app, another view service and a job that does not run are not."""
        source = self.listed('int linux_display_job_is_sheet(long pid) ')
        self.assertEqual(run_c(self.PROGRAM % source).split(), ['0', '1', '0', '0', '0', '0', '0', '0'])

    def listed(self, line):
        return function(LAUNCHER, 'static int daemon_pid_listed(') + '\n' + next(x for x in LAUNCHER.splitlines() if x.startswith(line))

    def test_who_may_ask_for_one_gets_no_place_of_its_own(self):
        """100 is a daemon of LINUX_DISPLAY_SHEET_ASKERS: it may ask, as the sheets themselves, and is no sheet; nobody asks where the list is not set."""
        source = self.listed('int linux_display_job_asks_for_sheets(long pid) ').replace('linux_display_job_asks_for_sheets', 'linux_display_job_is_sheet')
        self.assertEqual(run_c(self.PROGRAM % source).split(), ['0'] * 8)
        self.assertEqual(run_c(self.PROGRAM.replace('LINUX_DISPLAY_SHEET_TAGS","vs_other,vs_face,vs_idle', 'LINUX_DISPLAY_SHEET_ASKERS","securityd') % source).split(),
                         ['0', '0', '1', '0', '0', '0', '0', '0'])

    def test_what_each_of_them_is_let_in_for(self):
        """The first lines of cv_system_sheet_accept as they are: a scene's workspace is a sheet's alone. 2 = a sheet, 3 = an asker, 4 = neither."""
        accept = SHEET.read_text()
        accept = accept[accept.index('int cv_system_sheet_accept('):]
        body = accept[accept.index('{') + 1:accept.index('    if (!sh_start())')].replace('linux_display_job_asks_for_sheets && ', '').replace('!linux_display_job_is_sheet || ', '')
        out = run_c(r"""
#include <errno.h>
#include <stdio.h>
#define BOOL int
static int linux_display_job_is_sheet(long p) { return p == 2; }
static int linux_display_job_asks_for_sheets(long p) { return p == 3; }
static int accept_(long pid, int workspace) {%s return 0; }
int main(void) { for (int w = 0; w < 2; w++) for (long p = 2; p < 5; p++) printf("%%d ", accept_(p, w) == ENOTSUP); return 0; }
""" % body)
        self.assertEqual(out.split(), ['0', '0', '1', '0', '1', '1'])
        opens = (RUNTIME / 'arm-uis-initialization/listener.m').read_text()
        opens = opens[opens.index('- (int)startOpenApplicationListener {'):opens.index('- (int)configureOpenConnection:(id)connection viewServicesOnly:(BOOL)viewServicesOnly {')]
        self.assertIn('if(askers&&*askers&&cv_system_sheet_accept)refused=[refused arrayByAddingObject:alerts];', opens)
        self.assertRegex(opens, r'(?s)isEqualToString:alerts\]\).{0,500}!cv_system_sheet_accept\([^\n]*,0\)\)\{ \[connection activate\]; return; \}\n            \}\n            \[connection invalidate\];')

    def test_the_list_is_the_runners_and_the_listener_asks_it(self):
        self.assertIn("env['LINUX_DISPLAY_SHEET_TAGS'] = ','.join(x for x in [env.get('LINUX_DISPLAY_SHEET_TAGS'), sheet['tag']] if x)",
                      (RUNTIME / 'app-runner/run.py').read_text())
        listener = (RUNTIME / 'arm-uis-initialization/listener.m').read_text()
        self.assertRegex(listener, r"refused=@\[[^\n]*@\"com\.apple\.springboard\.remote-alert-service\"\];")
        self.assertRegex(listener, r"result=cv_system_sheet_accept\([^\n]*workspace\);")
        self.assertIn("if(!result)[connection activate];else [connection invalidate];", listener)

    def test_and_only_with_apples_entitlement(self):
        """Every request of the service goes through the one look at the asker's own entitlement (MEASURED iOS 26.5: the sheet's program has it)."""
        text = (RUNTIME / 'arm-display/system_sheet.h').read_text()
        self.assertIn('#define SH_ENTITLEMENT @"com.apple.springboard.remote-alert"', text)
        for request in ('createRemoteAlertHandleContextWithDefinition:', 'remoteAlertHandleContextsForDefinition:'):
            self.assertRegex(text, r'- \(id\)%s[^{]*\{\s*@synchronized\(self\) \{\s*id asker = \[self asker\]' % request)
        self.assertRegex(text, r"BOOL ok = \[token respondsToSelector:has\] && [^\n]*\(token, has, SH_ENTITLEMENT\);\n[^\n]*\n    return ok \? c : nil;")
        accept = text[text.index('int cv_system_sheet_accept('):]
        self.assertRegex(accept[:accept.index('\n}')], r'if \(!asks && \([^\n]*!linux_display_job_is_sheet\(pid\)\)\) return ENOTSUP;')


class TheRecord(unittest.TestCase):
    """What the host writes of a sheet for `look`: the app can put any name into that folder."""
    PROGRAM = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
%s
int main(int argc, char **argv) {
 (void)argc; if(chdir(argv[1]))return 1;
 FILE *f=fopen("own.txt","w"); fputs("the app's",f); fclose(f);
 if(symlink("own.txt","tmp")||symlink("own.txt","record"))return 1;
 int e=sh_write("tmp","record","{\"up\":true}",11); char own[32]={0},got[32]={0},to[32];
 f=fopen("own.txt","r"); if(!fgets(own,sizeof own,f))return 1; fclose(f);
 f=fopen("record","r"); if(!fgets(got,sizeof got,f))return 1; fclose(f);
 printf("%%d|%%s|%%s|%%d", e, own, got, readlink("record",to,sizeof to)<0);
 return 0;
}
'''

    def test_no_link_of_the_apps_is_followed(self):
        text = SHEET.read_text()
        out = run_c(self.PROGRAM % text[text.index('/* sheet record (begin)'):text.index('/* sheet record (end) */')])
        self.assertEqual(out, '0|the app\'s|{"up":true}|1')
        state = text[text.index('static void sh_state('):]
        self.assertIn('sh_write("/frames/.frostline-system-sheet.tmp", "/frames/frostline-system-sheet.json"', state[:state.index('\n}\n')])

    def test_nor_for_the_face_that_stays_enrolled(self):
        text = (RUNTIME / 'arm-frontboard-provider/host_scene.m').read_text()
        follower = text[text.index('- (void)followFace {'):]
        follower = follower[:follower.index('\n}\n')]
        self.assertIn('open(kept.fileSystemRepresentation,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0644)', follower)
        self.assertNotIn('writeToFile', follower)
        self.assertRegex(follower, r'if \(!access\(kept\.fileSystemRepresentation,F_OK\)\)[^;]*CVFaceEnroll\(1\)')   # and is there after a new start
        self.assertIn('else if (word==CV_FACE_UNENROLL) unlink(kept.fileSystemRepresentation);', follower)
        self.assertIn('[target followFace];', (RUNTIME / 'arm-frontboard-provider/provider_bridge.m').read_text())


class WhereATouchGoes(unittest.TestCase):
    """display.c's own router with a window server that sees the app (pid 10) everywhere but at y > 500, where the sheet (pid 20) has content."""
    PROGRAM = r'''
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define VS_HID_MAX 4
#define RTLD_DEFAULT ((void *)0)
struct cv_iohid_route { void *transport,*read_live_lease,*lease_context; uint32_t context_id; double dx,dy; long pid; const char *why; };
struct vs_hid { long pid; void *t; };
static int transport;
static struct vs_hid vs_hid[VS_HID_MAX]={{20,&transport}};
static pthread_mutex_t vs_hid_lock=PTHREAD_MUTEX_INITIALIZER;
static _Atomic int vs_hid_live=1;
static _Atomic long vs_hid_focus_pid; static _Atomic uint32_t vs_hid_focus_context;
static int alive=1; static int vs_hid_alive(const struct vs_hid *v){ return v->pid>0&&alive; }
static void *vs_hid_read_lease=&transport;
static int linux_display_job_is_keyboard(long pid){ return pid<0; }
static int hit(double x,double y,uint32_t *c,int *p){ (void)x; if(y<0)return ENOENT; *p=y>500?20:10; *c=y>500?201:101; return 0; }
static void *dlsym(void *h,const char *n){ (void)h; return !strcmp(n,"cv_gca_hit_test")?(void *)hit:NULL; }
static long up; static int cv_system_sheet_target(long *p,uint32_t *c){ if(!up)return 0; *p=up;*c=200;return 1; }
%s
%s
static void at(double y,int key){ struct cv_iohid_route r={0}; int e=vs_hid_route(1,y,key,101,&r); if(e)printf("app "); else printf("%%ld/%%u ",r.pid,r.context_id); }
int main(void) {
 if(!freopen("/dev/null","w",stderr))return 1;
 at(100,0); at(0,1);
 up=20; linux_display_keyboard_focus(20,200); at(100,0); at(-1,0); at(600,0); at(0,1);
 up=0; linux_display_keyboard_focus(0,0); at(100,0); at(0,1);
 up=20; alive=0; at(100,0);
 return 0;
}
'''

    def test_all_to_the_sheet_while_it_is_up_and_none_after_it(self):
        display = (RUNTIME / 'arm-display/display.c').read_text()
        route = function(display, 'static int vs_hid_route(').replace('if(cv_system_sheet_target&&', 'if(').replace('vs&&linux_display_job_is_keyboard&&', 'vs&&')
        out = run_c(self.PROGRAM % (function(display, 'void linux_display_keyboard_focus('), route))
        self.assertEqual(out.split(), ['app', 'app', '20/200', '20/200', '20/201', '20/201', 'app', 'app', 'app'])


class TheEnd(unittest.TestCase):
    def test_a_sheet_goes_when_the_app_leaves_the_screen(self):
        """MEASURED iOS 26.5 before this: behind the home screen and the lock the question stayed open, and a match gave the unseen app success."""
        program = r'''
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#define ARM_FRONTBOARD_PROVIDER 1
#define RTLD_DEFAULT ((void *)0)
typedef int (*cv_rb_set_foreground_fn)(long,int);
static _Atomic long scene_foreground_pid=7,uis_actual_child=7,host_home_pid; static void *_Atomic scene_foreground_owner; static void *frontboard_provider_owner=&scene_foreground_pid;
static int refused; static int cv_provider_bridge_set_foreground(void *f,int on,const char *w){ (void)f;(void)w; printf("scene%%d ",on); return refused; }
static void *dlsym(void *h,const char *n){ (void)h;(void)n; return NULL; }
static void leave(void){ printf("leave "); }
#define cv_system_sheet_leave leave
%s
int main(void) { if(!freopen("/dev/null","w",stderr))return 1; linux_display_host_home(0,"t"); linux_display_host_home(1,"t"); refused=EAGAIN; linux_display_host_home(0,"t"); return 0; }
'''
        source = function((RUNTIME / 'arm-display/display.c').read_text(), 'int linux_display_host_home(int foreground,const char *why) {').replace('&&cv_system_sheet_leave)', ')')
        self.assertEqual(run_c(program % source).split(), ['scene0', 'leave', 'scene1', 'scene0'])
        text = SHEET.read_text()
        leave = text[text.index('void cv_system_sheet_leave(void) {'):]
        self.assertIn('for (FrostlineSheet *s in all) [h end:s ', leave[:leave.index('\n}\n')])

    def test_what_ends_with_it(self):
        """The picture, the touches, the keys, the app's own state and the record; and who can end it."""
        text = SHEET.read_text()
        end = text[text.index('- (void)end:(FrostlineSheet *)s why:'):]
        end = end[:end.index('\n}\n')]
        for part in ('[s.layer removeFromSuperlayer];', 'atomic_store(&sh_up_pid, next ? next.pid : 0); atomic_store(&sh_up_context, next ? next.baseContext : 0);',
                     'linux_display_keyboard_focus(next ? next.pid : 0, next ? next.baseContext : 0);', 'sh_state(next); if (!next) sa_scene_deactivation_for(SH_REASON, 0);', 'sa_overlay_show();'):
            self.assertIn(part, end)
        for why in ('its program is gone', 'its asker is gone', 'the asker ended it', 'the sheet ended itself', 'the sheet left', 'the sheet closed its scene'):
            self.assertRegex(text, r'end:s why:[^\n]*@"%s"' % why)

    def test_it_is_upright_on_a_phone(self):
        """as on an iPhone, whatever the app below does (READ iOS 26.5: LACUserInterfaceSupportedOrientations)"""
        self.assertIn('if (!fl_screen_is_pad() && sh_can(settings, facing)) ((void (*)(id, SEL, long))objc_msgSend)(settings, facing, 1);', SHEET.read_text())

    def test_an_alert_or_a_banner_that_goes_leaves_it(self):
        text = (RUNTIME / 'arm-display/system_alert.m').read_text()
        hides = [line for line in text.splitlines() if 'sa_overlay.hidden = !' in line]
        self.assertEqual(len(hides), 3)
        for line in hides:
            self.assertIn('!sa_sheet_root.sublayers.count', line)


if __name__ == '__main__':
    unittest.main()
