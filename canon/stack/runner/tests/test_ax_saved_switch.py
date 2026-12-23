"""Each app process starts with accessibility off, whatever the device saved (runtime/app-runner/ax_saved_switch.h).

The observer turns it on after the first frame, and libAccessibility saves that. The next app process on the device read it on, and UIKit
then ran its accessibility start inside the launch: about 640 of 978 ms of Ignite's main thread before didFinishLaunching (MEASURED).

1. The header is compiled as it is, against a model of libAccessibility and UIKit, as their code reads: values kept in each process,
   read from the preferences once and again only at a Darwin notification, all of them; a setter that saves the first key, posts, and
   saves the key derived from it only then; UIKit starts its server when the value turns on, and stops it when it turns off. The model
   also runs the ways NOT taken: Apple's own setter, which stops the server of a process that is up, and a switch-on without what was
   taken back in place, where such a process sees the derived key off for a moment (MEASURED: 10 ms).
2. Where it runs: in the app's process only, before anything asks, and only when run.py says so.
What Apple's code does with it on a phone is a device check. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_ax_saved_switch"""
import ast
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
OBSERVER = RUNTIME / 'app-runner/text_input.m'
RUN = RUNTIME / 'app-runner/run.py'

CF = r'''
typedef const char *CFStringRef; typedef const void *CFPropertyListRef; typedef const void *CFBooleanRef; typedef unsigned char Boolean;
#define NULL ((void *)0)
#define CFSTR(s) s
extern const void *const kCFBooleanFalse, *const kCFBooleanTrue; extern const CFStringRef kCFPreferencesCurrentUser, kCFPreferencesAnyHost;
Boolean CFPreferencesGetAppBooleanValue(CFStringRef key, CFStringRef app, Boolean *there);
void CFPreferencesSetValue(CFStringRef key, CFPropertyListRef value, CFStringRef app, CFStringRef user, CFStringRef host);
'''

