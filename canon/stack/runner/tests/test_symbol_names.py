"""Host tests (ASan/UBSan) for the kept names of system symbols: runtime/linux-ui-observer/fl_symbol_names.h (the table), symbol_names.m
(where it finds Apple's function, and that the runner builds it in) and fl_entry_detour in entry_patch.h (the branch it puts there).

1. The table: one entry for each symbol and language, the first answer stays, "no answer" is kept too, a full table keeps what it has,
   and many threads at once get the same entry.
2. The function is found in the framework's own symbol table, and in no other image.
3. The branch, run on an arm64 host: calls arrive in the new function, the old one still works, another entry is left as it was.
On a phone only: that the names are Apple's (FROSTLINE_SYMBOL_NAMES=check), and what a look costs."""

import platform
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBS = REPO / "runtime" / "linux-ui-observer"
SOURCE = (OBS / "symbol_names.m").read_text()

EXPECT = r"""
#include <stdio.h>
static int failed;
#define EXPECT(what) do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)
"""

TABLE = (
    EXPECT
    + r"""
#include "fl_symbol_names.h"
static char answers[8][400];
static const void *at[8][400];
static void *work(void *arg) {
    long me = (long)arg;
    char name[16];
    for (int i = 0; i < 400; i++) {
        snprintf(name, sizeof name, "t%d", i);
        const struct fl_name *n = fl_name_find("en", name);
        if (!n) {
            fl_name_keep("en", name, &answers[me][i]);
            n = fl_name_find("en", name);
        }
        at[me][i] = n ? n->answer : NULL;
    }
    return NULL;
}
int main(void) {
    char a, b;
    EXPECT(!fl_name_find("en", "star"));
    EXPECT(fl_name_keep("en", "star", &a) && fl_name_find("en", "star")->answer == &a);
    EXPECT(!fl_name_keep("en", "star", &b) && fl_name_find("en", "star")->answer == &a);   /* the first answer stays */
    EXPECT(!fl_name_find("de", "star") && fl_name_keep("de", "star", &b));
    EXPECT(fl_name_find("de", "star")->answer == &b && fl_name_find("en", "star")->answer == &a);
    EXPECT(!fl_name_find("ens", "tar") && !fl_name_find("e", "nstar") && !fl_name_find("en", "sta"));   /* where one name ends counts */
    EXPECT(fl_name_keep("en", "none", NULL) && fl_name_find("en", "none") && !fl_name_find("en", "none")->answer);
    EXPECT(fl_name_keep("", "", &a) && fl_name_find("", "")->answer == &a);
    pthread_t t[8];
    for (long i = 0; i < 8; i++) pthread_create(&t[i], NULL, work, (void *)i);
    for (int i = 0; i < 8; i++) pthread_join(t[i], NULL);
    for (int i = 0; i < 400; i++) EXPECT(at[0][i]);
    for (int i = 1; i < 8; i++) EXPECT(!memcmp(at[0], at[i], sizeof at[0]));
    char name[16];
    int kept = 0;
    for (int i = 0; i < FL_NAMES; i++) {
        snprintf(name, sizeof name, "%d", i);
        kept += fl_name_keep("en", name, &a);
    }
    EXPECT(kept == FL_NAMES - 404 && fl_names == FL_NAMES);
    EXPECT(!fl_name_keep("en", "one more", &a) && !fl_name_find("en", "one more") && fl_name_find("en", "star")->answer == &a);
    return failed;
}
"""
)

