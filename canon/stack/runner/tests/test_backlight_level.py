"""The device's screen is on: notifyd holds the backlight level (runtime/linux-uikit-mark/backlight.h, runtime/app-runner/backlight_level.h).

UIKit reads the state of com.apple.backboardd.backlight.changed and takes 0 for a screen that is off: it then ends its own animations at
once, and a push, a pop and the zoom transition are one frame. Nobody set that state before. The two headers are compiled as they are,
against a notifyd of a few lines that keeps notifyd's one hard rule: a state lives as long as somebody is registered for its name, and an
unknown name answers 0 without an error. Each case starts processes, ends them and reads what an app would read.
No Apple frameworks or Darling: that UIKit slides at this level is a device check. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_backlight_level"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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
static int me = 1, up = 1, registered;
static int at(const char *name) { for (int i = 0; i < 8; i++) if (!strcmp(row[i].name, name)) return i; return -1; }
static void sweep(void) {   /* a state goes with the last registration of its name */
    for (int i = 0; i < 8; i++) { int held = 0;
        for (int t = 0; t < registered; t++) held |= reg[t].name && !strcmp(reg[t].name, row[i].name);
        if (!held) memset(&row[i], 0, sizeof(row[i])); } }
uint32_t notify_register_check(const char *name, int *token) {
    if (!up) return 9;   /* no notifyd: server not found */
    if (at(name) < 0) { int i = at(""); strcpy(row[i].name, name); }
    reg[registered].name = row[at(name)].name; reg[registered].process = me; *token = registered++; return 0; }
uint32_t notify_set_state(int token, uint64_t state) { row[at(reg[token].name)].state = state; return 0; }
uint32_t notify_get_state(int token, uint64_t *state) { *state = row[at(reg[token].name)].state; return 0; }
uint32_t notify_post(const char *name) { if (!up) return 9; if (at(name) >= 0) row[at(name)].posts++; return 0; }
uint32_t notify_cancel(int token) { reg[token].name = NULL; sweep(); return 0; }
static void ends(int process) { for (int t = 0; t < registered; t++) if (reg[t].process == process) reg[t].name = NULL; sweep(); }

#include <pthread.h>
static const char *progname = "notifyd";
static const char *fake_progname(void) { return progname; }
static int fake_create(pthread_t *t, const void *a, void *(*f)(void *), void *u) { (void)t; (void)a; f(u); return 0; }
#define getprogname fake_progname
#define pthread_create fake_create
#define pthread_detach(t) (void)(t)
#include "backlight.h"

static int level(void) { int token; uint64_t state = 0; if (notify_register_check(FL_BACKLIGHT_NAME, &token)) return -1;
    notify_get_state(token, &state); notify_cancel(token); return (int)state; }
static int posts(void) { int i = at(FL_BACKLIGHT_NAME); return i < 0 ? 0 : row[i].posts; }
static void blanked(int *token, int on) { if (*token < 0) notify_register_check(FL_BLANKED_NAME, token); notify_set_state(*token, on); }
enum { NOTIFYD = 1, APP = 2, NEXT = 3 };

int main(int argc, char **argv) {
    (void)argv;
    if (argc > 1) {   /* a new notifyd: an app of the device is registered for the name already, and nobody set a state */
        int early; uint64_t state = 9;
        me = APP; notify_register_check(FL_BACKLIGHT_NAME, &early); notify_get_state(early, &state); printf("early %d", (int)state);
        me = NOTIFYD; frostline_backlight_init(); notify_get_state(early, &state); printf(" then %d posts %d\n", (int)state, posts());
        return 0;
    }
    progname = "lsd"; frostline_backlight_init(); printf("other-daemon %d\n", level());
    progname = "notifyd"; frostline_backlight_init(); printf("notifyd %d posts %d\n", level(), posts());
    me = APP; int light = -1, dark = -1; printf("app %d\n", level()); ends(APP); printf("app-ended %d\n", level());
    fl_backlight_app_started(); printf("started-lit posts %d\n", posts());
    fl_backlight_set(&light, 0); blanked(&dark, 1); printf("locked %d posts %d\n", level(), posts());
    me = NEXT; fl_backlight_app_started(); printf("second-process-while-locked %d\n", level());
    me = APP; fl_backlight_set(&light, FL_BACKLIGHT_ON); blanked(&dark, 0); printf("unlocked %d\n", level());
    fl_backlight_set(&light, 0); blanked(&dark, 1); ends(APP); printf("locked-app-ended %d\n", level());
    me = NEXT; fl_backlight_app_started(); printf("relaunched %d\n", level());
    up = 0; int none = -1; fl_backlight_app_started();
    printf("no-notifyd status %u token %d\n", (unsigned)fl_backlight_set(&none, 100), none);
    return 0;
}
'''


@unittest.skipUnless(MARK.is_file() and shutil.which('cc'), 'needs the runtime sources and cc')
class BacklightLevel(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / 'notify.h').write_text(NOTIFY)
            (d / 'harness.c').write_text(HARNESS)
            subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(d), '-I', str(MARK.parent),
                            '-o', str(d / 'h'), str(d / 'harness.c')], check=True, capture_output=True, text=True)
            out = ''.join(subprocess.run([str(d / 'h'), *more], check=True, capture_output=True, text=True, timeout=20).stdout
                          for more in ([], ['new-notifyd']))
        cls.said = dict(line.split(' ', 1) for line in out.splitlines())

    def test_only_notifyd_sets_the_level_and_every_app_reads_it(self) -> None:
        self.assertEqual(self.said['other-daemon'], '0')   # what every app read before
        self.assertEqual(self.said['notifyd'], '100 posts 1')
        self.assertEqual((self.said['app'], self.said['app-ended']), ('100', '100'))

    def test_a_process_that_asked_before_notifyd_set_it_hears_the_change(self) -> None:
        self.assertEqual(self.said['early'], '0 then 100 posts 1')   # also a notifyd that starts again

    def test_a_locked_device_is_dark_and_lit_again_after(self) -> None:
        self.assertEqual((self.said['locked'], self.said['unlocked']), ('0 posts 2', '100'))
        self.assertEqual(self.said['second-process-while-locked'], '0')

    def test_an_app_started_after_a_locked_one_ended_is_on_a_lit_screen(self) -> None:
        self.assertEqual((self.said['locked-app-ended'], self.said['relaunched']), ('0', '100'))
        self.assertEqual(self.said['started-lit'], 'posts 1')   # an ordinary start changes nothing

    def test_a_device_without_notifyd_goes_on(self) -> None:
        self.assertEqual(self.said['no-notifyd'], 'status 9 token -1')

    def test_the_parts_are_called(self) -> None:
        mark, observer = MARK.read_text(), OBSERVER.read_text()
        start = mark[mark.index('__attribute__((constructor))'):]
        self.assertIn('frostline_backlight_init();', start)
        lock = observer[observer.index('static void lock_state('):]
        self.assertIn('fl_backlight_set(&light, locked ? 0 : FL_BACKLIGHT_ON)', lock[:lock.index('\n}\n')])
        install = observer[observer.index('static void frostline_text_input_install(void)'):]
        self.assertIn('fl_backlight_app_started();', install)


if __name__ == '__main__':
    unittest.main()
