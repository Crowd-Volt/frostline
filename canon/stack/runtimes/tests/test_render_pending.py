"""np1 wait-still: runtime/indium-metal/fl_render_pending.h says when Metal work has started that no shown frame has answered yet.
`frostline wait --still` reads the record it publishes. A first frame that is still compiling is pending; a layer that renders
continuously never is; offscreen work that drains without a frame ends its episode. Compiled and run on the host."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/indium-metal/fl_render_pending.h'

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "fl_render_pending.h"
static int bad;
static void expect(const struct fl_rp *r, int pending, unsigned long long seq, const char *what) {
    char buf[48]; fl_rp_format(r, buf, sizeof buf);
    char want[48]; snprintf(want, sizeof want, "%d %llu\n", pending, seq);
    if (strcmp(buf, want)) { printf("%s: record %s want %s", what, buf, want); bad++; }
}
int main(void) {
    struct fl_rp r; fl_rp_init(&r);
    expect(&r, 0, 0, "start");
    /* a first screen: compile, pipeline, command buffer, drawable; the frame is shown 1.9 s later */
    if (!fl_rp_begin(&r, 0)) { printf("first work: no change\n"); bad++; }
    expect(&r, 1, 1, "compile");
    fl_rp_end(&r); /* the compile drains before the next one starts: the episode ends, the next one counts again */
    expect(&r, 0, 1, "gap");
    fl_rp_begin(&r, 300); expect(&r, 1, 2, "second compile");
    fl_rp_begin(&r, 600); fl_rp_begin(&r, 610); /* command buffer, drawable */
    fl_rp_end(&r); fl_rp_end(&r); /* compile and command buffer done; the drawable waits for the main queue */
    expect(&r, 1, 2, "drawable in flight");
    if (!fl_rp_shown(&r, 1900)) { printf("shown: no change\n"); bad++; }
    fl_rp_end(&r);
    expect(&r, 0, 2, "shown");
    /* continuous rendering at 60 Hz right after: no new episode, ever */
    double t = 1900;
    for (int i = 0; i < 600; i++) {
        t += 16.7;
        if (fl_rp_begin(&r, t)) { printf("frame %d started an episode\n", i); bad++; break; }
        fl_rp_end(&r); fl_rp_shown(&r, t + 5);
    }
    expect(&r, 0, 2, "continuous");
    /* idle, then a tap opens a heavy screen: a new episode */
    t += 5000;
    fl_rp_begin(&r, t); expect(&r, 1, 3, "after idle");
    /* offscreen work that drains with no frame shown: the episode ends, the record says so */
    if (!fl_rp_end(&r)) { printf("drain: no change\n"); bad++; }
    expect(&r, 0, 3, "drained");
    /* an unbalanced end never goes negative or reopens anything */
    fl_rp_end(&r); fl_rp_end(&r);
    t += 1000; fl_rp_begin(&r, t); expect(&r, 1, 4, "after unbalanced ends");
    return bad;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host C compiler')
class FirstFrameWorkIsPendingUntilShown(unittest.TestCase):
    def test_episodes(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t) / 'rp.c'
            c.write_text(PROGRAM)
            exe = Path(t) / 'rp'
            r = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(HEADER.parent), '-o', str(exe), str(c)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ''))


if __name__ == '__main__':
    unittest.main()
