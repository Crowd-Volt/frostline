"""The device's screen is on: its app holds the backlight level (runtime/app-runner/backlight_level.h), and no system process touches it.

UIKit reads the state of com.apple.backboardd.backlight.changed and takes 0 for a screen that is off: it then ends its own animations at
once, and a push, a pop and the zoom transition are one frame. Nobody set that state before.

1. The level: the header is compiled as it is, against a notifyd of a few lines that keeps notifyd's one hard rule: a state lives as long
   as somebody is registered for its name, and an unknown name answers 0 without an error. Apps start, lock, end; what does the next read?
2. System processes: the constructor of the library that is in every process DisplayHost starts (linux-uikit-mark) is run as notifyd and
   as others. It must start no thread and ask notifyd nothing. A thread that registered from inside notifyd held libnotify's lock and
   waited for notifyd's own start, which waited for that lock: 4 of 24 cold starts hung (MEASURED).
No Apple frameworks or Darling: that UIKit slides at this level is a device check. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_backlight_level"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_macho import LOADER_H   # noqa: E402

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
MARK = RUNTIME / 'linux-uikit-mark/uikit_mark.c'
OBSERVER = RUNTIME / 'app-runner/text_input.m'

NOTIFY = r'''
#include <stdint.h>
#define NOTIFY_STATUS_OK 0
uint32_t notify_register_check(const char *name, int *token);
uint32_t notify_set_state(int token, uint64_t state);
uint32_t notify_get_state(int token, uint64_t *state);
uint32_t notify_post(const char *name);
uint32_t notify_cancel(int token);
'''

HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <notify.h>

/* notifyd: a row per registration, a state per name; process `me` makes the calls */
static struct { const char *name; int process; } reg[64];
static struct { char name[64]; uint64_t state; int posts; } row[8];
static int me = 1, up = 1, registered;   /* up 0: a launch without services has no notifyd */
static int at(const char *name) { for (int i = 0; i < 8; i++) if (!strcmp(row[i].name, name)) return i; return -1; }
static void sweep(void) {   /* a state goes with the last registration of its name */
    for (int i = 0; i < 8; i++) { int held = 0;
        for (int t = 0; t < registered; t++) held |= reg[t].name && !strcmp(reg[t].name, row[i].name);
        if (!held) memset(&row[i], 0, sizeof(row[i])); } }
uint32_t notify_register_check(const char *name, int *token) {
    if (!up) return 9;   /* server not found */
    if (at(name) < 0) { int i = at(""); strcpy(row[i].name, name); }
    reg[registered].name = row[at(name)].name; reg[registered].process = me; *token = registered++; return 0; }
uint32_t notify_set_state(int token, uint64_t state) { row[at(reg[token].name)].state = state; return 0; }
uint32_t notify_get_state(int token, uint64_t *state) { *state = row[at(reg[token].name)].state; return 0; }
uint32_t notify_post(const char *name) { if (!up) return 9; if (at(name) >= 0) row[at(name)].posts++; return 0; }
uint32_t notify_cancel(int token) { reg[token].name = NULL; sweep(); return 0; }
static void ends(int process) { for (int t = 0; t < registered; t++) if (reg[t].process == process) reg[t].name = NULL; sweep(); }

#include "backlight_level.h"

static int tokens[8] = {-1, -1, -1, -1, -1, -1, -1, -1};   /* each process has its own copy of the header's token */
static void in(int process) { tokens[me] = fl_backlight_token; me = process; fl_backlight_token = tokens[me]; }
static int level(void) { int was = me, token; uint64_t state = 0; me = 7; if (notify_register_check(FL_BACKLIGHT_NAME, &token)) return -1;
    notify_get_state(token, &state); notify_cancel(token); me = was; return (int)state; }
static int posts(void) { int i = at(FL_BACKLIGHT_NAME); return i < 0 ? 0 : row[i].posts; }
static int held(int process) { int n = 0; for (int t = 0; t < registered; t++) n += reg[t].name && reg[t].process == process; return n; }
static void lock(int on) { static int dark = -1; if (dark < 0 || !reg[dark].name) notify_register_check(FL_BLANKED_NAME, &dark);
    notify_set_state(dark, on); fl_backlight_set(on ? 0 : fl_backlight_on()); }
enum { APP = 1, NEXT = 2, THIRD = 3 };

int main(void) {
    int uikit; uint64_t state = 9;
    if (getenv("FROSTLINE_INSTANT_NAVIGATION")) {   /* up --instant-navigation: the whole life of a device */
        fl_backlight_app_started(); printf("instant %d posts %d locked %d\n", level(), posts(), fl_screen_blanked());
        lock(1); printf("instant-locked %d locked %d\n", level(), fl_screen_blanked()); lock(0); printf("instant-unlocked %d locked %d\n", level(), fl_screen_blanked());
        ends(APP); in(NEXT); fl_backlight_app_started(); printf("instant-relaunched %d\n", level());
        return 0;
    }
    notify_register_check(FL_BACKLIGHT_NAME, &uikit); notify_get_state(uikit, &state); printf("uikit-first %d", (int)state);
    fl_backlight_app_started(); notify_get_state(uikit, &state); printf(" then %d posts %d\n", (int)state, posts());
    notify_cancel(uikit); printf("held %d registrations %d\n", level(), held(APP));
    in(NEXT); fl_backlight_app_started(); printf("second-app %d posts %d", level(), posts());
    ends(APP); printf(" after-the-first-ended %d\n", level());
    lock(1); printf("locked %d posts %d\n", level(), posts());
    in(THIRD); fl_backlight_app_started(); printf("started-while-locked %d\n", level());
    in(NEXT); lock(0); printf("unlocked %d\n", level());
    lock(1); ends(NEXT); printf("locked-app-ended %d\n", level());
    in(4); fl_backlight_app_started(); printf("relaunched %d\n", level());
    in(5); up = 0; fl_backlight_app_started(); printf("no-notifyd status %u token %d\n", (unsigned)fl_backlight_set(100), fl_backlight_token);
    return 0;
}
'''


FLUSH = 'static void sys_icache_invalidate(void *at, unsigned long size) { (void)at; (void)size; }\n'
DYLD = '#include <stdint.h>\nstruct mach_header;\nvoid _dyld_register_func_for_add_image(void (*)(const struct mach_header *, intptr_t));\n'
DISPATCH = '#define dispatch_get_main_queue() 0\nvoid dispatch_async_f(int queue, void *context, void (*work)(void *));\n'
IMAGE_NAME = 'static const char *fl_image_install_name(const struct mach_header *mh) { (void)mh; return 0; }\n'
GETSECT = '#include <stdint.h>\n#include <mach-o/loader.h>\nstatic uint8_t *getsectiondata(const struct mach_header_64 *mh, const char *seg, const char *sect, ' \
          'unsigned long *size) { (void)mh; (void)seg; (void)sect; (void)size; return 0; }\n'
# runs the library's constructor as the process NAME and says what it started
AS_A_PROCESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <pthread.h>
#include <notify.h>
static int threads, asked, queued;
static const char *name = "";
const char *getprogname(void) { return name; }
static int count_thread(pthread_t *t, const void *a, void *(*f)(void *), void *u) { (void)a; (void)f; (void)u; *t = pthread_self(); threads++; return 1; }
#define pthread_create count_thread
#define __attribute__(x)   /* not at load: main calls the constructor, once for each name */
#include "linux-uikit-mark/uikit_mark.c"
#undef __attribute__
void _dyld_register_func_for_add_image(void (*f)(const struct mach_header *, intptr_t)) { (void)f; }
void dispatch_async_f(int queue, void *context, void (*work)(void *)) { (void)queue; (void)context; (void)work; queued++; }
uint32_t notify_register_check(const char *n, int *t) { (void)n; *t = 0; asked++; return 0; }
uint32_t notify_set_state(int t, uint64_t s) { (void)t; (void)s; asked++; return 0; }
uint32_t notify_get_state(int t, uint64_t *s) { (void)t; *s = 0; asked++; return 0; }
uint32_t notify_post(const char *n) { (void)n; asked++; return 0; }
uint32_t notify_cancel(int t) { (void)t; asked++; return 0; }
int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) { name = argv[i]; threads = asked = queued = 0; frostline_uikit_mark_init();
        printf("%s threads %d asked %d queued %d\n", name, threads, asked, queued); }
    return 0;
}
"""


