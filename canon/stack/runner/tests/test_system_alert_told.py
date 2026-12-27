"""What an app is told while a question of the system stands in front of it (runtime/arm-display/system_alert_turn.h, system_alert.m, host_scene.m).

On Apple's simulator an app that asks for a permission in its own start becomes active first, and hears that it stops being so when the question comes. Under a UI
test the question came first here and the app heard neither, so an app that hides its page at that word did not hide it. The rules are in one header of plain C:
this compiles them and plays the order of a start through; the second half holds the two files to asking the rules. Host-only; nothing is launched.
The same on a phone, by hand: tests/told-probe.
Run: python3 -m unittest canon/stack/runner/tests/test_system_alert_told.py"""
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
sys.path.insert(0, str(HERE))
from test_apps_first_teardown import run_c   # noqa: E402

TURN = RUNTIME / 'arm-display/system_alert_turn.h'
ALERT = RUNTIME / 'arm-display/system_alert.m'
SCENE = RUNTIME / 'arm-frontboard-provider/host_scene.m'
DISPLAY = RUNTIME / 'arm-display/display.c'

# One scene and one glass. A scene hears "active" when no reason is left and "resign" when the first one comes back.
PROGRAM = r'''
#include <stdio.h>
#include <string.h>
@TURN@
static unsigned long long reasons; static int active, stands, starts; static unsigned long waiting;
static void scene(unsigned long long now) {
    reasons = now;
    if ((now == 0) != active) { active = now == 0; printf("%s ", active ? "active" : "resign"); }
}
static void show(void) { waiting -= waiting > 0; stands = 1; printf("question "); if (!starts) scene(reasons | FL_REASON_QUESTION); else reasons |= FL_REASON_QUESTION; }
static void ask(void) { if (fl_question_waits(stands, 0, waiting, starts)) waiting++; else show(); }
static void begin(void) { starts = 1; active = 0; reasons = fl_reasons_at_start(stands); }
static void started(void) { starts = 0; scene(fl_reasons_when_started(reasons, stands)); if (waiting && !stands) show(); }
static void answer(void) { stands = 0; printf("answer "); if (waiting) show(); else if (!starts) scene(reasons & ~FL_REASON_QUESTION); }
int main(int argc, char **argv) {
    (void)argc;
    for (const char *w = argv[1]; *w; w++) switch (*w) {
        case 'b': begin(); break; case 'a': ask(); break; case 's': started(); break; case 'A': answer(); break;
        case 'u': printf("%d ", fl_question_waits(stands, 1, waiting, starts)); break; }
    return 0;
}
'''


def said(order, rules=None):
    return run_c(PROGRAM.replace('@TURN@', rules or TURN.read_text()), order).split()


class TheOrder(unittest.TestCase):
    def test_asked_in_its_own_start(self):
        self.assertEqual(said('basA'), ['active', 'question', 'resign', 'answer', 'active'])

    def test_asked_while_it_is_active(self):
        self.assertEqual(said('bsaA'), ['active', 'question', 'resign', 'answer', 'active'])

    def test_two_questions_keep_their_order_and_the_app_hears_one_word(self):
        self.assertEqual(said('baasAA'), ['active', 'question', 'resign', 'answer', 'question', 'answer', 'active'])

    def test_a_start_under_a_question_hears_nothing_until_the_answer(self):
        self.assertEqual(said('bsabsA'), ['active', 'question', 'resign', 'answer', 'active'])

    def test_a_question_answered_in_the_middle_of_a_start_leaves_nothing_behind(self):
        self.assertEqual(said('bsabAs'), ['active', 'question', 'resign', 'answer', 'active'])

    def test_a_change_of_the_question_that_stands_does_not_wait(self):
        self.assertEqual(said('bsau')[-1], '0')

    def test_shown_at_once_the_app_would_hear_neither(self):
        rules = TURN.read_text()
        self.assertIn('waiting || app_starts', rules)
        self.assertEqual(said('basA', rules.replace('waiting || app_starts', 'waiting')), ['question', 'answer', 'active'])


def body(text, start, end='\n}\n'):
    at = text.index(start)
    return text[at:text.index(end, at)]


class WhoAsksTheRules(unittest.TestCase):
    def setUp(self):
        self.alert, self.scene, self.display = ALERT.read_text(), SCENE.read_text(), DISPLAY.read_text()

    def test_a_request_asks_whether_the_app_is_being_started(self):
        handle = body(self.alert, 'static void sa_handle(')
        self.assertRegex(handle, r'fl_question_waits\(stands, update && token == sa_cur\.token, sa_pending\.count, sa_app_starts\(\)\)')
        self.assertLess(handle.index('fl_question_waits('), handle.index('sa_show_locked('))
        self.assertIn('"linux_display_scene_starting"', body(self.alert, 'static BOOL sa_app_starts('))
        self.assertIn('cv_provider_bridge_starting(front)', body(self.display, 'int linux_display_scene_starting('))

    def test_what_waits_comes_when_the_app_was_told_and_in_any_case(self):
        told = body(self.scene, '- (void)launchTold {')
        self.assertIn('"cv_system_alert_start_over"', told)
        activate = body(self.scene, '- (void)launchActivate:(NSString *)why {')
        self.assertEqual(activate.count('[self launchTold];return;'), 1)   # refused: nothing will be told
        answered = body(activate, 'updateWithSettingsDiff:diff transitionContext:nil completion:^', '\n    }];')
        self.assertIn('[owner launchTold];', answered)   # sent is not told: a question right behind it, and UIKit makes one word of both
        self.assertEqual(activate.count('launchTold]'), 2)
        self.assertIn('FL_QUESTION_HOLD_S', body(self.alert, 'static void sa_hold_locked('))
        hold, fallback = (float(re.search(r'#define %s (\S+)' % name, text).group(1)) for name, text in
                          (('FL_QUESTION_HOLD_S', TURN.read_text()), ('CV_LAUNCH_ACTIVATE_FALLBACK_S', self.scene)))
        self.assertEqual(hold, fallback)

    def test_the_answer_goes_out_before_the_app_is_active_again(self):
        answer = body(self.alert, 'static void sa_answer_locked(')
        self.assertLess(answer.index('sa_reply_locked('), answer.index('sa_hide()'))
        hide = body(self.alert, 'static void sa_hide(void) {')
        self.assertIn('sa_app_active_again()', hide)
        self.assertNotIn('sa_scene_deactivation(0)', hide)
        again = body(self.alert, 'static void sa_app_active_again(')
        self.assertIn('FL_QUESTION_LEAVES_S', again)
        self.assertIn('if (serial == sa_serial) sa_scene_deactivation(0)', again)   # not when another question stands by then

    def test_a_scene_is_made_and_started_by_the_rules(self):
        self.assertIn('setDeactivationReasons:fl_reasons_at_start(questionStands())', self.scene)
        self.assertIn('fl_reasons_when_started([settings deactivationReasons],questionStands())', body(self.scene, '- (void)launchActivate:(NSString *)why {'))


if __name__ == '__main__':
    unittest.main()
