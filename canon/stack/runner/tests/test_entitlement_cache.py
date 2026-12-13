"""Host tests (ASan/UBSan) for the app-side entitlement cache in runtime/demoapp-launch/diag_hooks.m.

The regression: CFPreferences calls xpc_copy_entitlement_for_self once per preferences domain, and each call reads the
entitlement blob and parses the whole entitlement plist again. MEASURED 12-13 on a lab: 17 % of Settings' main thread
between scene connect and its first frame, 0.27 CPU-s per launch.

The block between FL_ENT_CACHE_BEGIN and FL_ENT_CACHE_END is compiled with stub xpc objects (a refcounted value):
1. One real call per key, present or absent; every later call is answered from the cache.
2. Callers own what they get: each answer is a fresh copy, so releasing or changing it never touches the cache (ASan).
3. Eight threads on ten keys: every answer right, hits + misses = calls, at most one cached entry per key.
4. A full table still answers right (uncached) and leaks nothing.
5. After fork the child's lock is free even if the parent held it.
6. Wiring: the hook is in the rebind table and answers through the cache.
No Apple headers."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SRC = REPO / 'runtime' / 'demoapp-launch' / 'diag_hooks.m'

PRELUDE = r'''
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
typedef pthread_mutex_t os_unfair_lock;
#define OS_UNFAIR_LOCK_INIT ((pthread_mutex_t)PTHREAD_MUTEX_INITIALIZER)   /* a compound literal, as on Darwin */
#define os_unfair_lock_lock pthread_mutex_lock
#define os_unfair_lock_unlock pthread_mutex_unlock
'''

PROGRAM = r'''
struct obj { int refs; char text[32]; };
static atomic_int real_calls[128], live;
static const char *keys[] = {"k0","k1","k2","k3","k4","k5","k6","k7","k8","k9"};
static int key_index(const char *k) { return atoi(k + 1); }
static void *real(const char *key) {   /* odd keys are absent */
    atomic_fetch_add(&real_calls[key_index(key)], 1);
    if (key_index(key) % 2) return NULL;
    struct obj *o = calloc(1, sizeof *o); o->refs = 1; snprintf(o->text, sizeof o->text, "value-%s", key);
    atomic_fetch_add(&live, 1); return o;
}
static void *copy(void *v) {
    struct obj *o = calloc(1, sizeof *o), *s = v; o->refs = 1; memcpy(o->text, s->text, sizeof o->text);
    atomic_fetch_add(&live, 1); return o;
}
static void release(void *v) { struct obj *o = v; if (--o->refs == 0) { memset(o, 0x5a, sizeof *o); free(o); atomic_fetch_sub(&live, 1); } }
static int failed;
#define EXPECT(c) do { if (!(c)) { printf("line %d: %s\n", __LINE__, #c); failed = 1; } } while (0)

static int check(const char *key) {   /* one call as a caller makes it: read, scribble, release */
    struct obj *o = fl_entitlement_lookup(key);
    int ok;
    if (key_index(key) % 2) ok = o == NULL;
    else { char want[32]; snprintf(want, sizeof want, "value-%s", key); ok = o && !strcmp(o->text, want);
           if (o) { strcpy(o->text, "scribbled"); release(o); } }
    return ok;
}
static void *worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 5000; i++) if (!check(keys[i % 10])) { failed = 1; break; }
    return NULL;
}
int main(void) {
    real_xpc_copy_entitlement_for_self = real; fl_ent_xpc_copy = copy; fl_ent_xpc_release = release;
    for (int i = 0; i < 100; i++) { EXPECT(check("k0")); EXPECT(check("k1")); }
    EXPECT(real_calls[0] == 1); EXPECT(real_calls[1] == 1);
    EXPECT(fl_ent_misses == 2 && fl_ent_hits == 198);

    pthread_t t[8];
    for (int i = 0; i < 8; i++) pthread_create(&t[i], NULL, worker, NULL);
    for (int i = 0; i < 8; i++) pthread_join(t[i], NULL);
    EXPECT(fl_ent_hits + fl_ent_misses == 200 + 8 * 5000);
    EXPECT(fl_nents == 10);
    for (int k = 0; k < 10; k++) EXPECT(real_calls[k] >= 1 && real_calls[k] <= 8);
    for (unsigned i = 0; i < fl_nents; i++) for (unsigned j = i + 1; j < fl_nents; j++) EXPECT(strcmp(fl_ents[i].key, fl_ents[j].key));
    EXPECT(live == 5);   /* only the cache's own copies of the five present keys */

    char name[8];
    for (int k = 10; k < 128; k += 2) { snprintf(name, sizeof name, "k%d", k); EXPECT(check(name)); EXPECT(check(name)); }
    EXPECT(fl_nents == FL_ENT_SLOTS);
    EXPECT(real_calls[126] == 2);   /* past the table: answered, not cached */
    EXPECT(live == 5 + (FL_ENT_SLOTS - 10));   /* the cached copies of the present keys, nothing of the uncached */

    fl_ent_prefork();   /* fork while the lock is held: the child starts with it free */
    fl_ent_postfork_child();
    EXPECT(check("k2"));

    if (!failed) puts("entitlement cache ok");
    return failed;
}
'''


def cc() -> str | None:
    return shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')


def cache_block() -> str:
    src = SRC.read_text()
    start = src.index('// FL_ENT_CACHE_BEGIN')
    return src[src.index('\n', start) + 1:src.index('// FL_ENT_CACHE_END', start)]


class Cache(unittest.TestCase):
    def test_cache(self) -> None:
        c = cc()
        if not c:
            self.skipTest('no host C compiler')
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(PRELUDE + cache_block() + PROGRAM)
            b = subprocess.run([c, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g', '-pthread',
                                '-fsanitize=address,undefined', '-fno-sanitize-recover=all', str(src), '-o', str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(b.returncode, 0, b.stderr)
            r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('entitlement cache ok', r.stdout)


class Wiring(unittest.TestCase):
    def test_hook_answers_through_the_cache(self) -> None:
        src = SRC.read_text()
        self.assertIn('{"xpc_copy_entitlement_for_self", (void *)fl_xpc_copy_entitlement_for_self, '
                      '(void **)&real_xpc_copy_entitlement_for_self}', src)
        start = src.index('static fl_xpc_object_t fl_xpc_copy_entitlement_for_self(const char *key) {')
        body = src[start:src.index('\n}\n', start)]
        self.assertIn('return fl_entitlement_lookup(key);', body)
        self.assertIn('pthread_atfork(fl_ent_prefork, fl_ent_postfork_parent, fl_ent_postfork_child);', src)


if __name__ == '__main__':
    unittest.main()