HARNESS = r'''
#include <CoreFoundation/CoreFoundation.h>
#include <stdio.h>
#include <string.h>
#include "ax_saved_switch.h"

const void *const kCFBooleanFalse = "false", *const kCFBooleanTrue = "true"; const CFStringRef kCFPreferencesCurrentUser = "user", kCFPreferencesAnyHost = "any";
enum { APP_AX, AUTOMATION, GENERAL, KEYS };
static const char *const NAMES[KEYS] = {"ApplicationAccessibilityEnabled", "AutomationEnabled", "AccessibilityEnabled"};
static int saved[KEYS], writes;   /* the device's preferences: one for all processes */
static int key(CFStringRef k, CFStringRef app) { if (strcmp(app, "com.apple.Accessibility")) return -1;
    for (int i = 0; i < KEYS; i++) if (!strcmp(NAMES[i], k)) return i;
    return -1; }
Boolean CFPreferencesGetAppBooleanValue(CFStringRef k, CFStringRef app, Boolean *there) { int i = key(k, app); if (there) *there = i >= 0; return i >= 0 && saved[i]; }
void CFPreferencesSetValue(CFStringRef k, CFPropertyListRef v, CFStringRef app, CFStringRef user, CFStringRef host) {
    int i = key(k, app); if (i < 0 || strcmp(user, "user") || strcmp(host, "any")) return; saved[i] = v != kCFBooleanFalse; writes++; }

/* one process: what libAccessibility keeps (-1: not asked yet), UIKit's accessibility server, and how often a value was seen to go off */
typedef struct { int up, app_ax, general, server, starts, stops, dips; } process;
static process P[8];
static void ask(process *p) { int a = saved[APP_AX], g = saved[GENERAL]; p->dips += (p->app_ax == 1 && !a) + (p->general == 1 && !g); p->app_ax = a; p->general = g; }
static int enabled(process *p) { if (p->app_ax < 0) ask(p); return p->app_ax; }
static void uikit(process *p) { int on = enabled(p); if (on == p->server) return; p->server = on; if (on) p->starts++; else p->stops++; }
static void posted(void) { for (int i = 0; i < 8; i++) if (P[i].up && P[i].app_ax >= 0) { ask(&P[i]); uikit(&P[i]); } }
static void apple_set(process *p, int on) { p->app_ax = on; saved[APP_AX] = on; posted(); saved[AUTOMATION] = saved[GENERAL] = p->general = on; posted(); }

static process *starts(int i) { P[i] = (process){1, -1, -1, 0, 0, 0, 0}; return &P[i]; }
static int launch(process *p) { uikit(p); return p->starts; }            /* UIApplicationMain; returns the starts inside the launch */
static void first_frame(process *p) { fl_ax_saved_back(); apple_set(p, 1); uikit(p); }       /* text_input.m ax_runtime_switch_on */
static void say(const char *what, int in_launch, process *p) { printf("%s in-launch %d then %d starts %d saved %d%d%d\n", what, in_launch, enabled(p), p->starts, saved[0], saved[1], saved[2]); }

int main(void) {
    process *app = starts(0);
    int on = fl_ax_saved_off(), n = launch(app); first_frame(app); say("first-start", n, app); printf("was-on %d writes %d\n", on, writes);
    process *beside = starts(1); launch(beside);                         /* a process that is up over the relaunch */

    app->up = 0; app = starts(2); n = launch(app); first_frame(app); say("relaunch-as-before", n, app);

    app->up = 0; app = starts(3); on = fl_ax_saved_off(); n = launch(app);
    printf("was-on %d writes %d in-the-launch saved %d%d%d\n", on, writes, saved[0], saved[1], saved[2]);
    process *late = starts(4); int m = launch(late);                      /* starts before the switch-on */
    printf("beside-in-the-launch %d stops %d\n", enabled(beside), beside->stops);
    first_frame(app); say("relaunch", n, app); say("started-meanwhile", m, late);
    printf("beside %d starts %d stops %d dips %d\n", enabled(beside), beside->starts, beside->stops, beside->dips);

    app->up = 0; app = starts(6); on = fl_ax_saved_off(); launch(app); fl_ax_taken = 0; first_frame(app);   /* not put back first */
    printf("not-put-back was-on %d beside dips %d\n", on, beside->dips);

    app->up = 0; app = starts(5); apple_set(app, 0); n = launch(app); first_frame(app);   /* the way not taken */
    printf("apple-setter in-launch %d beside starts %d stops %d\n", n, beside->starts, beside->stops);
    return 0;
}
'''


def function(src: str, signature: str) -> str:
    i = src.index(signature)
    return src[i:src.index('\n}\n', i)]


@unittest.skipUnless(OBSERVER.is_file() and shutil.which('cc'), 'needs the runtime sources and cc')
class SavedSwitch(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / 'CoreFoundation').mkdir()
            (d / 'CoreFoundation/CoreFoundation.h').write_text(CF)
            (d / 'harness.c').write_text(HARNESS)
            subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-I', str(d), '-I', str(OBSERVER.parent), '-o', str(d / 'h'),
                            str(d / 'harness.c')], check=True, capture_output=True, text=True)
            cls.said = subprocess.run([str(d / 'h')], check=True, capture_output=True, text=True, timeout=20).stdout.splitlines()

    def test_the_model_shows_the_fault_without_it(self) -> None:
        self.assertIn('relaunch-as-before in-launch 1 then 1 starts 1 saved 111', self.said)

    def test_a_relaunch_starts_as_the_first_start_does(self) -> None:
        self.assertIn('first-start in-launch 0 then 1 starts 1 saved 111', self.said)
        self.assertIn('relaunch in-launch 0 then 1 starts 1 saved 111', self.said)

    def test_all_three_keys_go_off_and_nothing_is_written_when_none_is_on(self) -> None:
        self.assertIn('was-on 0 writes 0', self.said)
        self.assertIn('was-on 3 writes 3 in-the-launch saved 000', self.said)

    def test_a_process_that_is_up_never_sees_it(self) -> None:
        self.assertIn('beside-in-the-launch 1 stops 0', self.said)
        self.assertIn('beside 1 starts 1 stops 0 dips 0', self.said)
        self.assertIn('not-put-back was-on 3 beside dips 1', self.said)   # why what was taken goes back before the switch-on
        self.assertIn('apple-setter in-launch 0 beside starts 2 stops 1', self.said)   # why it is not Apple's setter

    def test_a_process_that_starts_meanwhile_is_turned_on_with_the_app(self) -> None:
        self.assertIn('started-meanwhile in-launch 0 then 1 starts 1 saved 111', self.said)


