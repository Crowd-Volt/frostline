"""Which numbers of QuartzCore the glass goes by (runtime/arm-display/glass/glass_ca.c fg_builds, fg_image_added). The table and the function are cut
out of the source and run on the host against a QuartzCore of a header alone: what is replaced where, how the image is opened, and which key a value
of the filter is asked under. The numbers are written out a second time here; they were READ in each build's own code."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLASS = HERE.parents[3] / "runtime/arm-display/glass"
UUIDS = {
    "23F77": "8be360dff68a37c799eeddaf3da9a99f",
    "24B8117": "67ded336d4103abe88226985e6c5d9cd",
    "another": "00" * 16,
}
WANT = {
    "23F77": "opened=file glass=335268>ccc24 vblur=334db0>cb22c gauss=330000-340000>ca6c8 float=5251c bleed=333 face=376 height=387 radius=400",
    "24B8117": "opened=cache glass=5ed0c898>f2a74 vblur=5ed0c3a8>ef980 gauss=5ed0c2e8-5ed1c2e8>ef174 float=59528 bleed=346 face=395 height=406 radius=426",
    "another": "nothing",
}
START = {"23F77": 0x1431E0, "24B8117": 0x16D8EC, "another": 0x16D8EC}
HEAD = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#define LC_UUID 0x1b
#define RTLD_NOLOAD 1
#define RTLD_LAZY 2
struct mach_header { uint32_t w[7]; }; struct mach_header_64 { uint32_t magic, cpu, sub, type, ncmds, size, flags, r; };
struct load_command { uint32_t cmd, cmdsize; };
typedef struct { const char *dli_fname; } Dl_info;
struct dh_img { const char *why; int cached; };
typedef double (*kva_get_float_fn)(const void *, unsigned, double);
typedef void (*gb_render_fn)(void); typedef void (*vb_render_fn)(void);
static gb_render_fn fg_gb_orig; static vb_render_fn fg_vb_orig, fg_gauss_orig; static kva_get_float_fn fg_get_float;
static int fg_installed, fg_said_on; static uintptr_t fg_qc_base;
static union { struct mach_header mh; unsigned char b[64]; } image; static uintptr_t starts;
static int dladdr(const void *a, Dl_info *i) { (void)a; i->dli_fname = "/System/Library/Frameworks/QuartzCore.framework/QuartzCore"; return 1; }
static void *dlopen(const char *p, int f) { (void)p; (void)f; return &image; }
static void *dlsym(void *h, const char *n) { (void)h; (void)n; return (void *)starts; }
static int dh_img_cache_only(struct dh_img *q, const struct mach_header *m) { (void)m; q->cached = 1; printf("opened=cache "); return 0; }
static int dh_img_open(struct dh_img *q, const struct mach_header *m, const char *p) { (void)m; (void)p; q->cached = 0; printf("opened=file "); return 0; }
static void fg_tune_start(void) {}
static void fg_gb_render(void) {} static void fg_vb_render(void) {} static void fg_gauss_render(void) {}
static int fg_patch_slot(struct dh_img *q, uintptr_t at, uintptr_t was, void *to, void **orig) {
    (void)q; (void)orig; printf("%s=%lx>%lx ", to == (void *)fg_gb_render ? "glass" : "vblur", (long)at, (long)was); return 1;
}
static int fg_patch_all(struct dh_img *q, uintptr_t from, uintptr_t end, uintptr_t was, void *to, void **orig) {
    (void)q; (void)to; (void)orig; printf("gauss=%lx-%lx>%lx ", (long)from, (long)end, (long)was); return 1;
}
#define FG_SAID_AT_NODE 0
#define FG_SAID_AT_HANDLE 0
static int fg_said_known(const void *a, const void *b) { (void)a; (void)b; return 0; }
"""
MAIN = r"""
int main(int argc, char **argv) {
    (void)argc; struct mach_header_64 *h = (void *)&image; h->ncmds = 1; struct load_command *c = (void *)(h + 1); c->cmd = LC_UUID; c->cmdsize = 24;
    for (int i = 0; i < 16; i++) { unsigned v; sscanf(argv[1] + 2 * i, "%2x", &v); ((unsigned char *)c)[8 + i] = v; }
    starts = (uintptr_t)&image + strtoul(argv[2], NULL, 0);
    fg_image_added(&image.mh, 0);
    if (!fg_installed) { printf("nothing\n"); return 0; }
    printf("float=%lx bleed=%u face=%u height=%u radius=%u\n", (long)((uintptr_t)fg_get_float - fg_qc_base), A_BLEED_AMOUNT, A_FACE_SATURATION, A_INNER_REFRACTION_HEIGHT, A_RADIUS);
    return 0;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
@unittest.skipUnless(
    (GLASS / "glass_ca.c").is_file(), "runtime sources are outside this copy"
)
class GlassBuildsTest(unittest.TestCase):
    exe = ""

    @classmethod
    def setUpClass(cls) -> None:
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        text = (GLASS / "glass_ca.c").read_text()

        def cut(start: str, end: str) -> str:
            at = text.index(start)
            return text[at : text.index(end, at)]

        names = "\n".join(re.findall(r"^#define QC_\w+ +0x\w+", text, re.M))
        table = cut("struct fg_build {", "#define HINTS ")
        added = cut(
            "static int fg_image_uuid(",
            "__attribute__((constructor)) static void frostline_glass_ca_install",
        )
        (folder / "t.c").write_text(f"{HEAD}{names}\n{table}\n{added}{MAIN}")
        cls.exe = str(folder / "t")
        run = subprocess.run(
            ["cc", "-std=gnu11", "-w", str(folder / "t.c"), "-o", cls.exe],
            capture_output=True,
            text=True,
        )
        if run.returncode:
            raise AssertionError(run.stderr)

    def ask(self, build: str, start: int) -> tuple[str, str]:
        run = subprocess.run(
            [self.exe, UUIDS[build], hex(start)],
            capture_output=True,
            text=True,
            check=True,
        )
        return run.stdout.strip(), run.stderr

    def test_each_build_has_its_own_numbers(self) -> None:
        for build, want in WANT.items():
            with self.subTest(build):
                self.assertEqual(self.ask(build, START[build])[0], want)

    def test_a_build_that_nobody_read_is_refused_aloud(self) -> None:
        self.assertIn("no row for this QuartzCore", self.ask("another", 0x1431E0)[1])

    def test_a_row_does_not_serve_a_library_that_is_laid_out_in_another_way(
        self,
    ) -> None:
        got, said = self.ask("24B8117", START["23F77"])
        self.assertEqual(got, "nothing")
        self.assertIn("refuse: CARenderServerStart", said)


if __name__ == "__main__":
    unittest.main()
