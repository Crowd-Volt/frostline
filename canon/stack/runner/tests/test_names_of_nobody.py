"""A service of iOS without business on the internet finds no server's name (runtime/linux-uikit-mark/names_of_nobody.h).

iOS's name client takes DNSSD_UDS_PATH only from a program that has changed its user. The part is compiled as it is against stand-ins for dyld and a
name client with a table of calls. On a phone only: that the client then goes there."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
HEADER = RUNTIME / "linux-uikit-mark/names_of_nobody.h"
CC = shutil.which("cc")
STANDINS = {
    "mach-o/loader.h": """
#pragma once
#include <stdint.h>
struct mach_header { const char *name; }; struct mach_header_64 { const char *name; };
""",
    "mach-o/dyld.h": """
#include <mach-o/loader.h>
extern const struct mach_header images[2];
static uint32_t _dyld_image_count(void) { return 2; }
static const struct mach_header *_dyld_get_image_header(uint32_t i) { return &images[i]; }
""",
    "mach-o/getsect.h": """
#include <mach-o/loader.h>
#include <string.h>
extern const void **calls[2]; extern const struct mach_header images[2];
static unsigned char *getsectiondata(const struct mach_header_64 *mh, const char *segment, const char *section, unsigned long *size) {
    if (strcmp(segment, "__DATA_CONST") || strcmp(section, "__got")) return 0;
    *size = 3 * sizeof(void *); return (unsigned char *)calls[(const void *)mh == &images[1]]; }
""",
}
PROGRAM = r"""
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
static int asked(void) { return 0; }
static void other(void) {}
#undef RTLD_DEFAULT
#define RTLD_DEFAULT 0
static void *dlsym(void *h, const char *name) { (void)h; return strcmp(name, "issetugid") ? 0 : (void *)asked; }
#include <mach-o/loader.h>
static const char *fl_image_install_name(const struct mach_header *mh) { return mh->name; }
#include "names_of_nobody.h"
const struct mach_header images[2] = {{"/usr/lib/libobjc.A.dylib"}, {"/usr/lib/system/libsystem_dnssd.dylib"}};
const void **calls[2];
static void say(const char *when) {
    printf("%s:", when);
    for (int i = 0; i < 2; i++) printf(" %d%s", ((int (*)(void))calls[i][1])(), calls[i][0] == (void *)other && calls[i][2] == (void *)other ? "" : " CHANGED");
    printf("\n");
}
int main(void) {
    long page = sysconf(_SC_PAGESIZE);
    dup2(1, 2); setvbuf(stdout, 0, _IONBF, 0);
    for (int i = 0; i < 2; i++) {
        calls[i] = mmap(0, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        calls[i][0] = calls[i][2] = (void *)other; calls[i][1] = (void *)asked; mprotect(calls[i], page, PROT_READ);
    }
    frostline_names_init(); say("no place given");
    setenv("DNSSD_UDS_PATH", "/var/run/another", 1); frostline_names_init(); say("another place");
    setenv("DNSSD_UDS_PATH", FROSTLINE_NAMES_OF_NOBODY, 1); frostline_names_init(); say("the place of nobody");
    frostline_names_init();
    return 0;
}
"""


class NamesOfNobody(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_the_name_client_alone_is_told_and_only_in_such_a_service(self) -> None:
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
        self.assertEqual(
            said.splitlines(),
            [
                "no place given: 0 0",
                "another place: 0 0",
                "the place of nobody: 0 1",
                "frostline-names-of-nobody: this runtime's name client is not the one it knows; the service may find a server's name",
            ],
        )

    def test_every_service_carries_it_and_both_mean_one_place(self) -> None:
        mark = (HEADER.parent / "uikit_mark.c").read_text()
        self.assertIn("    frostline_names_init();\n", mark)
        launcher = (RUNTIME / "arm-display/launcher.c").read_text()
        place = re.search(r'#define NAMES_OF_NOBODY ("[^"]+")', launcher)
        assert place
        self.assertIn(
            f"#define FROSTLINE_NAMES_OF_NOBODY {place[1]}\n", HEADER.read_text()
        )


if __name__ == "__main__":
    unittest.main()
