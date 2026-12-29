"""A finger is down for an app as long as it was on the glass, and for one picture of an app that reads it (runtime/app-runner/touch_beat.h).

MEASURED on a phone with an app of our own that reads the finger once a picture, under Apple's test, without and with the mend (the rows are
in the commit). Objective-C does not run here, so this holds each step by its text. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_touch_beat"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime/app-runner'


def body(head: str, source: str = 'touch_beat.h') -> str:
    return ' '.join((RUNTIME / source).read_text().split(head)[1].split('\n}\n')[0].split())


@unittest.skipUnless((RUNTIME / 'text_input.m').is_file(), 'needs the runtime sources')
class TouchBeat(unittest.TestCase):
    def in_order(self, where: str, *steps: str) -> None:
        places = [where.index(s) for s in steps]
        self.assertEqual(places, sorted(places))

    def test_after_a_landing_another_queue_stands_in(self) -> None:
        self.in_order(body('static void tb_send(id self, SEL _cmd, UIEvent *event) {'), 'tb.send(self, _cmd, event);', 'if (touch.phase != UITouchPhaseBegan) continue;',
                      'glass = MAX(glass, touch.timestamp);', 'if (!landed) return;', 'if (tb.stand_in) { tb_landed(glass, by_app || tb.by_app); return; }', 'if (queue) tb_stand_in(queue, glass, by_app);')
        self.in_order(body('static void tb_stand_in(NSMutableArray *queue, CFTimeInterval glass, BOOL by_app) {'), 'tb_landed(glass, by_app);',
                      'queue.reverseObjectEnumerator.allObjects) [tb.stand_in insertObject:event atIndex:0];', '[queue removeAllObjects];', 'tb_set_queue(tb.stand_in);', 'kCFRunLoopBeforeWaiting, true, LONG_MAX, tb_rest')

    def test_a_lift_waits_until_the_finger_was_down_for_as_long_as_on_the_glass(self) -> None:
        """MEASURED without this: 34 of 150 taps on a switch did nothing with 8 busy processes on 8 processors. A press counts for a switch
        from 10 ms on, by a timer that starts when the app has the landing."""
        self.in_order(body('static void tb_landed(CFTimeInterval glass, BOOL by_app) {'), 'tb.since = CACurrentMediaTime();', 'tb.landed = tb_touched(glass, tb.since);', 'tb_set_timer();')
        self.in_order(body('- (void)insertObject:(id)event atIndex:(NSUInteger)place {'), 'place == 0 && !_waiting.count && tb_lifts(event);', 'tb.lifted = tb_time(event);', 'tb.arrived = CACurrentMediaTime();',
                      'unheard = unheard || tb_lands(one);', 'if (unheard || !tb_had_it()) tb_set_timer(); else lift = NO;', 'if (lift) tb_link();', 'if (lift || (place == 0 && _waiting.count)) [_waiting insertObject:event atIndex:0];',
                      'else [_open insertObject:event atIndex:place];')
        self.assertIn('(tb.integer(one, TB_MASK) & TB_MASK_TOUCH) && !tb.integer(one, TB_TOUCH)) return YES;', body('static BOOL tb_lifts(id waiting) {'))
        self.assertIn('(tb.integer(one, TB_MASK) & TB_MASK_TOUCH) && tb.integer(one, TB_TOUCH)) return YES;', body('static BOOL tb_lands(id waiting) {'))

    def test_no_stamp_makes_a_lift_wait_for_long(self) -> None:
        """The rule itself, compiled: a lift waits for as long as the landing was late and no longer, and for nothing when a stamp is of another
        clock, ahead of the app's or behind it. The app has the landing at 100 s; each row: its stamp, the lift's stamp, when the lift came, and
        for how long it is held from then on."""
        compiler = shutil.which('cc') or shutil.which('clang')
        if not compiler:
            self.skipTest('no C compiler')
        source = (RUNTIME / 'touch_beat.h').read_text()
        rule = source[source.index('#define TB_FRAME'):source.index('static CFTimeInterval tb_due(void)')]
        day = 86400.0
        rows = [
            ('heard late, a tap of 40 ms', 99.94, 99.98, 100.001, 0.0223),
            ('heard late, a press of 540 ms', 99.5, 100.04, 100.045, 0.4783),
            ('landing and lift found together', 99.0, 99.04, 99.05, 0.0233),
            ('not late', 100.0, 100.04, 100.041, 0),
            ('the lift by a clock ahead', 99.94, 100 + day, 100.02, 0.06),
            ('the lift by a clock ahead, the landing as late as can be', 98.0, 100 + day, 100.02, 2.0),
            ('the lift by a clock behind', 99.94, 100 - day, 100.02, 0),
            ('the landing by a clock ahead', 100 + day, 100.04, 100.041, 0),
            ('the landing by a clock behind', 100 - day, 100.04, 100.041, 0),
            ('the landing by a clock 5 s behind', 95.0, 100.04, 100.041, 0),
            ('both by a clock behind', 100 - day, 100.04 - day, 100.041, 0),
            ('both by a clock ahead', 100 + day, 100.04 + day, 100.041, 0),
        ]
        calls = ''.join('printf("%%.6f\\n", tb_due_at(tb_touched(%r, 100), 100, %r, %r));' % row[1:4] for row in rows)
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder, 'rule.c')
            program.write_text('#include <math.h>\n#include <stdio.h>\n' + rule + 'int main(void) { ' + calls + ' return 0; }\n')
            subprocess.run([compiler, '-o', folder + '/rule', str(program), '-lm'], check=True, capture_output=True)
            dues = [float(w) for w in subprocess.run([folder + '/rule'], check=True, capture_output=True, text=True).stdout.split()]
        for (what, _landed, _lifted, arrived, held), due in zip(rows, dues, strict=True):
            with self.subTest(what):
                self.assertAlmostEqual(max(0, due - max(arrived, 100)), held, places=4)

    def test_the_apps_own_timers_ring_before_the_lift(self) -> None:
        """The clock alone does not say so: a thread that was busy for long finds its timer and the lift waiting together. The run loop rings its
        timers in the order of their times, so when ours has rung, the gesture's has."""
        self.assertIn('return tb.moves || (tb.rung && CACurrentMediaTime() >= tb_due() && (!tb.by_app || tb.beaten));', ' '.join((RUNTIME / 'touch_beat.h').read_text().split()))
        self.in_order(body('static void tb_set_timer(void) {'), 'tb.rung = NO;', 'CFRunLoopTimerSetNextFireDate(tb.timer,', 'tb_due() - CACurrentMediaTime()')
        self.assertIn('else tb.rung = YES;', body('static void tb_ring(CFRunLoopTimerRef timer, void *info) {'))

    def test_a_swipe_waits_for_nothing(self) -> None:
        self.assertIn('hypot(at.x - tb.from.x, at.y - tb.from.y) > TB_SLOP) tb.moves = YES;', body('static void tb_send(id self, SEL _cmd, UIEvent *event) {'))

    def test_uikits_own_queue_comes_back_in_order(self) -> None:
        """The newest first: what waited is newer than what was handed on."""
        rest = body('static void tb_rest(')
        self.in_order(rest, 'if (CACurrentMediaTime() - tb.since >= 0.1) tb.beaten = YES;', 'if (!tb_had_it()) return;', 'tb.since - tb.landed <= TB_FRAME) tb_over();')
        self.in_order(body('static void tb_over(void) {'), 'CFRunLoopObserverInvalidate(tb.rest);', 'CFRunLoopTimerInvalidate(tb.timer);',
                      '[tb.own addObjectsFromArray:tb.stand_in.waiting];', '[tb.own addObjectsFromArray:tb.stand_in.open];', 'tb_set_queue(tb.own);', 'tb.stand_in = nil;',
                      '@"eventFetcherDidReceiveEvents:"')
        self.in_order(body('+ (void)beat:(CADisplayLink *)link {'), 'if (tb.stand_in) {', 'if (link.timestamp <= tb.since) return;', 'tb.beaten = YES;', '[link invalidate];', 'tb.link = nil;')

    def test_an_app_whose_run_loop_never_rests_has_its_lift_too(self) -> None:
        """A port that turns the run loop by itself with a limit of 0 (MEASURED without this step: the lift 347 to 533 ms after the landing in
        5 of 6 taps, 70 to 105 as UIKit has it): the second beat, or the second ring, ends the wait."""
        self.in_order(body('+ (void)beat:(CADisplayLink *)link {'), 'if (link.timestamp <= tb.since) return;', 'if (tb.beaten && tb_had_it()) tb_over();', 'else tb.beaten = YES;')
        self.assertIn('if (tb.rung && tb_had_it() && tb.stand_in.waiting.count) tb_over();', body('static void tb_ring(CFRunLoopTimerRef timer, void *info) {'))

    def test_gestures_and_controls_of_uikit_are_left_alone(self) -> None:
        reads = body('static BOOL tb_read_by_app(UITouch *touch) {')
        self.in_order(reads, 'if ([view isKindOfClass:UIControl.class]) return NO;', 'if ([one.view isKindOfClass:UIWindow.class]) continue;',
                      'if ([one isKindOfClass:UILongPressGestureRecognizer.class]) return NO;', 'if (!gestures) return YES;')

    def test_an_engine_may_have_gestures_beside_it(self) -> None:
        """Its view takes the touches itself, and draws itself."""
        reads = body('static BOOL tb_read_by_app(UITouch *touch) {').split('if (!gestures) return YES;')[1]
        self.in_order(reads, '== class_getMethodImplementation(UIView.class, began)) return NO;', 'tb_engine_layer(hit.layer);', 'hit.layer.sublayers)', 'return engine;')

    def test_every_app_has_it_and_it_can_be_turned_off(self) -> None:
        install = body('static void frostline_text_input_install(void) {', 'text_input.m')
        self.assertLess(install.index('tb_start();'), install.index('#if FROSTLINE_HOSTED_TREE'))
        self.in_order(body('static void tb_start(void) {'), 'getenv("FROSTLINE_TOUCH_BEAT");', 'if (asked && !strcmp(asked, "0")) return;', 'method_setImplementation(send, (IMP)tb_send);')


if __name__ == '__main__':
    unittest.main()