@unittest.skipUnless(OBSERVER.is_file() and shutil.which('cc'), 'needs the runtime sources and cc')
class BacklightLevel(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / 'notify.h').write_text(NOTIFY)
            (d / 'harness.c').write_text(HARNESS)
            subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(d), '-I', str(OBSERVER.parent),
                            '-o', str(d / 'h'), str(d / 'harness.c')], check=True, capture_output=True, text=True)
            ran = subprocess.run([str(d / 'h')], check=True, capture_output=True, text=True, timeout=20)
            instant = subprocess.run([str(d / 'h')], check=True, capture_output=True, text=True, timeout=20,
                                     env={**os.environ, 'FROSTLINE_INSTANT_NAVIGATION': '1'})
        cls.said = dict(line.split(' ', 1) for line in (ran.stdout + instant.stdout).splitlines())
        cls.logged = ran.stderr.splitlines()

    def test_the_app_lights_the_screen_and_uikit_hears_it(self) -> None:
        self.assertEqual(self.said['uikit-first'], '0 then 100 posts 1')
        self.assertEqual(self.logged[0], 'frostline-backlight level=100 was=0 status=0')   # the line a device check looks for

    def test_the_app_keeps_holding_it_with_one_registration(self) -> None:
        self.assertEqual(self.said['held'], '100 registrations 1')

    def test_a_second_app_changes_nothing_and_holds_it_too(self) -> None:
        self.assertEqual(self.said['second-app'], '100 posts 1 after-the-first-ended 100')

    def test_a_locked_device_is_dark_and_lit_again_after(self) -> None:
        self.assertEqual((self.said['locked'], self.said['unlocked']), ('0 posts 2', '100'))
        self.assertEqual(self.said['started-while-locked'], '0')

    def test_an_app_started_after_a_locked_one_ended_is_on_a_lit_screen(self) -> None:
        self.assertEqual((self.said['locked-app-ended'], self.said['relaunched']), ('0', '100'))

    def test_a_device_without_notifyd_goes_on(self) -> None:
        self.assertEqual(self.said['no-notifyd'], 'status 9 token -1')

    def test_instant_navigation_keeps_the_level_at_0_and_locks_nothing(self) -> None:
        self.assertEqual(self.said['instant'], '0 posts 0 locked 0')
        self.assertEqual((self.said['instant-locked'], self.said['instant-unlocked']), ('0 locked 1', '0 locked 0'))   # a lock is still a lock
        self.assertEqual(self.said['instant-relaunched'], '0')

    def test_only_the_option_turns_it_on_and_only_in_the_app(self) -> None:
        launch = (RUNTIME.parent / 'canon/stack/runner/launch.py').read_text()
        self.assertIn("flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_INSTANT_NAVIGATION=1'] if 'instantnav' in tokens else []", launch)
        self.assertEqual(launch.count('FROSTLINE_INSTANT_NAVIGATION'), 1)

    def test_the_parts_are_called(self) -> None:
        observer = OBSERVER.read_text()
        lock = observer[observer.index('static void lock_state('):]
        self.assertIn('fl_backlight_set(locked ? 0 : fl_backlight_on())', lock[:lock.index('\n}\n')])
        install = observer[observer.index('static void frostline_text_input_install(void)'):]
        app_only = install[install.index('    return;\n#endif\n'):]   # a hosted job's build returned above
        self.assertIn('    dispatch_async(dispatch_get_main_queue(), ^{ fl_backlight_app_started(); });', app_only)
        self.assertEqual(observer.count('fl_backlight_app_started('), 1)


