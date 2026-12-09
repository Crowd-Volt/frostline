"""scroll-load r1: the UI observer's window samples (launch 2, 6, 12, 20 s; late 300, 420, 540 s) each block the app's main
thread ~100 ms (MEASURED on 4.37.11: display-link gaps of 99-117 ms at those delays in every launch; none with the samples
off). Nothing reads their outputs except the run record's file list, so they are opt-in. launch.py passes --late-ui-observer
on every launch, so the late samples must follow the same opt-in, not --late-ui-observer alone. The runner's opt-in
(--ui-observer-samples) and the diagnostic modes that needed samples (--app-lifecycle-driver, --capture-delegate-window)
left run.py: nothing passed them, so no launch asks for samples.
Run: python3 -m unittest canon/stack/runner/tests/test_observer_samples.py"""
import re
import unittest
from pathlib import Path
from _names import RUNNER_PY, RUNNER_SRC_DIR

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / RUNNER_PY).read_text()
OBSERVER = (REPO / 'runtime' / RUNNER_SRC_DIR / 'ui_observer.m').read_text()
LAUNCH = (REPO / 'canon/stack/runner/launch.py').read_text()


def install_observer():
    m = re.search(r'static void install_observer\(void\) \{\n(.*?)\n\}\n', OBSERVER, re.S)
    assert m, 'ui_observer.m has no install_observer()'
    return re.sub(r'/\*.*?\*/', '', m.group(1), flags=re.S)   # code only: comments may name observe()


class ObserverSamples(unittest.TestCase):
    def test_samples_gate_is_the_env_or_a_diagnostic_mode(self):
        body = install_observer()
        gate = re.search(r'const BOOL samples=(.*?);\n', body, re.S)
        self.assertTrue(gate, 'install_observer() has no samples gate')
        self.assertIn('getenv("LINUX_UI_OBSERVER_SAMPLES")', body)
        terms = sorted(t.strip() for t in gate.group(1).split('||'))
        self.assertEqual(terms, sorted(['(samples_env && !strcmp(samples_env,"1"))', 'drive_launch', 'capture_delegate_window']))

    def test_every_sample_schedule_is_behind_the_gate(self):
        body = install_observer()
        self.assertIn('for (NSUInteger i = 0; samples && i < sizeof(delays) / sizeof(delays[0]); ++i)', body)
        self.assertIn('if (samples && late_capture && !strcmp(late_capture,"1"))', body)
        # the only main-queue observe() calls are the gated launch loop and the gated late block
        self.assertEqual(body.count('observe('), 3, 'a new observe() call site must be gated too')

    def test_gate_is_computed_after_the_modes_it_reads(self):
        body = install_observer()
        self.assertLess(body.index('drive_launch=driver'), body.index('const BOOL samples='))
        self.assertLess(body.index('capture_delegate_window=capture'), body.index('const BOOL samples='))

    def test_runner_never_asks_for_samples(self):
        for name in ('--ui-observer-samples', 'LINUX_UI_OBSERVER_SAMPLES', 'LINUX_UI_OBSERVER_DRIVE_LAUNCH',
                     'LINUX_UI_OBSERVER_CAPTURE_DELEGATE_WINDOW'):
            self.assertNotIn(name, RUN)
        self.assertIn("record['ui_observer']['observation_delays_seconds']=[]", RUN)
        self.assertIn("record['ui_observer']['late_observation_delays_seconds']=[]", RUN)

    def test_default_launch_does_not_ask_for_samples(self):
        self.assertIn("'--late-ui-observer'", LAUNCH)   # still passed: it alone must not bring the samples back
        self.assertNotIn('--ui-observer-samples', LAUNCH)


if __name__ == '__main__':
    unittest.main()
