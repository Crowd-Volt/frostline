"""Host tests (ASan/UBSan, with mutation checks) for iosurface_ledger.h, the holders of each surface on
com.apple.IOSurface.Remote (iosurface_remote.c), and for the server's use of it (metal-batch-15).

1. Rows: a create or lookup adds a reference for the caller's pid, a release or a closed connection takes them back; a pid
   with no reference is not a holder; pid <= 0 never is.
2. Only the use-count methods (15/16/17, 22-25) need a holder; every other method is unchanged.
3. The guard cut verbatim from iosurface_remote.c's handle(): a non-holder gets the unknown-id error and no surface state,
   the holder gets through.
4. Mutation: removing each guard in a copy of the header, or in the cut guard, makes the test program fail.
5. The server keeps the rows with its per-connection references (create, release, connection gone, surface freed).
On a lab only: a second process sending 15/16/17 for a surface it never looked up is refused (DESIGN-iosurface-oneway-use.md)."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'iosurface_ledger.h'
SERVER = HERE.parent / 'iosurface_remote.c'

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "iosurface_ledger.h"
static int failed;
#define EXPECT(got, want) do { long g_ = (long)(got); if (g_ != (long)(want)) { printf("line %d: %ld, want %ld\n", __LINE__, g_, (long)(want)); failed = 1; } } while (0)

/* the server's guard, cut from handle() (GUARD below) */
#define LOG(...) ((void)0)
#define IOS_NOT_FOUND 0xe00002f0ULL
struct surf { uint32_t id; struct iosl_holders holders; };
static int fake_pid;
static int conn_pid(void *c) { (void)c; return fake_pid; }
static uint64_t guard(uint64_t method, struct surf *s, int *kept) {
    void *conn = NULL; uint64_t err = 0;
    (void)conn;
    GUARD
    *kept = s != NULL; return err;
out:
    *kept = s != NULL; return err;
}

int main(void) {
    struct iosl_holders h = {0};
    EXPECT(iosl_holds(&h, 100), 0);
    EXPECT(iosl_ref(&h, 100, 1), 1);                  /* a create */
    EXPECT(iosl_holds(&h, 100), 1);
    EXPECT(iosl_holds(&h, 200), 0);
    EXPECT(iosl_ref(&h, 100, 1), 2);                  /* a lookup on a second connection of the same process */
    EXPECT(iosl_ref(&h, 200, 1), 1);
    EXPECT(iosl_ref(&h, 300, 1), 1);                  /* grows past the first allocation */
    EXPECT(h.n, 3);
    EXPECT(iosl_ref(&h, 100, -1), 1); EXPECT(iosl_holds(&h, 100), 1);
    EXPECT(iosl_ref(&h, 100, -1), 0); EXPECT(iosl_holds(&h, 100), 0);   /* its last release */
    EXPECT(h.n, 2);
    EXPECT(iosl_holds(&h, 200), 1); EXPECT(iosl_holds(&h, 300), 1);    /* the others keep their rows */
    EXPECT(iosl_ref(&h, 200, -5), 0); EXPECT(iosl_holds(&h, 200), 0);   /* a closed connection with more than the row */
    EXPECT(iosl_ref(&h, 400, -1), 0); EXPECT(h.n, 1);                  /* a release from a non-holder makes no row */
    EXPECT(iosl_ref(&h, 0, 1), -1); EXPECT(iosl_ref(&h, -1, 1), -1);
    EXPECT(iosl_holds(&h, 0), 0); EXPECT(iosl_holds(&h, -1), 0); EXPECT(h.n, 1);
    EXPECT(iosl_holds(NULL, 300), 0); EXPECT(iosl_ref(NULL, 300, 1), -1);
    iosl_free(&h); EXPECT(h.n, 0); EXPECT(iosl_holds(&h, 300), 0);
    /* rows the server never makes (a pid <= 0, a row at 0) still hold nothing */
    struct iosl_holder odd[3] = {{-1, 3}, {0, 2}, {500, 0}};
    struct iosl_holders oh = {odd, 3, 3};
    EXPECT(iosl_holds(&oh, -1), 0); EXPECT(iosl_holds(&oh, 0), 0); EXPECT(iosl_holds(&oh, 500), 0);

    /* exactly 15, 16, 17 and 22-25 need a holder */
    for (uint64_t m = 0; m < 130; m++) EXPECT(iosl_holder_method(m), m == 15 || m == 16 || m == 17 || (m >= 22 && m <= 25));
    EXPECT(iosl_holder_method(15 + (1ull << 32)), 0);

    /* the guard from handle() */
    struct surf s = {0x51000, {0}};
    iosl_ref(&s.holders, 100, 1);
    int kept;
    fake_pid = 200;
    for (uint64_t m = 15; m <= 25; m++) {
        if (m >= 18 && m <= 21) continue;
        EXPECT(guard(m, &s, &kept), IOS_NOT_FOUND); EXPECT(kept, 0);   /* no state for a non-holder either */
    }
    EXPECT(guard(4, &s, &kept), 0); EXPECT(kept, 1);   /* lock: unchanged by this guard */
    fake_pid = 100;
    for (uint64_t m = 15; m <= 25; m++) { EXPECT(guard(m, &s, &kept), 0); EXPECT(kept, 1); }
    EXPECT(guard(17, NULL, &kept), 0);                 /* no surface: handled before (unknown id) */
    iosl_free(&s.holders);
    if (!failed) printf("ledger ok\n");
    return failed;
}
'''


def cut_guard(src):
    m = re.search(r'\n(    /\* metal-batch-15: use counts only for a process that holds the surface.*?\n    \}\n)', src, re.S)
    if not m:
        raise AssertionError('holder guard not found in handle()')
    return m.group(1)


def cc():
    for name in ('cc', 'clang', 'gcc'):
        if shutil.which(name):
            return name
    return None


class LedgerTest(unittest.TestCase):
    def build_run(self, header_text, guard_text):
        compiler = cc()
        if not compiler:
            self.skipTest('no host C compiler')
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'iosurface_ledger.h').write_text(header_text)
            (d / 'guard.inc').write_text(guard_text)
            prog = PROGRAM.replace('    GUARD\n', '#include "guard.inc"\n')
            (d / 't.c').write_text(prog)
            b = subprocess.run([compiler, '-std=c11', '-Wall', '-Werror', '-Wno-unused-label', '-Wno-unused-function', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', str(d), str(d / 't.c'), '-o', str(d / 't')],
                               capture_output=True, text=True, timeout=120)
            if b.returncode:
                return 'build', b.stderr[-2000:]
            r = subprocess.run([str(d / 't')], capture_output=True, text=True, timeout=60)
            return r.returncode, r.stdout + r.stderr

    def test_ledger_and_guard(self):
        rc, out = self.build_run(HEADER.read_text(), cut_guard(SERVER.read_text()))
        self.assertEqual(rc, 0, out)
        self.assertIn('ledger ok', out)

    def test_mutations_fail(self):
        header, guard = HEADER.read_text(), cut_guard(SERVER.read_text())
        mutations = {
            'pid > 0 in find': (header.replace('h && pid > 0 && i < h->n', 'h && i < h->n'), guard),
            'pid <= 0 in ref': (header.replace('if (!h || pid <= 0) return -1;', 'if (!h) return -1;'), guard),
            'refs > 0 in holds': (header.replace('return r && r->refs > 0;', 'return r != NULL;'), guard),
            'row removed at 0': (header.replace('if (refs <= 0) { *r = h->row[--h->n]; return 0; }', 'if (refs <= 0) refs = 0;'), guard),
            'method set': (header.replace('(m >= 22 && m <= 25)', '(m >= 22 && m <= 24)'), guard),
            'method 17': (header.replace('m == 17 || ', ''), guard),
            'guard holds': (header, guard.replace('!iosl_holds(&s->holders, conn_pid(conn))', '0')),
            'guard drops state': (header, guard.replace('s = NULL; goto out;', 'goto out;')),
            'guard error': (header, guard.replace('err = IOS_NOT_FOUND;', '')),
        }
        for name, (h, g) in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(h + g, header + guard, 'mutation did not apply: ' + name)
                rc, out = self.build_run(h, g)
                self.assertEqual(rc, 1, 'mutation not caught by an expectation: %s\n%s' % (name, out))

    def test_server_keeps_rows_with_references(self):
        src = SERVER.read_text()
        self.assertIn('#include "iosurface_ledger.h"', src)
        conn_ref = re.search(r'static void conn_ref\(.*?\n\}', src, re.S).group(0)
        self.assertIn('iosl_ref(&s->holders, conn_pid(c), delta);', conn_ref)
        gone = re.search(r'static void conn_gone\(.*?\n\}', src, re.S).group(0)
        self.assertIn('int pid = conn_pid(c);', gone)
        # the closed connection's references leave the rows before the surfaces can be freed
        self.assertLess(gone.index('iosl_ref(&s->holders, pid, -(long)(intptr_t)vs[i]);'), gone.index('surf_unref(s)'))
        self.assertLess(gone.index('int pid = conn_pid(c);'), gone.index('xpc_connection_set_context(c, NULL);'))
        unref = re.search(r'static void surf_unref\(.*?\n\}', src, re.S).group(0)
        self.assertIn('iosl_free(&s->holders);', unref)
        handle = re.search(r'static void handle\(.*?\nout:', src, re.S).group(0)
        # the guard runs before any method is served, after the unknown-id answer
        self.assertLess(handle.index('if (method > 2 && !s && method != 3)'), handle.index('iosl_holder_method(method)'))
        self.assertLess(handle.index('iosl_holder_method(method)'), handle.index('switch (method)'))
        # the per-connection context is the struct everywhere (no bare dictionary context left)
        self.assertNotIn('CFMutableDictionaryRef refs = xpc_connection_get_context', src)
        self.assertNotIn('xpc_connection_set_context(c, (void *)CFDictionaryCreateMutable', src)
        # a release drops only a reference the releasing connection holds
        release = handle[handle.index('case 3:'):handle.index('case 4:')]
        self.assertLess(release.index('if (s && !conn_holds_ref(conn, s->id))'), release.index('conn_ref(conn, s, -1)'))
        self.assertIn('s = NULL; break; }   /* answered as a release of an unknown id', release)
        self.assertNotIn('IOS_NOT_FOUND', release)
        holds = re.search(r'static int conn_holds_ref\(.*?\n\}', src, re.S).group(0)
        self.assertIn('> 0;', holds)


if __name__ == '__main__':
    unittest.main()
