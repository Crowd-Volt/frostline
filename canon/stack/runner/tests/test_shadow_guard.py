"""rb_shadow_guard.m, compiled here without its patching: at which scale a shadow is left out, whom the guard asks, and its switch."""

import math
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GUARD = (
    Path(__file__).resolve().parents[4] / "runtime/linux-ui-observer/rb_shadow_guard.m"
)
HEAD = r"""
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct { double a, b, c, d, tx, ty; } CGAffineTransform;
struct mach_header { const char *name; };
struct mach_header_64 { int unused; };
#define RTLD_NOLOAD 1
#define RTLD_LAZY 2
#define RTLD_DEFAULT ((void *)-2)
static const char *fl_image_install_name(const struct mach_header *h) { return h->name; }
static CGAffineTransform now;
static CGAffineTransform told(void *state) { (void)state; return now; }
static char styles[4];   /* RenderBox's four functions: only their addresses count */
static void *dlopen(const char *path, int how) { return how == (RTLD_NOLOAD | RTLD_LAZY) && strstr(path, "/RenderBox") ? (void *)styles : NULL; }
static void *dlsym(void *lib, const char *name) {
    static const char *all[4] = {"RBDrawingStateAddShadowStyle", "RBDrawingStateAddShadowStyle2", "RBDrawingStateAddShadowStyle3", "RBDrawingStateAddBlurFilter"};
    if (lib != (void *)styles) return NULL;
    if (!strcmp(name, "RBDrawingStateGetCTM")) return (void *)told;
    for (int i = 0; i < 4; i++) if (!strcmp(name, all[i])) return &styles[i];
    return NULL;
}
static void (*added)(const struct mach_header *, intptr_t);
static void _dyld_register_func_for_add_image(void (*f)(const struct mach_header *, intptr_t)) { added = f; }
static int patched;
static int patch_image(const struct mach_header_64 *h, void *targets[4]) {
    (void)h; patched = 0;
    for (int i = 0; i < 4; i++) patched += targets[i] == &styles[i];
    if (getenv("SHARED_TABLE")) patched = 0;   /* iOS 27: the library has no table of its own */
    return patched;
}
static void (*tramps[4])(void);
static int fl_stubs_rebind(const struct mach_header *h, intptr_t slide, const void *from, const void *to) {
    (void)h; (void)slide;
    for (int i = 0; i < 4; i++) if (from == &styles[i] && to == (void *)tramps[i]) { patched++; return 1; }
    return 0;
}
"""
MAIN = r"""
int main(int argc, char **argv) {
    printf("%s\n", added ? "on" : "off");
    for (int i = 1; i < argc; i++) { struct mach_header h = {argv[i]}; patched = 0; if (added) added(&h, 0); printf("%d\n", patched); }
    double *v = &now.a;
    while (scanf("%lf %lf %lf %lf", v, v + 1, v + 2, v + 3) == 4) printf("%d\n", rbg_skip(&now, 0));
    return 0;
}
"""


@unittest.skipUnless(
    GUARD.is_file() and shutil.which("cc"), "needs the runtime sources and cc"
)
class ShadowGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = GUARD.read_text()
        parts = [
            src[
                src.index("typedef CGAffineTransform (*getctm_t)") : src.index(
                    "#define TRAMP(N)"
                )
            ],
            re.search(r"^static const char \*names\[4\] = .*$", src, re.M)[0],
            src[src.index("static void *g_targets[4];") :],
        ]
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        c = Path(cls.dir.name) / "guard.c"
        c.write_text("\n".join([HEAD, *parts, MAIN]))
        cls.exe = str(c.with_suffix(""))
        subprocess.run(
            ["cc", "-O1", "-D_GNU_SOURCE", "-w", "-o", cls.exe, str(c), "-lm"],
            check=True,
        )

    def run_guard(self, *images, matrices=(), scale=None, **more):
        env = {k: v for k, v in os.environ.items() if not k.startswith("FROSTLINE_RB")}
        env.update(more)
        if scale is not None:
            env["FROSTLINE_RB_MIN_SCALE"] = scale
        rows = "\n".join(" ".join(repr(float(x)) for x in m) for m in matrices)
        out = subprocess.run(
            [self.exe, *images],
            input=rows,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        return out[0], [int(x) for x in out[1:]]

    def test_the_border_is_a_two_hundredth_of_the_smaller_scale(self):
        def turned(sx, sy, degrees=37):
            c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
            return (c * sx, s * sx, -s * sy, c * sy)

        left_out = [
            (0.0049, 0, 0, 0.0049),
            (1, 0, 0, 0.0049),
            (0.0049, 0, 0, 1),
            (-0.0049, 0, 0, 0.0049),
            turned(0.0049, 0.0049),
            turned(3, 0.0049),
            (0, 0, 0, 0),
        ]
        drawn = [
            (0.0051, 0, 0, 0.0051),
            (1, 0, 0, 0.0051),
            (0.0051, 0, 0, 1),
            (-0.0051, 0, 0, 0.0051),
            turned(0.0051, 0.0051),
            turned(3, 0.0051),
            (1, 0, 0, 1),
            (3, 0, 0, 3),
        ]
        self.assertEqual(self.run_guard(matrices=left_out)[1], [1] * len(left_out))
        self.assertEqual(self.run_guard(matrices=drawn)[1], [0] * len(drawn))

    def test_swiftui_is_patched_for_all_four_functions_and_nobody_else(self):
        core = "/System/Library/Frameworks/SwiftUICore.framework/SwiftUICore"
        others = [
            "/System/Library/Frameworks/SwiftUI.framework/SwiftUI",
            "/x/NotSwiftUICore",
            "/System/Library/PrivateFrameworks/RenderBox.framework/RenderBox",
            "Core",
        ]
        self.assertEqual(self.run_guard(core, *others), ("on", [4, 0, 0, 0, 0]))
        # iOS 27: its stubs are aimed instead, where it has no table of its own
        self.assertEqual(
            self.run_guard(core, *others, SHARED_TABLE="1"), ("on", [4, 0, 0, 0, 0])
        )

    def test_0_switches_it_off_and_another_number_moves_the_border(self):
        self.assertEqual(self.run_guard(scale="0")[0], "off")
        self.assertEqual(
            self.run_guard(scale="0.5", matrices=[(0.4, 0, 0, 0.4), (0.6, 0, 0, 0.6)]),
            ("on", [1, 0]),
        )


if __name__ == "__main__":
    unittest.main()