# The parts of <mach-o/loader.h> and <mach-o/nlist.h> that the search reads, and an image of one page for it.
IMAGE = (
    EXPECT
    + r"""
#include <stdint.h>
#include <string.h>
enum { LC_SYMTAB = 2, LC_ID_DYLIB = 13, LC_SEGMENT_64 = 25, N_STAB = 0xe0, N_TYPE = 0x0e, N_SECT = 0x0e, N_EXT = 1 };
struct mach_header_64 { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
struct dylib_command { uint32_t cmd, cmdsize; struct { struct { uint32_t offset; } name; uint32_t timestamp, current, compatible; } dylib; };
struct symtab_command { uint32_t cmd, cmdsize, symoff, nsyms, stroff, strsize; };
struct segment_command_64 { uint32_t cmd, cmdsize; char segname[16]; uint64_t vmaddr, vmsize, fileoff, filesize; int32_t maxprot, initprot; uint32_t nsects, flags; };
struct nlist_64 { union { uint32_t n_strx; } n_un; uint8_t n_type, n_sect; uint16_t n_desc; uint64_t n_value; };
@FRAMEWORK@
@SEARCH@
static _Alignas(8) char image[4096];
/* vmaddr 0x10000, linked data at file offset 2048 and 0x4000 further in memory than in the file */
static void *search(const char *name, const char *symbol, int type) {
    memset(image, 0, sizeof image);
    struct mach_header_64 *h = (void *)image;
    h->ncmds = 3;
    struct dylib_command *id = (void *)(h + 1);
    id->cmd = LC_ID_DYLIB; id->cmdsize = 256; id->dylib.name.offset = sizeof *id;
    strcpy((char *)(id + 1), name);
    struct symtab_command *t = (void *)((char *)id + 256);
    *t = (struct symtab_command){LC_SYMTAB, sizeof *t, 2048, 2, 2048 + 2 * sizeof(struct nlist_64), 256};
    struct segment_command_64 *e = (void *)(t + 1);
    e->cmd = LC_SEGMENT_64; e->cmdsize = sizeof *e; e->vmaddr = 0x14000 + 2048; e->fileoff = 2048;
    strcpy(e->segname, "__LINKEDIT");
    struct nlist_64 *n = (void *)(image + 2048);
    n[0] = (struct nlist_64){{1}, N_SECT | N_EXT, 1, 0, 0x10010};
    n[1] = (struct nlist_64){{8}, (uint8_t)type, 1, 0, 0x10020};
    strcpy((char *)(n + 2) + 1, "_other");
    strcpy((char *)(n + 2) + 8, symbol);
    return in_framework(h, (intptr_t)image - 0x14000);
}
int main(void) {
    static const char symbol[] = "_AXSSAccessibilityDescriptionForSymbolName";
    EXPECT(search(framework, symbol, N_SECT | N_EXT) == (void *)((uintptr_t)image - 0x14000 + 0x10020));
    EXPECT(!search("/System/Library/Frameworks/Other.framework/Other", symbol, N_SECT | N_EXT));
    EXPECT(!search("", symbol, N_SECT | N_EXT));
    EXPECT(!search(framework, "_AXSSAccessibilityDescriptionForSymbolNames", N_SECT | N_EXT));
    EXPECT(!search(framework, symbol, N_EXT));   /* asked for by the image, not in it */
    EXPECT(!search(framework, symbol, N_STAB | N_SECT));
    return failed;
}
"""
)

BRANCH = (
    EXPECT
    + r"""
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "entry_patch.h"
/* Apple's entry, then an answer that needs what the entry saved */
__asm__(".text\n.p2align 4\n.globl sum\nsum:\n"
        "stp x24, x23, [sp, #-0x40]!\nstp x22, x21, [sp, #0x10]\nstp x20, x19, [sp, #0x20]\nstp x29, x30, [sp, #0x30]\n"
        "mov x19, x0\nmov x20, x1\nadd x0, x19, x20\n"
        "ldp x29, x30, [sp, #0x30]\nldp x20, x19, [sp, #0x20]\nldp x22, x21, [sp, #0x10]\nldp x24, x23, [sp], #0x40\nret\n"
        ".globl jumps\njumps:\nstp x29, x30, [sp, #-0x10]!\nldp x29, x30, [sp], #0x10\nadd x0, x0, x1\nret\n");
long sum(long, long), jumps(long, long);
static void *real;
static int seen;
static long mine(long a, long b) { seen++; return ((long (*)(long, long))real)(a, b) * 10; }
int main(void) {
    long (*volatile call)(long, long) = sum, (*volatile other)(long, long) = jumps;
    EXPECT(call(1, 2) == 3);
    EXPECT(!fl_entry_detour((void *)call, (void *)mine, &real));
    EXPECT(call(1, 2) == 30 && seen == 1 && ((long (*)(long, long))real)(4, 5) == 9);
    void *none = NULL;
    EXPECT(fl_entry_detour((void *)other, (void *)mine, &none) && !none && other(1, 2) == 3 && seen == 1);
    EXPECT(fl_entry_detour(NULL, (void *)mine, &none) && !none);
    return failed;
}
"""
)


