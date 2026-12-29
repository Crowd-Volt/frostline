"""A service that wants to know when the machine sleeps gets a port on which nothing comes (runtime/linux-uikit-mark/system_power.h).

IOKit has nobody to ask on this phone and answers with no port; Apple's media service hands that on and dies at its start. The header is compiled as it
is against stand-ins for the kernel, IOKit and a program with one such call. On a phone only: that the service then lives."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HEADER = (
    Path(__file__).resolve().parents[4] / "runtime/linux-uikit-mark/system_power.h"
)
CC = shutil.which("cc")
STANDINS = {
    "mach/mach.h": """
#include <stdint.h>
typedef uint32_t mach_port_t;
#define MACH_PORT_NULL 0
#define MACH_PORT_RIGHT_RECEIVE 1
#define mach_task_self() 1
static int mach_port_allocate(int task, int right, mach_port_t *out) { (void)task; (void)right; *out = 77; return 0; }
""",
    "mach-o/dyld.h": """
#include <mach-o/loader.h>
extern const struct mach_header images[2];   /* a library that is put into the service, and the program */
static uint32_t _dyld_image_count(void) { return 2; }
static const struct mach_header *_dyld_get_image_header(uint32_t i) { return &images[i]; }
""",
    "mach-o/loader.h": """
#pragma once
#define MH_MAGIC_64 1u
#define MH_EXECUTE 2
#define MH_DYLIB 6
struct mach_header { uint32_t magic, filetype; }; struct mach_header_64 { uint32_t magic, filetype; };
""",
    "mach-o/getsect.h": """
#include <string.h>
#include <sys/mman.h>
#include <mach-o/loader.h>
extern void **calls; extern const struct mach_header images[2];
static unsigned char *getsectiondata(const struct mach_header_64 *mh, const char *segment, const char *section, unsigned long *size) {
    if ((const void *)mh != &images[1] || strcmp(segment, "__AUTH_CONST") || strcmp(section, "__auth_got")) return 0;
    *size = 3 * sizeof(void *); return (unsigned char *)calls; }
""",
}
PROGRAM = r"""
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#define RTLD_LAZY 1
#define RTLD_NOLOAD 2
static int loaded = 1, manager, refuses;
static void *dlopen(const char *path, int how) {
    return loaded && how == (RTLD_LAZY | RTLD_NOLOAD) && !strcmp(path, "/System/Library/Frameworks/IOKit.framework/Versions/A/IOKit") ? "iokit" : 0; }
static uint32_t asks(void *refcon, void **port, void *callback, uint32_t *notifier) { (void)refcon; (void)callback; (void)notifier; *port = manager ? "iokit's" : 0; return manager; }
static void *port_made(uint32_t master) { return master || refuses ? 0 : "ours"; }
static void *dlsym(void *h, const char *name) { (void)h; return name[2] == 'R' ? (void *)asks : (void *)port_made; }
#include "system_power.h"
void **calls;
const struct mach_header images[2] = {{MH_MAGIC_64, MH_DYLIB}, {MH_MAGIC_64, MH_EXECUTE}};
static void other(void) {}
static void ask(const char *when) {
    void *port = 0; uint32_t n = 0, c = ((uint32_t (*)(void *, void **, void *, uint32_t *))calls[1])(0, &port, 0, &n);
    printf("%s: %s, connection %u, others %s\n", when, port ? (char *)port : "no port", c, calls[0] == (void *)other && calls[2] == (void *)other ? "as they were" : "CHANGED");
}
int main(void) {
    long page = sysconf(_SC_PAGESIZE);
    calls = mmap(0, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    calls[0] = calls[2] = (void *)other; calls[1] = (void *)asks; mprotect(calls, page, PROT_READ);
    ask("before");
    loaded = 0; frostline_power_init(); ask("a program without IOKit"); loaded = 1;
    frostline_power_init(); ask("nobody to ask");
    manager = 5; ask("a power manager"); manager = 0;
    refuses = 1; ask("no port to be had");
    return 0;
}
"""


class SystemPower(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_the_service_gets_a_port_only_where_iokit_has_none(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            for name, text in {**STANDINS, "run.c": PROGRAM}.items():
                (top / name).parent.mkdir(exist_ok=True)
                (top / name).write_text(text)
            shutil.copy(HEADER, top)
            subprocess.run(
                [str(CC), "-Wall", "-Wextra", "-Werror", "-I", folder]
                + ["-o", str(top / "run"), str(top / "run.c")],
                check=True,
            )
            said = subprocess.run(
                [str(top / "run")], capture_output=True, text=True, check=True
            ).stdout
        kept = "others as they were\n"
        self.assertEqual(
            said,
            f"before: no port, connection 0, {kept}"
            f"a program without IOKit: no port, connection 0, {kept}"
            f"nobody to ask: ours, connection 77, {kept}"
            f"a power manager: iokit's, connection 5, {kept}"
            f"no port to be had: no port, connection 0, {kept}",
        )

    def test_every_service_carries_it(self) -> None:
        mark = (HEADER.parent / "uikit_mark.c").read_text()
        self.assertIn("frostline_power_init();", mark)


if __name__ == "__main__":
    unittest.main()
