"""What a UI test is told about an app (runtime/app-runner/ax_test_answers.h): a tab keeps its name, and what lies under another process's
page cannot be tapped.

Both were MEASURED on a phone with an app of our own under Apple's test, without and with the mend (the rows are in the commit). Objective-C
does not run here, so this holds each step by its text. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_test_answers"""
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime/app-runner'


def text(name: str) -> str:
    return ' '.join((RUNTIME / name).read_text().split())


def body(source: str, head: str) -> str:
    """The function that begins with `head`, up to the next function's end of its own line (the sources have one blank line between them)."""
    raw = (RUNTIME / source).read_text().split(head)[1]
    return ' '.join(raw.split('\n}\n')[0].split())


@unittest.skipUnless((RUNTIME / 'text_input.m').is_file(), 'needs the runtime sources')
class TestAnswers(unittest.TestCase):
    H = 'ax_test_answers.h'

    def in_order(self, where: str, *steps: str) -> None:
        places = [where.index(s) for s in steps]
        self.assertEqual(places, sorted(places))

    def test_a_tab_that_gets_its_name_asks_for_another_pass(self) -> None:
        self.in_order(body(self.H, 'static void at_tab_named(id self, SEL _cmd, NSString *name) {'), 'at_name_set(self, _cmd, name);',
                      'if (!name.length) return;', '@"UIAccessibilityInformationLoader"', '@"setNeedsLoadAccessibilityInformation"', '(one, again);')

    def test_an_answer_under_another_process_is_that_process(self) -> None:
        finds = body(self.H, 'static id at_window_finds_shown(UIWindow *self, SEL _cmd, CGPoint point, id event) {')
        self.in_order(finds, 'id found = at_window_finds(self, _cmd, point, event);', 'if (!found || !at_asked_for_point) return found;',
                      '*host = view.window == self ? at_host_over(view, self, point) : nil; if (!host) return found;',
                      'at_context_at(self, point);', 'return host;')
        # the display gives the point to the app's own window: the other process draws nothing there, so the app's answer stands
        self.assertIn('context == ((unsigned (*)(id, SEL))objc_msgSend)(self, own))) return found;', finds)
        # only what is drawn in front counts, and only what is shown
        self.assertIn('if (theirs < mine || (theirs == mine && behind)) continue;', body(self.H, 'static UIView *at_host_over('))
        self.assertIn('view.hidden || view.alpha <= 0.01) return nil;', body(self.H, 'static UIView *at_host_in('))

    def test_a_touch_is_not_changed(self) -> None:
        """Only a question for a point where something can be tapped sees it: the window's search is Apple's for everybody else."""
        point = body(self.H, 'static CGPoint at_visible_point_shown(id self, SEL _cmd, BOOL any, BOOL every) {')
        self.in_order(point, 'BOOL before = at_asked_for_point;', 'at_asked_for_point = YES;', 'at_visible_point(self, _cmd, any, every);', 'at_asked_for_point = before;')
        self.assertEqual(text(self.H).count('at_asked_for_point = YES;'), 1)

    def test_only_the_app_under_a_test_has_it(self) -> None:
        source = (RUNTIME / 'text_input.m').read_text()
        install = source.split('static void frostline_text_input_install(void) {')[1].split('\n}\n')[0]
        hosted = install.split('#if FROSTLINE_HOSTED_TREE')[1].split('#endif')[0]
        self.assertIn('at_start();', hosted)
        self.assertEqual(source.count('at_start();'), 1)
        self.assertIn('#if FROSTLINE_HOSTED_TREE\n#include "ax_test_answers.h"\n#endif', source)

    def test_it_can_be_turned_off(self) -> None:
        self.in_order(body(self.H, 'static void at_start(void) {'), 'getenv("FROSTLINE_AX_TEST_ANSWERS");', 'if (asked && !strcmp(asked, "0")) return;',
                      '_dyld_register_func_for_add_image(at_image_added);')


if __name__ == '__main__':
    unittest.main()
