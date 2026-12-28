"""A tap that fits into one picture of a slow app is down for one picture (runtime/app-runner/touch_beat.h).

MEASURED on a phone with an app of our own that reads the finger once a picture, under Apple's test, without and with the mend (the rows are
in the commit). Objective-C does not run here, so this holds each step by its text. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_touch_beat"""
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

    def test_after_a_landing_that_the_app_reads_another_queue_stands_in(self) -> None:
        self.in_order(body('static void tb_send(id self, SEL _cmd, UIEvent *event) {'), 'tb.send(self, _cmd, event);', 'if (tb.stand_in',
                      'touch.phase == UITouchPhaseBegan && tb_read_by_app(touch)', 'landed ? tb_environment() : nil;', 'tb_stand_in(queue);')
        self.in_order(body('static void tb_stand_in(NSMutableArray *queue) {'), 'queue.reverseObjectEnumerator.allObjects) [tb.stand_in insertObject:event atIndex:0];',
                      '[queue removeAllObjects];', 'tb_set_queue(tb.stand_in);', 'tb.beaten = NO;', 'kCFRunLoopBeforeWaiting, true, LONG_MAX, tb_rest', 'displayLinkWithTarget:')

    def test_it_hands_on_what_comes_up_to_the_first_lift(self) -> None:
        queue = body('@implementation FLBeatQueue')
        self.assertIn('- (NSUInteger)count { return _open.count; }', queue)
        self.in_order(queue, 'if (place == 0 && (_waiting.count || tb_lifts(event))) [_waiting insertObject:event atIndex:0];', 'else [_open insertObject:event atIndex:place];')
        self.assertIn('(tb.integer(one, TB_MASK) & TB_MASK_TOUCH) && !tb.integer(one, TB_TOUCH)) return YES;', body('static BOOL tb_lifts(id waiting) {'))

    def test_uikits_own_queue_comes_back_after_a_picture_and_in_order(self) -> None:
        """The newest first: what waited is newer than what was handed on."""
        self.assertIn('if (tb.beaten || CACurrentMediaTime() - tb.since >= 0.1) tb_over();', body('static void tb_rest('))
        self.in_order(body('static void tb_over(void) {'), 'CFRunLoopObserverInvalidate(tb.rest);',
                      '[tb.own addObjectsFromArray:tb.stand_in.waiting];', '[tb.own addObjectsFromArray:tb.stand_in.open];', 'tb_set_queue(tb.own);', 'tb.stand_in = nil;',
                      '@"eventFetcherDidReceiveEvents:"')
        self.in_order(body('+ (void)beat:(CADisplayLink *)link {'), 'if (tb.stand_in) {', 'if (link.timestamp <= tb.since) return;', 'tb.beaten = YES;', '[link invalidate];', 'tb.link = nil;')

    def test_an_app_whose_run_loop_never_rests_has_its_lift_too(self) -> None:
        """A port that turns the run loop by itself with a limit of 0 (MEASURED without this step: the lift 347 to 533 ms after the landing in
        5 of 6 taps, 70 to 105 as UIKit has it): the second beat ends the wait."""
        self.in_order(body('+ (void)beat:(CADisplayLink *)link {'), 'if (link.timestamp <= tb.since) return;', 'if (tb.beaten) tb_over();', 'else tb.beaten = YES;')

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