@unittest.skipUnless(OBSERVER.is_file(), 'needs the runtime sources')
class WhereItRuns(unittest.TestCase):
    TEXT = OBSERVER.read_text() if OBSERVER.is_file() else ''

    def test_in_the_app_process_only_once_the_mode_is_known(self) -> None:
        ctor = function(self.TEXT, '__attribute__((constructor)) static void frostline_text_input_install(void)')
        hosted, app = ctor[:ctor.index('#endif')], ctor[ctor.index('#endif'):]
        self.assertNotIn('ax_runtime_saved_off', hosted)   # a view service starts while the app is up: the switch is the app's
        order = [app.index(c) for c in ('ax_runtime_enable();', 'ax_runtime_saved_off();', 'ax_runtime_after_first_frame();')]
        self.assertEqual(order, sorted(order))

    def test_what_was_taken_goes_back_right_before_the_switch_on(self) -> None:
        f = function(self.TEXT, 'static void ax_runtime_switch_on(void) {')
        order = [f.index(c) for c in ('ax_runtime[@"app_before"]', 'fl_ax_saved_back();', 'set_app(1)', 'set_automation(1)')]
        self.assertEqual(order, sorted(order))

    def test_only_when_the_runner_says_so_and_in_the_lazy_mode(self) -> None:
        f = function(self.TEXT, 'static void ax_runtime_saved_off(void)')
        self.assertIn('getenv("FROSTLINE_AX_START_OFF")', f)
        self.assertLess(f.index('!strcmp(asked, "1")'), f.index('fl_ax_saved_off()'))
        self.assertLess(f.index('[ax_runtime[@"mode"] isEqual:@"lazy"]'), f.index('fl_ax_saved_off()'))

    def test_the_runner_says_so_exactly_where_it_writes_the_switch_off(self) -> None:
        tree = ast.parse(RUN.read_text())
        seed = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'accessibility_seed')
        sets = [n for n in ast.walk(tree) if isinstance(n, ast.If) and any('FROSTLINE_AX_START_OFF' in ast.unparse(b) for b in n.body)
                and not any(isinstance(b, ast.If) for b in n.body)]
        self.assertEqual(len(sets), 1)
        ns: dict = {}
        exec(compile(ast.Module(body=[seed], type_ignores=[]), str(RUN), 'exec'), ns)

        def env(veto: str = '1', **on: bool) -> dict:
            flags = ('ax_systemwide_server', 'accessibility_runtime', 'no_lazy_accessibility_runtime')
            args = type('Args', (), {f: on.get(f, False) for f in flags})()
            at: dict = {'env': {}, 'ax_ui': ns['accessibility_seed'](args, {'FROSTLINE_UITEST_AX_SEED': veto})}
            exec(compile(ast.Module(body=[sets[0]], type_ignores=[]), str(RUN), 'exec'), at)
            return at['env']

        self.assertEqual(env(), {'FROSTLINE_AX_START_OFF': '1'})
        self.assertEqual(env(ax_systemwide_server=True), {})   # a UI test run
        self.assertEqual(env(accessibility_runtime=True), {})   # on at launch, asked for
        self.assertEqual(env(no_lazy_accessibility_runtime=True), {})   # nothing is written at all
        self.assertEqual(env(veto='0'), {})


if __name__ == '__main__':
    unittest.main()
