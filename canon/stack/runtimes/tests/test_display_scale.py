"""The scale apps are told on an iOS build that asks the display server for it (runtime/arm-genuine-ca/display_scale.h, iOS 27.2).

The header is compiled with the host's C compiler and given a stand-in for QuartzCore: a Mach-O header with the build's LC_UUID, the
two instruction words of Display::preferred_ui_scale and VirtualDisplay's function table, each at the offset of its row. What Apple's
own image holds there was read on a lab machine; these tests hold what the header does with it.
"""

import ctypes
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
CA = REPO / "runtime/arm-genuine-ca"
SLOTS, SLOT = 160, 121  # what cvds_install reads of the table, and where 24B8117 has the function
CHECK_C = """
#define _GNU_SOURCE
#include "display_scale.h"
/* a stand-in image: only the pages that are asked for exist, at the offsets of the real one (1.5 GB apart, as in Apple's cache) */
static unsigned char *image;
int make(const unsigned char *uuid, uint32_t function, uint32_t w0, uint32_t w1, uint32_t table) {
    size_t page = (size_t)getpagesize(), size = (size_t)table + 4 * page;
    if (image) munmap(image, size);
    image = mmap(0, size, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (image == MAP_FAILED) return errno;
    size_t at[3] = {0, function & ~(page - 1), table & ~(page - 1)};
    for (int i = 0; i < 3; i++) if (mprotect(image + at[i], 2 * page, PROT_READ | PROT_WRITE)) return errno;
    uint32_t head[8] = {0xfeedfacfu, 0x0100000c, 0, 6, 1, 24, 0, 0}, uuid_command[2] = {0x1b, 24}, words[2] = {w0, w1};
    memcpy(image, head, sizeof head); memcpy(image + 32, uuid_command, 8); memcpy(image + 40, uuid, 16);
    memcpy(image + function, words, 8);
    for (int i = 0; i < 160; i++) ((uintptr_t *)(image + table))[i] = (uintptr_t)image + 0x1000 + 16u * (unsigned)i;
    return 0;
}
void put(uint32_t table, int slot, uint32_t function) { ((uintptr_t *)(image + table))[slot] = (uintptr_t)image + function; }
void seal(uint32_t table) { size_t page = (size_t)getpagesize(); mprotect(image + (table & ~(page - 1)), 2 * page, PROT_READ); }
int install(void) { return cvds_install(image); }
unsigned long slot(uint32_t table, int i) { return ((uintptr_t *)(image + table))[i] - (uintptr_t)image; }
unsigned ask(uint32_t table, int i) { return ((uint32_t (*)(void *))((uintptr_t *)(image + table))[i])(0); }
unsigned long address(uint32_t table, int i) { return (unsigned long)&((uintptr_t *)(image + table))[i]; }
int ours(uint32_t table, int i) { return ((uintptr_t *)(image + table))[i] == (uintptr_t)cvds_scale; }
"""


def rows(key: str) -> dict[str, dict]:
    doc = json.loads((REPO / f"canon/stack/runtimes/{key}.json").read_text())
    return {a["c"]["name"]: a for a in doc["patch_anchors"] if a.get("c")}


class TheScaleOfTheDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ["LINUX_DISPLAY_SCREEN_SCALE"] = "3"  # read once by the header, as the runner sets it
        cls.addClassCleanup(os.environ.pop, "LINUX_DISPLAY_SCREEN_SCALE", None)
        tmp = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="display-scale-"))
        src, lib = Path(tmp) / "check.c", Path(tmp) / "check.so"
        src.write_text(CHECK_C)
        subprocess.run(
            [os.environ.get("CC", "cc"), "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-I", str(CA), str(src), "-o", str(lib)],
            check=True,
        )
        cls.lib = ctypes.CDLL(str(lib))
        for name in ("slot", "address"):
            getattr(cls.lib, name).restype = ctypes.c_ulong
        r = rows("ios-27.2-24B8117")
        cls.uuid = bytes.fromhex(r["cvds_table"]["uuid"])
        cls.table, cls.function = r["cvds_table"]["offset_hint"], r["cvds_function"]["offset_hint"]
        cls.words = [int(w, 16) for w in r["cvds_function"]["pattern_hex"].split()]

    def image(self, slots: tuple[int, ...] = (SLOT,), uuid: bytes | None = None, words: list[int] | None = None) -> None:
        self.assertEqual(self.lib.make(uuid or self.uuid, self.function, *(words or self.words), self.table), 0)
        for i in slots:
            self.lib.put(self.table, i, self.function)
        self.lib.seal(self.table)

    def table_now(self) -> list[int]:
        return [self.lib.slot(self.table, i) for i in range(SLOTS)]

    def test_the_display_answers_with_the_scale_apps_are_told(self) -> None:
        self.image()
        before = self.table_now()
        self.assertEqual(self.lib.install(), 0)
        self.assertEqual(self.lib.ask(self.table, SLOT), 3)
        after = self.table_now()
        self.assertEqual([i for i in range(SLOTS) if before[i] != after[i]], [SLOT])  # no other function of the display
        at = self.lib.address(self.table, SLOT)
        for line in Path("/proc/self/maps").read_text().splitlines():
            lo, hi = (int(x, 16) for x in line.split()[0].split("-"))
            if lo <= at < hi:
                self.assertEqual(line.split()[1], "r--p")  # as Apple's table was

    def test_a_build_without_rows_is_not_touched(self) -> None:
        default = json.loads((REPO / "canon/stack/runtimes/ios-26.5-23F77.json").read_text())
        self.assertFalse([a for a in default["patch_anchors"] if (a.get("c") or {}).get("name", "").startswith("cvds_")])
        quartz = {a["uuid"] for a in default["patch_anchors"] if a["library"] == "QuartzCore.framework/QuartzCore" and a.get("uuid")}
        self.assertEqual(len(quartz), 1)
        self.image(uuid=bytes.fromhex(quartz.pop()))
        before = self.table_now()
        self.assertEqual(self.lib.install(), 0)
        self.assertEqual(self.table_now(), before)

    def test_a_table_that_is_not_the_known_one_is_refused(self) -> None:
        for name, kw in {
            "the function is not in it": {"slots": ()},
            "the function is in it twice": {"slots": (SLOT, 7)},
            "the function does something else": {"words": [0x52800020, self.words[1]]},
            "it is there, but does not end": {"words": [self.words[0], 0xD503201F]},
        }.items():
            with self.subTest(name):
                self.image(**kw)
                before = self.table_now()
                self.assertNotEqual(self.lib.install(), 0)
                self.assertEqual(self.table_now(), before)
                self.assertFalse(any(self.lib.ours(self.table, i) for i in range(SLOTS)))

    def test_the_server_asks_for_it_before_it_makes_the_display(self) -> None:
        text = (CA / "genuine_ca_output.m").read_text()
        call = re.search(r"int scaleError=cvds_install\(_base\);if\(scaleError\)return fail\(", text)
        assert call
        self.assertLess(text.index("_appScale=fl_screen_app_scale();"), call.start())
        self.assertLess(call.start(), text.index("_display=[(CVVirtualDisplay *)[vd alloc] initWithOptions:"))
        self.assertIn("'display_scale.h'", (REPO / "runtime/app-runner/run.py").read_text())  # the run's record names its source


class TheListenerPortOfAnEndpoint(unittest.TestCase):
    def test_both_builds_have_their_own_words(self) -> None:
        old, new = rows("ios-26.5-23F77")["uis_listener_port"], rows("ios-27.2-24B8117")["uis_listener_port"]
        self.assertNotEqual(old["uuid"], new["uuid"])
        a, b = old["pattern_hex"].split(), new["pattern_hex"].split()
        load, compare = "b9401800", "f9400c08 f9400c29 eb09011f 1a9f17e0 d65f03c0"
        self.assertEqual(b[0], load)  # 27.2 loads the port at +0x18 before the branch, 26.5 behind it
        self.assertNotIn(load, a)
        self.assertIn(compare, " ".join(a))
        self.assertIn(compare, " ".join(b))
        source = (REPO / "runtime/arm-display/display.c").read_text()
        self.assertEqual(len(re.findall(r"FL_ANCHOR\(uis_listener_port,", source)), 2)


if __name__ == "__main__":
    unittest.main()