def cut(pattern: str) -> str:
    """The one piece of symbol_names.m that PATTERN names, as it is written there."""
    found = re.findall(pattern, SOURCE, re.S | re.M)
    assert len(found) == 1, pattern
    return found[0]


@unittest.skipUnless(shutil.which("cc") or shutil.which("clang"), "no C compiler")
class SymbolNames(unittest.TestCase):
    maxDiff = None

    def run_program(self, source: str) -> str:
        clang = shutil.which("clang")
        with tempfile.TemporaryDirectory() as d:
            program = Path(d) / "t.c"
            program.write_text(source)
            built = subprocess.run(
                [
                    clang or "cc",
                    "-std=gnu11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-g",
                    "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all",
                    # clang reads the word before a function it calls by address: before the moved entry there is no page
                    *(["-fno-sanitize=function"] if clang else []),
                    "-I",
                    str(OBS),
                    str(program),
                    "-o",
                    f"{d}/t",
                    "-lpthread",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(built.returncode, 0, built.stderr[-3000:])
            ran = subprocess.run(
                [f"{d}/t"],
                capture_output=True,
                text=True,
                timeout=120,
                env={"ASAN_OPTIONS": "detect_leaks=0"},
            )  # the entries stay for good
            return (
                ""
                if ran.returncode == 0
                else ran.stdout + ran.stderr[-3000:] + f"exit {ran.returncode}"
            )

    def test_one_answer_for_each_symbol_and_language(self) -> None:
        self.assertEqual(self.run_program(TABLE), "")

    def test_the_function_is_found_in_its_own_framework_only(self) -> None:
        program = IMAGE.replace(
            "@FRAMEWORK@", cut(r"^static const char framework\[\][^\n]*$")
        ).replace("@SEARCH@", cut(r"^static void \*in_framework\(.*?^\}$"))
        self.assertEqual(self.run_program(program), "")

    @unittest.skipUnless(platform.machine() in ("aarch64", "arm64"), "arm64 code")
    def test_the_branch_leaves_the_function_usable(self) -> None:
        self.assertEqual(self.run_program(BRANCH), "")

    def test_no_lock_is_held_while_apple_s_function_runs(self) -> None:
        # the lock is the table's own, and none of its three steps calls out
        self.assertNotIn("pthread", SOURCE)
        table = (OBS / "fl_symbol_names.h").read_text()
        locked = re.findall(r"pthread_mutex_lock\(.*?pthread_mutex_unlock", table, re.S)
        self.assertEqual(len(locked), 2)
        for part in locked:
            called = set(re.findall(r"\b(\w+)\(", part))
            self.assertLessEqual(
                called,
                {"pthread_mutex_lock", "fl_name_in", "fl_name_row", "if"},
            )

    def test_the_runner_builds_it_into_the_libraries_a_look_asks(self) -> None:
        run = (REPO / "runtime/app-runner/run.py").read_text()
        self.assertIn("observer_o2('symbol-names-compile', 'symbol_names.m')", run)
        # and into the library of the app under a UI test: that it is linked there is test_app_code_pieces.py's to see
        self.assertIn("APP_SCREEN_PIECES = {'symbol_names.m': [", run)
        self.assertIn('getenv("FROSTLINE_SYMBOL_NAMES")', SOURCE)


if __name__ == "__main__":
    unittest.main()
