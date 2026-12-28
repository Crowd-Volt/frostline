"""ax-launch-cost: the lazy AX runtime with the bundles starts right after the first frame, with its image loads off the main thread.
MEASURED lab 5 (4.38.31, TypeProbe, fresh devices): UIKit's accessibility start takes 1.5 s on the main thread, mostly dyld
opening AccessibilitySettingsLoader.bundle and UIKit.axbundle (435 images with their closure). With the switch seeded on at launch
(#2184) that was +1.5 s first_ui; in the first tree read it made 8 devices' first reads 6-10 s. Opened on a utility thread after
ui-ready, the main thread's part is 70-87 ms: first_ui 5.8 s, one device's first tap 0.5 s, 8 devices' 1.2-3.2 s.

The observer's Objective-C cannot run on the host; its contract is pinned as text here (the ui-ready signal, the thread each part
runs on, the mode it runs in) and run.py's switch by calling accessibility_seed (test_device_settings.AccessibilitySeed).
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_ax_after_first_frame"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4] / 'runtime/app-runner'
TEXT = (ROOT / 'text_input.m').read_text()
UI = (ROOT / 'ui_observer.m').read_text()


def function(src, signature):
    i = src.index(signature)
    j = src.index('\n}\n', i)
    return src[i:j]


class AfterFirstFrame(unittest.TestCase):
    def test_ui_ready_is_reported_after_the_ax_start_or_its_cap(self) -> None:
        ready = function(UI, 'static void fl_ready_check(void)')
        post = ready.index('postNotificationName:@"FrostlineUIReady" object:ask]')
        self.assertLess(ready.index('CFRunLoopObserverInvalidate(fl_ready_observer);'), post)
        self.assertLess(post, ready.index('fl_milestone("ui-ready"'))   # the milestone is in the report block, after the ask
        self.assertIn('if (![ask[@"wait"] boolValue]) { report(NULL); return; }', ready)   # nobody waits: at once, as before
        self.assertIn('addObserverForName:@"FrostlineAXStarted"', ready)
        self.assertIn('FL_AX_READY_CAP_S * NSEC_PER_SEC', ready)
        self.assertRegex(UI, r'#define FL_AX_READY_CAP_S 15\.0')
        report = ready[ready.index('void (^report)(const char *)'):]
        self.assertIn('if (reported) return;', report)
        self.assertLess(report.index('fl_milestone("ui-ready"'), report.index('"/frames/frostline-ui-ready"'))

    def test_the_handshake_is_synchronous_on_the_posting_thread(self) -> None:
        # REV-2231: queue:nil runs both observers inside the post. With a queue, "wait" would be set after fl_ready_check reads
        # it (ui-ready at once), and AXStarted could be posted before its observer is registered.
        f = function(TEXT, 'static void ax_runtime_after_first_frame(void)')
        self.assertIn('addObserverForName:@"FrostlineUIReady" object:nil queue:nil', f)
        ready = function(UI, 'static void fl_ready_check(void)')
        self.assertIn('addObserverForName:@"FrostlineAXStarted" object:nil queue:nil', ready)

    def test_ui_ready_and_its_marker_come_only_from_the_report_block(self) -> None:
        # REV-2231: one at-once path when nobody waits, one when the start is done, one at the cap; the milestone and the
        # DisplayHost marker are written in the block only, once each in the observer
        ready = function(UI, 'static void fl_ready_check(void)')
        start = ready.index('void (^report)(const char *) = ^')
        end = ready.index('\n    };\n', start)
        block, after = ready[start:end], ready[end:]
        self.assertEqual(re.findall(r'\breport\([^)]*\)', ready[:start] + after), ['report(NULL)', 'report("started")', 'report("cap")'])
        for once in ('fl_milestone("ui-ready"', '"/frames/frostline-ui-ready"'):
            self.assertEqual(UI.count(once), 1, once)
            self.assertIn(once, block)
        self.assertLess(after.index('report(NULL); return; }'), after.index('addObserverForName:@"FrostlineAXStarted"'))

    def test_the_ax_result_leads_the_detail(self) -> None:
        # REV-2231: ReadyWatch keeps 300 characters of the detail and root class names can be long
        ready = function(UI, 'static void fl_ready_check(void)')
        self.assertIn('"ax=%s ax_wait_s=%.2f axbundles=%u %s", ax,', ready)

    def test_the_observer_waits_for_that_signal_in_the_default_mode_only(self) -> None:
        f = function(TEXT, 'static void ax_runtime_after_first_frame(void)')
        self.assertIn('addObserverForName:@"FrostlineUIReady"', f)
        self.assertIn('((NSMutableDictionary *)note.object)[@"wait"] = @YES', f)
        self.assertRegex(f, r'\[ax_runtime\[@"mode"\] isEqual:@"lazy"\].*\[ax_runtime\[@"lazy_bundles"\] boolValue\]\) return;')

    def test_the_image_loads_run_off_the_main_thread_and_the_start_on_it(self) -> None:
        f = function(TEXT, 'static void ax_runtime_after_first_frame(void)')
        off = f.index('dispatch_get_global_queue(QOS_CLASS_UTILITY')
        self.assertLess(off, f.index('dlopen(roots[k]'))
        self.assertIn('AccessibilitySettingsLoader.bundle/AccessibilitySettingsLoader', f)
        self.assertIn('UIKit.axbundle/UIKit', f)
        tail = f[f.index('dlopen(roots[k]'):]
        self.assertLess(tail.index('dispatch_async(dispatch_get_main_queue()'), tail.index('ax_runtime_lazy_tree(@"after-first-frame")'))
        self.assertLess(tail.index('ax_runtime_lazy_tree(@"after-first-frame")'), tail.index('postNotificationName:@"FrostlineAXStarted"'))

    def test_the_loads_begin_with_the_first_window_and_the_start_waits_for_the_first_frame(self) -> None:
        f = function(TEXT, 'static void ax_runtime_after_first_frame(void)')
        early = f[f.index('getenv("FROSTLINE_AX_EARLY")'):]
        self.assertIn('UIWindowDidBecomeVisibleNotification', early)
        self.assertIn('{ (void)note; load(); }', early)   # the loads alone: nothing of the start
        self.assertNotIn('start()', early)
        # the start needs both, the first frame (stage 1) and the loads, and whichever comes later runs it, once
        start = f[f.index('    start = ^{'):f.index('void (^begin)')]
        self.assertLess(start.index('if (stage != 1 || loads != 2) return;'), start.index('ax_runtime_lazy_tree('))
        self.assertLess(start.index('stage = 2;'), start.index('postNotificationName'))
        self.assertLess(f.index('loads = 2;'), f.index('start();'))
        # inside the note nobody listens for the end yet (test_the_handshake...): a start whose loads are there goes to the next pass
        begin = f[f.index('void (^begin)'):f.index('getenv("FROSTLINE_AX_EARLY")')]
        self.assertIn('dispatch_async(dispatch_get_main_queue(), ^{ start(); });', begin)
        self.assertEqual(begin.count('start()'), 1)

    def test_the_app_build_installs_it_after_the_runtime_mode_is_known(self) -> None:
        ctor = function(TEXT, '__attribute__((constructor)) static void frostline_text_input_install(void)')
        app = ctor[ctor.index('#endif'):]
        self.assertLess(app.index('ax_runtime_enable();'), app.index('ax_runtime_after_first_frame();'))
        self.assertNotIn('ax_runtime_after_first_frame', ctor[:ctor.index('#endif')])   # the hosted build has no ui-ready

    def test_the_start_is_once_per_process_whoever_comes_first(self) -> None:
        lazy = function(TEXT, 'static BOOL ax_runtime_lazy_tree(NSString *argument)')
        self.assertTrue(re.search(r'ax_runtime\[@"lazy_started_s"\]\s*\|\|', lazy))


if __name__ == '__main__':
    unittest.main()
