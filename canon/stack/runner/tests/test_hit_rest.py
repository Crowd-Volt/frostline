"""The observer's word on whether a tap's target stands still (verb hitnodes, hit_at_rest in text_input.m). Its Objective-C cannot run
on the host; the host's half is tested in canon/go (hits_linux_test.go, tap_label_test.go). Pinned here is what the two halves agree on.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_hit_rest"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = (ROOT / 'runtime/app-runner/text_input.m').read_text()
HOST = (ROOT / 'canon/go/adapters/hostfacts/observer_linux.go').read_text()


class HitRest(unittest.TestCase):
    def test_rest_is_a_json_boolean(self):
        """@(rest == 1) is a number in Objective-C; the core reads a boolean, drops the node's whole answer, and every tap goes
        back to watching pixels without a word."""
        written = re.findall(r'node\[@"rest"\] = ([^;]*);', SRC)
        self.assertEqual(written, ['rest == 1 ? @YES : @NO'])

    def test_the_host_reads_the_names_the_observer_answers_with(self):
        answered = re.search(r'for \(NSString \*k in @\[([^]]*)\]\) if \(node\[k\]\) h\[k\] = node\[k\];', SRC)
        self.assertIsNotNone(answered)
        names = set(re.findall(r'@"(\w+)"', answered.group(1)))
        read = set(re.findall(r'`json:"(\w+)"`', HOST[HOST.index('func decodeHits('):HOST.index('func (o observer) Activity(')]))
        self.assertLessEqual({'hit', 'hit_by', 'hit_by_cls', 'rest', 'held_ms', 'off'}, names & read)

    def test_an_app_that_draws_its_own_screen_is_not_asked(self):
        rest = SRC[SRC.index('static int hit_at_rest('):SRC.index('/* nodes/objects as a tree read leaves them; only =')]
        self.assertIn('if (!view && !hit_layered_host(v)) return -1;', rest)
        self.assertIn('if (w.own) return -1;', rest)

    def test_a_node_where_the_app_takes_no_touch_is_not_at_rest(self):
        """An alert's buttons stand in place at once and take a touch after 0.41 s. One that was sent before was lost without a word."""
        self.assertRegex(SRC, r'off = rest == 1 && hit_touches_off\([^;]*\); \} @catch [^}]*\}\s*if \(off\) \{ rest = 0; node\[@"off"\] = @YES; \} else \[node removeObjectForKey:@"off"\];')

    def test_the_four_questions_whether_uikit_takes_a_touch(self):
        """Each one was found with a tap that was lost on a phone; without a phone, only this notices when one is gone."""
        asks = ' '.join(SRC[SRC.index('static BOOL hit_touches_off('):SRC.index('/* 1 at rest, 0 moving, -1 cannot be told */')].split())
        ask = '((BOOL (*)(id, SEL))objc_msgSend)'
        for question, line in {
            'the names': 'SEL on = NSSelectorFromString(@"_isUserInteractionEnabled"), allows = NSSelectorFromString(@"_allowsUserInteraction"); '
                         'UIScene *scene = v.window.windowScene;',
            'the scene: an alert, a sheet or a page comes or goes': f'if ([scene respondsToSelector:on] && !{ask}(scene, on)) return YES;',
            'the app: beginIgnoringInteractionEvents': f'if ({ask}(UIApplication.sharedApplication, '
                                                       'NSSelectorFromString(@"isIgnoringInteractionEvents"))) return YES;',
            'the view that takes the touch and all above it, not one that takes none': 'for (UIView *x = v; x; x = x.superview) { '
                                                                                       'if (!x.userInteractionEnabled) continue; '
                                                                                       'for (NSString *key in x.layer.animationKeys) {',
            'the animation: UIView.animate without .allowUserInteraction': 'id by = [x.layer animationForKey:key].delegate; '
                                                                           f'if ([by respondsToSelector:allows] && !{ask}(by, allows)) return YES;',
        }.items():
            with self.subTest(question):
                self.assertIn(line, asks)
        self.assertIn('hit_touches_off(h && [h isDescendantOfView:v] ? h : v)', SRC)

    def test_a_view_that_left_its_window_is_not_hit(self):
        """Without an answer the core takes the button for reachable, and taps the page that has just come in its place."""
        hit = SRC[SRC.index('static NSInteger tree_hit_nodes('):SRC.index('static void hitnodes_into(')]
        gone = hit[hit.index('if (!v.window) {'):hit.index('CGPoint p = ')]
        self.assertIn('if (only) { node[@"hit"] = @NO;', gone)
        self.assertIn('@"press"', gone)


if __name__ == '__main__':
    unittest.main()
