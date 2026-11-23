"""lab 3 v172 (#1098): DisplayHost's device-orientation and appearance followers wake on the /frames watch instead of polling.
host_scene.m is Objective-C against Apple frameworks, so this reads the source for the wiring that must not drift:
all followers go through the one CVSceneFileFollow; its timer re-times from the watch's armed state (1 s armed, 100 ms not) on
the timer AND on a kick; no kick source exists under the forced poll (FROSTLINE_SCENE_FILE_POLL=1); the watch thread kicks the
followers on their file names and on every RESCAN (loss, overflow, re-arm). No Apple frameworks."""
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[4] / 'runtime/arm-frontboard-provider/host_scene.m'


def function(text, signature):
    """The body of the function whose definition line contains `signature`, by brace matching."""
    start = text.index(signature)
    depth, i = 0, text.index('{', start)
    begin = i
    while True:
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return text[begin:i + 1]
        i += 1


class SceneFollowerWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SRC.read_text()
        cls.follow = function(cls.text, 'static void CVSceneFileFollow(')

    def test_followers_use_the_shared_follow(self):
        for name in ('device-orientation', 'appearance', 'scene-regions'):
            self.assertRegex(self.text, r'CVSceneFileFollow\(q,&cvSceneKick\w+,"%s"' % name)
        self.assertNotRegex(self.text, r'dispatch_source_set_timer\(t,dispatch_time\(DISPATCH_TIME_NOW,100\*NSEC_PER_MSEC\)')

    def test_period_follows_the_armed_state(self):
        self.assertRegex(self.follow, r'fl_dir_watch_armed\(&cvFramesWatch\)\s*\?\s*CV_SCENE_FILE_RECHECK_MS\s*:\s*CV_SCENE_FILE_POLL_MS')
        self.assertIn('CV_SCENE_FILE_POLL_MS = 100', self.text)
        self.assertIn('CV_SCENE_FILE_RECHECK_MS = 1000', self.text)

    def test_timer_and_kick_both_retime_then_run_the_handler(self):
        # one handler on the timer and one on the kick source; each re-times first, so a lost watch falls back to 100 ms at once
        self.assertEqual(len(re.findall(r'dispatch_source_set_event_handler\(\w+,\^\{ retime\(\); handler\(\); \}\);', self.follow)), 2)

    def test_forced_poll_creates_no_kick_source(self):
        self.assertRegex(self.follow, r'if \(!cvFramesWatch\.forced\) \{[^}]*DISPATCH_SOURCE_TYPE_DATA_OR')
        self.assertRegex(self.follow, r'if \(k\) \{ dispatch_resume\(k\); atomic_store\(slot,')

    def test_watch_thread_kicks_on_names_and_on_rescan(self):
        match = function(self.text, 'static int CVFramesWatchMatch(')
        self.assertRegex(match, r'"device-orientation"\)\)\s*CVSceneFileKick\(&cvSceneKickOrientation\)')
        self.assertRegex(match, r'"appearance"\)\)\s*CVSceneFileKick\(&cvSceneKickAppearance\)')
        self.assertRegex(match, r'"scene-regions"\)\)\s*CVSceneFileKick\(&cvSceneKickRegions\)')
        run = function(self.text, 'static void *CVFramesWatchRun(')
        self.assertIn('FL_DW_RESCAN', run)
        self.assertIn('CVSceneFileKick(&cvSceneKickOrientation); CVSceneFileKick(&cvSceneKickAppearance);', run)
        self.assertIn('CVSceneFileKick(&cvSceneKickRegions);', run)

    def test_kick_merges_into_the_slots_source(self):
        kick = function(self.text, 'static void CVSceneFileKick(')
        self.assertIn('dispatch_source_merge_data', kick)
        self.assertIn('atomic_load(slot)', kick)


if __name__ == '__main__':
    unittest.main()
