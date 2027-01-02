"""What stands over the app and a picture at the screen's own resolution take turns (runtime/arm-display/system_overlay_turn.h, system_alert.m, genuine_ca_output.m).

A permission question that came while a phone drew its first full-size picture was up, answered taps and was in no picture any more. The rules are in one header of
plain C: this compiles them with a render server that loses a change when a picture is drawn before the change has reached it, which is what was measured, and plays
the two against each other; also with a server that answers only after the next picture, as in a recording that steps its frames. The second half holds the two
files to the rules. Host-only; nothing is launched.
Run: python3 -m unittest canon/stack/runner/tests/test_system_overlay_turn.py"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
TURN = RUNTIME / 'arm-display/system_overlay_turn.h'
ALERT = RUNTIME / 'arm-display/system_alert.m'
SHEET = RUNTIME / 'arm-display/system_sheet.h'
OUTPUT = RUNTIME / 'arm-genuine-ca/genuine_ca_output.m'

PROGRAM = r'''
#define _GNU_SOURCE
#include <linux/futex.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include "system_overlay_turn.h"
uint64_t cv_host_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000000000ull + t.tv_nsec; }
void cv_host_wait(const volatile void *w, uint32_t seen, long ms) { struct timespec t = {ms / 1000, ms % 1000 * 1000000}; syscall(SYS_futex, w, FUTEX_WAIT_PRIVATE, seen, &t, 0, 0); }
void cv_host_wake(const volatile void *w) { syscall(SYS_futex, w, FUTEX_WAKE_PRIVATE, 1 << 30, 0, 0, 0); }
static void nap(int ms) { usleep(ms * 1000); }
/* the server: a change that is on its way while a picture is drawn is lost; it has the others when it answers. Every step waits for the one before it, none for a time */
static pthread_mutex_t server = PTHREAD_MUTEX_INITIALIZER;
static int on_its_way, lost, shown, agains;
static _Atomic int began, drawn, returned; static const char *how;
static int is(const char *s) { return !strcmp(how, s); }
static int until(_Atomic int *what, int ms) { for (int i = 0; i < ms && !atomic_load(what); i++) nap(1); return atomic_load(what); }
static void sent(void) { pthread_mutex_lock(&server); on_its_way = 1; lost = 0; pthread_mutex_unlock(&server); }
static void fl_overlay_confirm(void) {
    if (is("change-first")) until(&began, 1000);        /* time enough for a picture that does not wait its turn */
    else if (is("stuck")) until(&drawn, 20000);         /* it answers after the next picture only */
    else if (is("alone")) until(&returned, 20000);      /* it answers when the one who waits has gone */
    pthread_mutex_lock(&server); if (on_its_way && !lost) shown = 1; on_its_way = 0; pthread_mutex_unlock(&server);
}
static int change(long ms) { fl_overlay_change_begins(); sent(); return fl_overlay_change_ends(ms); }
static void fl_overlay_again(void) { agains++; change(20000); }
static void *picture(void *unused) {
    (void)unused;
    if (!is("picture-first")) for (int go = 0; !go; nap(1)) { pthread_mutex_lock(&server); go = on_its_way; pthread_mutex_unlock(&server); }
    fl_overlay_picture(1);
    pthread_mutex_lock(&server); if (on_its_way) lost = 1; pthread_mutex_unlock(&server);
    atomic_store(&began, 1); nap(100);
    pthread_mutex_lock(&server); if (on_its_way) lost = 1; pthread_mutex_unlock(&server);
    atomic_store(&drawn, 1); fl_overlay_picture(0); return NULL;
}
int main(int argc, char **argv) {
    (void)argc; alarm(25); how = argv[1]; pthread_t t;
    if (!is("alone")) pthread_create(&t, NULL, picture, NULL);
    if (is("picture-first")) until(&began, 20000);
    int has = change(is("stuck") || is("alone") ? 50 : 20000); atomic_store(&returned, 1);
    if (!is("alone")) pthread_join(t, NULL);
    for (int i = 0, there = 0; i < 2000 && !there; i++) { nap(1); pthread_mutex_lock(&server); there = shown; pthread_mutex_unlock(&server); }
    nap(50); pthread_mutex_lock(&server); printf("has=%d shown=%d agains=%d\n", has, shown, agains); return 0;
}
'''


def play(how, turn=None):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'system_overlay_turn.h').write_text(turn or TURN.read_text())
        (Path(d) / 'a.c').write_text(PROGRAM)
        subprocess.run(['cc', '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', '-pthread', '-o', d + '/a', d + '/a.c'], check=True)
        r = subprocess.run([d + '/a', how], capture_output=True, text=True, timeout=60)
        return r.stdout.strip() or 'ended by signal %d' % -r.returncode


class TheTurns(unittest.TestCase):
    def test_a_picture_waits_until_the_change_has_arrived(self):
        self.assertEqual(play('change-first'), 'has=1 shown=1 agains=0')

    def test_a_change_waits_for_the_picture_that_is_being_drawn(self):
        self.assertEqual(play('picture-first'), 'has=1 shown=1 agains=0')

    def test_a_server_that_answers_only_after_the_next_picture_stops_nobody_and_the_change_comes_later(self):
        self.assertEqual(play('stuck'), 'has=0 shown=1 agains=1')

    def test_a_late_answer_without_a_picture_sends_nothing_again(self):
        self.assertEqual(play('alone'), 'has=0 shown=1 agains=0')

    def test_each_half_is_needed(self):
        rules = TURN.read_text()
        for cut, how in (('pthread_mutex_lock(&fl_overlay_turn); fl_overlay_pictures++;', 'change-first'), ('if (went) fl_overlay_again();', 'stuck')):
            self.assertEqual(rules.count(cut), 1, cut)
        unlocked = rules.replace('{ pthread_mutex_lock(&fl_overlay_turn); fl_overlay_pictures++; } else pthread_mutex_unlock(&fl_overlay_turn);', '{ fl_overlay_pictures++; }')
        self.assertNotEqual(unlocked, rules)
        self.assertIn('shown=0', play('change-first', unlocked))
        self.assertIn('shown=0', play('stuck', rules.replace('if (went) fl_overlay_again();', '(void)went;')))


class TheFiles(unittest.TestCase):
    def test_every_change_of_the_overlay_takes_its_turn(self):
        alert, sheet = ALERT.read_text(), SHEET.read_text()
        self.assertNotIn('[CATransaction begin]', sheet)
        for name in ('sa_draw', 'sa_overlay_show', 'sa_hide', 'sa_banner_hide', 'sa_stand_again'):
            body = re.search(r'^static void %s\([^;{]*\) \{.*?^\}' % name, alert, re.M | re.S).group(0)
            self.assertNotIn('[CATransaction begin]', body, name)
            self.assertEqual(body.count('sa_change();'), body.count('sa_changed();'), name)
            self.assertGreater(body.count('sa_change();'), 0, name)
        self.assertEqual(sheet.count('sa_change();'), sheet.count('sa_changed();'))

    def test_the_full_size_picture_takes_its_turn(self):
        body = re.search(r'^- \(BOOL\)renderNative:.*?^\}', OUTPUT.read_text(), re.M | re.S).group(0)
        self.assertRegex(body, r'cv_system_overlay_hold\(1\);\n[^\n]*cvbl_hold,1\)[^\n]*\n\s*BOOL ok=_renderDisplayLayer\([^\n]*\n[^\n]*cvbl_hold,0\)[^\n]*\n\s*cv_system_overlay_hold\(0\);')


if __name__ == '__main__':
    unittest.main()
