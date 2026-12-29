"""lab 3 v172 (#1098): DisplayHost's device-orientation and appearance followers wake on the /frames watch instead of polling.
host_scene.m is Objective-C against Apple frameworks, so this reads the source for the wiring that must not drift:
all followers go through the one CVSceneFileFollow; its timer re-times from the watch's armed state (5 s armed, 100 ms not) on
the timer AND on a kick; no kick source exists under the forced poll (FROSTLINE_SCENE_FILE_POLL=1); the watch thread kicks the
followers on their file names and on every RESCAN (loss, overflow, re-arm). No Apple frameworks."""
import os
import re
import struct
import subprocess
import tempfile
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
        # not shorter than the watch's own look at its path: what an armed watch can miss is seen there, and every follower is kicked
        self.assertIn('CV_SCENE_FILE_RECHECK_MS = 5000', self.text)
        self.assertIn('CV_FRAMES_WATCH_RECHECK_MS = 5000', self.text)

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

    def test_a_reader_of_pixels_wakes_the_clock_with_each_write(self):
        match = function(self.text, 'static int CVFramesWatchMatch(')
        self.assertIn('!strcmp(name,"display.demand")', match[:match.index('cvFramesFileWake();')])

    def test_a_request_for_the_scene_wakes_the_clock_and_a_beat_does_not(self):
        """a still screen's clock sleeps up to 5 s, and who asks for the scene must not wait for that. The page is also written
        four times a second while somebody reads: those writes wake no clock"""
        match = function(self.text, 'static int CVFramesWatchMatch(')
        self.assertRegex(match, r'"scene.demand"\)\) \{[^\n]*\n\s+if \(CVSceneAsked\("/frames/scene.demand",&sceneWant,&sceneLeft\) && cvFramesFileWake\) \{[^}]*cvFramesFileWake\(\); \}')
        region = self.text.split('/* scene-asked-begin', 1)[1].split('*/', 1)[1].split('/* scene-asked-end', 1)[0]
        main = '''
int main(int argc, char **argv) {
    uint64_t want = 0; int left = 0; char how[16]; unsigned long long asked, beat; (void)argc;
    while (scanf("%15s %llu %llu", how, &asked, &beat) == 3) {
        unlink(argv[1]);
        if (!strcmp(how, "fifo")) mkfifo(argv[1], 0600);
        else if (!strcmp(how, "link")) { if (symlink(argv[2], argv[1])) return 2; }
        else if (strcmp(how, "none")) {
            uint64_t w[4] = {1, asked, beat, 0}; int fd = open(argv[1], O_WRONLY | O_CREAT, 0600);
            if (write(fd, w, !strcmp(how, "short") ? 12 : sizeof w) < 0) return 2;
            close(fd); }
        printf("%d", CVSceneAsked(argv[1], &want, &left)); }
    return 0; }
'''
        with tempfile.TemporaryDirectory() as d:
            c, exe, other = (os.path.join(d, n) for n in ('a.c', 'a', 'other'))
            Path(c).write_text('#include <fcntl.h>\n#include <stdint.h>\n#include <stdio.h>\n#include <string.h>\n#include <sys/stat.h>\n#include <unistd.h>\n' + region + main)
            subprocess.run(['cc', '-std=gnu11', '-Wall', '-Werror', c, '-o', exe], check=True)
            Path(other).write_bytes(struct.pack('<4Q', 1, 99, 1, 0))

            def woken(*writes):
                return subprocess.run([exe, os.path.join(d, 'scene.demand'), other], input='\n'.join(writes), capture_output=True, text=True, timeout=20, check=True).stdout
            self.assertEqual(woken('page 1 1', *('page 1 %d' % b for b in range(2, 9))), '11100000')
            self.assertEqual(woken('page 1 1', 'page 1 2', 'page 2 3', 'page 2 4', 'page 2 5', 'page 2 6'), '111110')
            # nothing that is not a page wakes it or holds it up, and none of it counts as a write
            self.assertEqual(woken('none 0 0', 'short 5 1', 'fifo 0 0', 'link 0 0', 'page 5 1', 'page 5 2', 'none 0 0', 'page 5 3', 'page 5 4'), '000011010')

    def test_kick_merges_into_the_slots_source(self):
        kick = function(self.text, 'static void CVSceneFileKick(')
        self.assertIn('dispatch_source_merge_data', kick)
        self.assertIn('atomic_load(slot)', kick)


if __name__ == '__main__':
    unittest.main()
