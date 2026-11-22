"""lab 3 v175 (re-check of #1099): runtime/linux-ui-observer/glass/anim_live.h, the glass hinter's rest guard test for "has this
animation ended", compiled and run on the host (cc). Core Animation times are per layer: an animation's beginTime is in its layer's
local time, so the guard must compare it with that layer's local now (the reviewer's case: a half-speed parent, global 104 s is
local 52 s, an animation begins at local 51 s for 8 s and must count as running). No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLASS = HERE.parents[3] / 'runtime/linux-ui-observer/glass'   # in the repository; a buildkit-only copy has no runtime sources

PROGRAM = r'''
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "anim_live.h"

static gh_anim_timing anim(double begin, double dur) {
    gh_anim_timing a = {begin, dur, 0, 0, 1, 0, 0};
    return a;
}
int main(void) {
    /* the reviewer's case: a half-speed parent (begin 0, offset 0) under a normal window, global media time 104 s */
    double local = gh_local_time(gh_local_time(104, 0, 1, 0), 0, 0.5, 0);
    assert(local == 52);
    gh_anim_timing a = anim(51, 8);
    assert(gh_anim_live(&a, local, 0.25));          /* local 52: one second into an 8 s animation */
    assert(!gh_anim_live(&a, 104, 0.25));           /* the v174 bug: the global time says ended */
    assert(gh_anim_live(&a, 59.2, 0.25));           /* inside the slack */
    assert(!gh_anim_live(&a, 59.3, 0.25));          /* ended: a held value no longer moves */
    assert(gh_anim_live(&a, 40, 0.25));             /* not started yet (a delayed animation) */
    /* nested timing: a grandparent at speed 2 begun at 10, a parent at 0.5 with timeOffset 3 */
    double g = gh_local_time(100, 10, 2, 0), p = gh_local_time(g, 0, 0.5, 3);
    assert(g == 180 && p == 93);
    gh_anim_timing b = anim(90, 4);
    assert(gh_anim_live(&b, p, 0.25) && !gh_anim_live(&b, gh_local_time(104, 10, 2, 0) * 0.5 + 3, 0.25));
    /* the animation's own speed and timeOffset */
    gh_anim_timing c = anim(50, 8); c.speed = 2;      /* 8 s of animation time at 2x: ends at local 54 */
    assert(gh_anim_live(&c, 53.9, 0) && !gh_anim_live(&c, 54.2, 0));
    gh_anim_timing d = anim(50, 8); d.time_offset = 6; /* starts 6 s in: ends at local 52 */
    assert(gh_anim_live(&d, 51.9, 0) && !gh_anim_live(&d, 52.1, 0));
    /* repeats, autoreverse, repeatDuration, for ever */
    gh_anim_timing e = anim(50, 1.5); e.repeat_count = 3; e.autoreverses = 1;   /* 9 s */
    assert(gh_anim_live(&e, 58.9, 0) && !gh_anim_live(&e, 59.1, 0));
    gh_anim_timing f = anim(50, 1); f.repeat_duration = 2.5;
    assert(gh_anim_live(&f, 52.4, 0) && !gh_anim_live(&f, 52.6, 0));
    gh_anim_timing h = anim(50, 1); h.repeat_count = INFINITY;
    assert(gh_anim_live(&h, 1e9, 0));
    /* not committed yet (begin 0): running; paused (speed 0): not moving; backwards: conservative */
    gh_anim_timing i = anim(0, 1); assert(gh_anim_live(&i, 1e9, 0));
    gh_anim_timing j = anim(50, 8); j.speed = 0; assert(!gh_anim_live(&j, 51, 0));
    gh_anim_timing k = anim(50, 8); k.speed = -1; assert(gh_anim_live(&k, 1e9, 0));
    puts("ok");
    return 0;
}
'''


class AnimLive(unittest.TestCase):
    def test_layer_local_time(self):
        if not (GLASS / 'anim_live.h').is_file():
            self.skipTest('runtime sources are outside this buildkit-only copy')
        cc = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(PROGRAM)
            subprocess.run([cc, '-std=c11', '-O1', '-I', str(GLASS), str(src), '-o', str(exe), '-lm'], check=True, capture_output=True, text=True)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), 'ok')

    def test_hinter_uses_layer_local_time_and_masks(self):
        src = GLASS / 'glass_hint.m'
        if not src.is_file():
            self.skipTest('runtime sources are outside this buildkit-only copy')
        text = src.read_text(errors='replace')
        self.assertIn('[l convertTime:CACurrentMediaTime() fromLayer:nil]', text)   # each layer's local now, not the global time
        self.assertIn('gh_anim_live(&t, local,', text)
        self.assertNotIn('now <= a.beginTime', text)                                 # the v174 global-time predicate is gone
        self.assertIn('l.mask && gh_anim_tree(l.mask', text)                         # masks the corner reader samples
        self.assertIn('u.mask && gh_anim_tree(u.mask', text)


if __name__ == '__main__':
    unittest.main()
