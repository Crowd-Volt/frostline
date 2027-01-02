"""Calls of iOS's own libraries sent elsewhere where all of them share one table of imported functions, as in iOS 27's cache
(runtime/linux-ui-observer/shared_slots.h): the shared entry for every library, or one library's own stubs.

Built here with the host's compiler over libraries made in memory. On an arm64 host the changed stubs are called as well. Nothing is launched.
Run: python3 -m unittest canon/stack/runner/tests/test_shared_slots.py"""
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
sys.path.insert(0, str(HERE))
from fake_macho import LIBRARY_C, LOADER_H   # noqa: E402

PROGRAM = r'''
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "linux-ui-observer/shared_slots.h"
''' + LIBRARY_C + r'''
enum { SLIDE = 0x4000, PAGES = 4 };
static int first(void) { return 1; }
static int second(void) { return 2; }
static int other(void) { return 3; }
static int ours(void) { return 10; }
static int ours_too(void) { return 20; }
static const char *name(void *p) { return p == first ? "first" : p == second ? "second" : p == other ? "other" : p == ours ? "ours" : p == ours_too ? "ours_too" : "?"; }
static struct library a, b;
static uint32_t *code_a, *code_b;
static void **table;
static void show(const char *what) {
    printf("%s: table %s %s %s;", what, name(table[0]), name(table[1]), name(table[2]));
    for (int k = 0; k < 2; k++) {
        printf(k ? "; b" : " a");
        for (int i = 0; i < 3; i++) printf(" %s", name(*library_reads(k ? code_b : code_a, i)));
    }
#ifdef __aarch64__
    if (getenv("CALL")) {
        printf("; called");
        for (int k = 0; k < 2; k++) for (int i = 0; i < 3; i++) printf(" %d", ((int (*)(void))(uintptr_t)&(k ? code_b : code_a)[3 * i])());
    }
#endif
    printf("\n");
}
int main(int argc, char **argv) {
    size_t page = (size_t)getpagesize();
    char *room = mmap(0, PAGES * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    code_a = (uint32_t *)room; code_b = (uint32_t *)(room + page + page - 16); table = (void **)(room + 3 * page);   /* b's second stub lies on two pages */
    table[0] = (void *)first; table[1] = (void *)second; table[2] = (void *)other;
    uint32_t flags = argc > 2 && !strcmp(argv[2], "app") ? 0 : MH_DYLIB_IN_CACHE;
    int own = argc > 2 && !strcmp(argv[2], "own");
    library_make(&a, own, flags, code_a, table, 3, SLIDE); library_make(&b, own, flags, code_b, table, 3, SLIDE);
    if (argc > 2 && !strcmp(argv[2], "other-stubs")) a.stubs.reserved2 = 16;
    if (argc > 2 && !strcmp(argv[2], "weak")) for (struct library *l = &a; l; l = l == &a ? &b : 0) {   /* two entries of its own beside the shared table */
        memcpy(l->got.sectname, "__weak_got", 11); l->got.flags = S_NON_LAZY_SYMBOL_POINTERS; l->got.addr += page; l->got.size = 16;
    }
    mprotect(room, 3 * page, PROT_READ | PROT_EXEC); mprotect(table, page, PROT_READ);
    const struct mach_header *ha = (const struct mach_header *)&a, *hb = (const struct mach_header *)&b;
    if (!strcmp(argv[1], "entry")) {
        void *from[] = {(void *)first, 0, (void *)other}, *to[] = {(void *)ours, (void *)ours_too, (void *)ours_too};
        int n = fl_shared_rebind(ha, SLIDE, from, to, 3), m = fl_shared_rebind(hb, SLIDE, from, to, 3);
        printf("changed %d %d\n", n, m);
    } else {
        int n = fl_stubs_rebind(ha, SLIDE, (void *)second, (void *)ours), m = fl_stubs_rebind(hb, SLIDE, (void *)first, (void *)ours);
        int k = fl_stubs_rebind(hb, SLIDE, (void *)second, (void *)ours_too), z = fl_stubs_rebind(hb, SLIDE, (void *)second, (void *)ours) + fl_stubs_rebind(ha, SLIDE, 0, (void *)ours);
        printf("changed %d %d %d %d\n", n, m, k, z);
    }
    show("after");
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class SharedSlots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory(prefix='shared-slots-')
        cls.addClassCleanup(scratch.cleanup)
        cls.tool = Path(scratch.name) / 'tool'
        (cls.tool.parent / 'mach-o').mkdir()
        (cls.tool.parent / 'mach-o/loader.h').write_text(LOADER_H)
        (cls.tool.parent / 'tool.c').write_text(PROGRAM)
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-I', str(cls.tool.parent), '-I', str(RUNTIME), '-o', str(cls.tool), str(cls.tool.parent / 'tool.c')], check=True)

    def said(self, *args: str) -> list[str]:
        env = {'CALL': '1'} if platform.machine() == 'aarch64' else {}
        return subprocess.run([str(self.tool), *args], env=env, capture_output=True, text=True, check=True).stdout.splitlines()

    def assert_after(self, line: str, table: str, a: str, b: str, called: str):
        want = 'after: table %s; a %s; b %s' % (table, a, b)
        self.assertEqual(line, want + ('; called ' + called if platform.machine() == 'aarch64' else ''))

    def test_the_shared_entry_changes_for_every_library(self):
        changed, after = self.said('entry')
        self.assertEqual(changed, 'changed 2 0')   # the second library reads the entries the first one led to
        self.assert_after(after, 'ours second ours_too', 'ours second ours_too', 'ours second ours_too', '10 2 20 10 2 20')

    def test_one_librarys_calls_change_and_nobody_elses(self):
        changed, after = self.said('stubs')
        self.assertEqual(changed, 'changed 1 1 1 0')   # a second time there is nothing left to change
        self.assert_after(after, 'first second other', 'first ours other', 'ours ours_too other', '1 10 3 10 20 3')

    def test_a_few_weak_entries_are_no_table_of_a_librarys_own(self):
        """304 libraries of iOS 27.2 have a __weak_got beside the shared table, Swift's concurrency among them: every sleep returned at once."""
        self.assertEqual((self.said('entry', 'weak'), self.said('stubs', 'weak')), (self.said('entry'), self.said('stubs')))
        self.assertEqual(self.said('stubs', 'weak')[0], 'changed 1 1 1 0')

    def test_a_library_with_its_own_table_and_an_apps_code_are_left_alone(self):
        for kind in ('own', 'app'):
            for way, nothing in (('entry', 'changed 0 0'), ('stubs', 'changed 0 0 0 0')):
                with self.subTest(kind=kind, way=way):
                    changed, after = self.said(way, kind)
                    self.assertEqual(changed, nothing)
                    self.assert_after(after, 'first second other', 'first second other', 'first second other', '1 2 3 1 2 3')

    def test_stubs_of_another_form_are_left_alone(self):
        changed, after = self.said('stubs', 'other-stubs')
        self.assertEqual(changed, 'changed 0 1 1 0')
        self.assert_after(after, 'first second other', 'first second other', 'ours ours_too other', '1 2 3 10 20 3')

    def test_a_thread_never_meets_half_of_a_changed_stub(self):
        """A stub is two words that belong together: the first one waits on itself while the second is changed. Only a thread that arrives at
        that moment would see it, so the order of the writes is read here."""
        text = (RUNTIME / 'linux-ui-observer/shared_slots.h').read_text().split('static int fl_stubs_rebind(')[1]
        writes = re.findall(r'FL_ENTRY_(STORE32|FLUSH)\((stub(?: \+ 1)?), ([^)]+)\);', text)
        self.assertEqual(writes, [('STORE32', 'stub', 'FL_ENTRY_B_SELF'), ('FLUSH', 'stub', '4'), ('STORE32', 'stub + 1', 'words[1]'),
                                  ('FLUSH', 'stub + 1', '4'), ('STORE32', 'stub', 'words[0]'), ('FLUSH', 'stub', '4')])
        self.assertIn('0x14000000', (RUNTIME / 'linux-ui-observer/entry_patch.h').read_text())   # b .

    def test_every_part_that_rewrites_a_librarys_table_knows_the_shared_one(self):
        """A part that goes through a library's own table alone does nothing on iOS 27, and nobody hears of it."""
        found, missing = [], []
        # What is not in Apple's cache has its table on every iOS: the first looks at the service's own program alone, the second at the app's own parts
        outside = {'system_power.h': 'MH_EXECUTE', 'haptics.m': 'strncmp(path, home'}
        by_itself = 'indium-metal'   # Metal's own function leads to our layer there (fl_metal_entry.h); a page's WebGL (fl_webgl.h) is not on iOS 27 yet
        for path in sorted(p for x in ('*.m', '*.c', '*.h', '*.mm') for p in RUNTIME.rglob(x)):
            text = path.read_text(errors='replace')
            code = re.sub(r'//[^\n]*|/\*.*?\*/', '', text, flags=re.S)
            if not re.search(r'"__got"|\bS_NON_LAZY_SYMBOL_POINTERS\b', code) or 'test' in path.name or path.name == 'shared_slots.h' or path.parent.name == by_itself:
                continue
            found.append(path.name)
            if path.name in outside:
                self.assertIn(outside[path.name], code)
            elif not re.search(r'\bfl_(shared|stubs)_rebind\(', code):
                missing.append(str(path.relative_to(RUNTIME)))
        self.assertLessEqual({'job_identity.c', 'gl_texture_limit.m'}, set(found))
        self.assertEqual(missing, [])

    def test_the_log_hooks_change_the_shared_entries_where_a_library_has_none(self):
        """diag_hooks.m aims the stubs of one question by itself, so the test above does not see when its other hooks reach nothing."""
        body = (RUNTIME / 'app-runner/diag_hooks.m').read_text().split('    if (!slots) {\n', 1)[1].split('\n    }\n', 1)[0]
        self.assertIn('to[r] = fl_rebinds[r].hook;', body)
        self.assertIn('\n        slots = (unsigned long)fl_shared_rebind(mh, slide, from, to, (int)FL_NREBIND);\n', body)


if __name__ == '__main__':
    unittest.main()