@unittest.skipUnless(MARK.is_file() and shutil.which('cc'), 'needs the runtime sources and cc')
class SystemProcesses(unittest.TestCase):
    def test_the_library_in_every_process_starts_nothing_and_asks_notifyd_nothing(self) -> None:
        names = ['notifyd', 'launchd', 'lsd', 'cfprefsd', 'backboardd', 'SpringBoard', 'AnApp']
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            shutil.copytree(MARK.parent, d / 'linux-uikit-mark')
            # cfprefsd's own part needs blocks and has its own check below
            (d / 'linux-uikit-mark/cfprefs_flush.h').write_text('static void frostline_cfprefs_flush_init(void) {}\n')
            # and the parts for services alone Apple's headers: test_system_power.py, test_names_of_nobody.py, test_swift_deadline.py
            (d / 'linux-uikit-mark/system_power.h').write_text('static void frostline_power_init(void) {}\n')
            (d / 'linux-uikit-mark/names_of_nobody.h').write_text('static void frostline_names_init(void) {}\n')
            (d / 'linux-uikit-mark/service_pauses.h').write_text('static void frostline_service_pauses_init(void) {}\n')
            (d / 'linux-uikit-mark/first_extensions.h').write_text('static void frostline_first_extensions_init(void) {}\n')
            (d / 'linux-ui-observer').mkdir()
            for header in ('shared_slots.h', 'stub_slot.h', 'entry_patch.h'):
                shutil.copy(RUNTIME / 'linux-ui-observer' / header, d / 'linux-ui-observer')
            for path, text in {'notify.h': NOTIFY, 'mach-o/dyld.h': DYLD, 'mach-o/getsect.h': GETSECT, 'mach-o/loader.h': LOADER_H, 'libkern/OSCacheControl.h': FLUSH, 'dispatch/dispatch.h': DISPATCH,
                               'linux-ui-observer/fl_image_name.h': IMAGE_NAME, 'run.c': AS_A_PROCESS}.items():
                (d / path).parent.mkdir(exist_ok=True)
                (d / path).write_text(text)
            for header in (RUNTIME / 'app-runner').glob('backlight*.h'):
                (d / 'app-runner').mkdir(exist_ok=True)
                shutil.copy(header, d / 'app-runner')
            made = subprocess.run(['cc', '-D_GNU_SOURCE', '-w', '-I', str(d), '-o', str(d / 'h'), str(d / 'run.c')], check=False, capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            said = subprocess.run([str(d / 'h'), *names], check=True, capture_output=True, text=True, timeout=20).stdout
        self.assertEqual(said.splitlines(), [f'{name} threads 0 asked 0 queued 0' for name in names])

    def test_the_part_in_cfprefsd_never_asks_notifyd(self) -> None:
        self.assertNotRegex((MARK.parent / 'cfprefs_flush.h').read_text(), r'\bnotify_\w+\(')

    def test_only_the_apps_observer_knows_the_level(self) -> None:
        users = {str(p.relative_to(RUNTIME)) for p in RUNTIME.rglob('*') if p.suffix in ('.c', '.m', '.h', '.mm')
                 if re.search(r'backlight\.changed|backlight_level\.h|fl_backlight_', p.read_text(errors='replace'))}
        self.assertEqual(users, {'app-runner/backlight_level.h', 'app-runner/text_input.m'})


if __name__ == '__main__':
    unittest.main()
