"""A service of iOS's ends when it has nothing to do, as launchd lets it (runtime/linux-uikit-mark/job_idle_end.h), and comes back with the next message.

Built here with the host's compiler beside a libxpc of the test's own: a table with the pointer to proc_set_dirty, the count of open transactions and
xpc_transaction_try_exit_clean as iOS 26.5's libxpc has them. Host-only; nothing is launched. What the phone does is service-probe/check.py's.
Run: python3 -m unittest canon/stack/runner/tests/test_job_idle_end.py"""
import ast
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
PART = RUNTIME / 'linux-uikit-mark/job_idle_end.h'
RUN = RUNTIME / 'app-runner/run.py'
sys.path.insert(0, str(HERE))
from fake_macho import LIBRARY_C, LOADER_H   # noqa: E402
from test_apps_first_teardown import LAUNCHER, function, run_c   # noqa: E402

HEADERS = {
    'mach-o/loader.h': LOADER_H,
    'mach-o/getsect.h': '#include <stdint.h>\n#include <mach-o/loader.h>\nuint8_t *getsectiondata(const struct mach_header_64 *, const char *, const char *, unsigned long *);\n',
    'mach-o/dyld.h': '#include <stdint.h>\n#include <mach-o/loader.h>\nvoid _dyld_register_func_for_add_image(void (*)(const struct mach_header *, intptr_t));\n',
}
# The service: argv is what happens to it, one word each: open, close, wait:MS, ask (100 questions of 1 ms, one each 100 ms).
SERVICE = r'''
#define _GNU_SOURCE
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "linux-ui-observer/stub_slot.h"
''' + LIBRARY_C + r'''
static struct library libobjc, libxpc;
#define HEAD(l) ((const struct mach_header *)(const void *)&(l).head)
static const char *fl_image_install_name(const struct mach_header *mh) { return mh == HEAD(libxpc) ? "LIBXPC" : "/usr/lib/libobjc.A.dylib"; }
__attribute__((visibility("default"))) int proc_set_dirty(pid_t pid, bool dirty) { (void)pid; (void)dirty; return 45; }   /* the runtime's own: refused */
static const void *table[2048] __attribute__((aligned(65536)));   /* libxpc's: "__got" of __DATA_CONST; with SHARED_TABLE the one all libraries share */
static uint32_t stubs[24] __attribute__((aligned(65536)));
static pthread_mutex_t xpc = PTHREAD_MUTEX_INITIALIZER;
static int count, enabled, hold_exit;
static void tell(bool dirty) { if (enabled) ((int (*)(pid_t, bool))table[7])(getpid(), dirty); }
static void turn(int by) { pthread_mutex_lock(&xpc); int was = count; count += by; if (!was && count) tell(1); if (was && !count) tell(0); pthread_mutex_unlock(&xpc); }
__attribute__((visibility("default"))) void xpc_transactions_enable(void) { pthread_mutex_lock(&xpc); enabled = 1; if (count) tell(1); pthread_mutex_unlock(&xpc); }
__attribute__((visibility("default"))) void xpc_transaction_try_exit_clean(void) {
    if (hold_exit) { hold_exit = 0; turn(1); }   /* a question comes in the last moment */
    pthread_mutex_lock(&xpc); if (!count) { printf("ended\n"); fflush(stdout); _exit(0); } pthread_mutex_unlock(&xpc); printf("not now\n"); fflush(stdout); }
__attribute__((visibility("default"))) void _CFPrefsSynchronizeForProcessTermination(void) { printf("preferences written\n"); fflush(stdout); }
uint8_t *getsectiondata(const struct mach_header_64 *mh, const char *seg, const char *sect, unsigned long *size) {
    if (mh != &libxpc.head || strcmp(seg, "__DATA_CONST") || strcmp(sect, "__got") || getenv("SHARED_TABLE")) return 0;
    *size = sizeof(table); return (uint8_t *)table; }
void _dyld_register_func_for_add_image(void (*f)(const struct mach_header *, intptr_t)) { f(HEAD(libobjc), 0); f(HEAD(libxpc), 0); }
#include "linux-uikit-mark/job_idle_end.h"
int main(int argc, char **argv) {
    table[3] = (const void *)getpid; table[7] = getenv("ANOTHER_TABLE") ? 0 : (const void *)proc_set_dirty;
    library_make(&libxpc, !getenv("SHARED_TABLE"), MH_DYLIB_IN_CACHE, stubs, (void **)(void *)table, 8, 0);
    if (getenv("BUSY_FROM_THE_START")) count = 1;
    hold_exit = getenv("LAST_MOMENT") != 0;
    frostline_job_idle_end_init();
    printf("child sees %s\n", getenv("FROSTLINE_JOB_IDLE_END") ? "it" : "nothing"); fflush(stdout);
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "open")) turn(1);
        else if (!strcmp(argv[i], "close")) turn(-1);
        else if (!strcmp(argv[i], "ask")) for (int k = 0; k < 20; k++) { turn(1); usleep(1000); turn(-1); usleep(99000); }
        else if (!strncmp(argv[i], "wait:", 5)) usleep((useconds_t)atoi(argv[i] + 5) * 1000);
        printf("%s\n", argv[i]); fflush(stdout);
    }
    return 7;   /* it was still there */
}
'''


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class AService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        d = Path(cls.dir.name)
        for name, text in HEADERS.items():
            (d / name).parent.mkdir(exist_ok=True)
            (d / name).write_text(text)
        for part in ('linux-uikit-mark', 'linux-ui-observer'):
            shutil.copytree(RUNTIME / part, d / part)
        (d / 'service.c').write_text(SERVICE.replace('LIBXPC', '/usr/lib/system/libxpc.dylib'))
        made = subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-rdynamic', '-I', str(d), '-o', str(d / 'service'), str(d / 'service.c'),
                               '-lpthread', '-ldl'], capture_output=True, text=True)
        assert made.returncode == 0, made.stderr

    def service(self, *what, seconds='1', **env):
        env.update({'FROSTLINE_JOB_IDLE_END': seconds} if seconds else {})
        start = time.monotonic()
        done = subprocess.run([str(Path(self.dir.name) / 'service'), *what], env=env, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout.split('\n')[:-1], time.monotonic() - start, done.stderr

    def test_it_ends_clean_with_its_preferences_written(self):
        code, said, took, err = self.service('open', 'close', 'wait:3000')
        self.assertEqual((code, said), (0, ['child sees nothing', 'open', 'close', 'preferences written', 'ended']))
        self.assertTrue(0.95 < took < 2, took)
        self.assertRegex(err, r'^frostline-job-idle-end pid=\d+ idle_s=1 preferences=1\n$')

    def test_it_ends_where_all_libraries_share_one_table(self):
        """MEASURED on iOS 27.2 (24B8117), whose libxpc has no table of its own: no service of a phone ended by itself."""
        code, said, _, err = self.service('open', 'close', 'wait:3000', SHARED_TABLE='1')
        self.assertEqual((code, said), (0, ['child sees nothing', 'open', 'close', 'preferences written', 'ended']))
        self.assertNotIn('is not the one it knows', err)
        self.assertEqual(self.service('open', 'wait:2500', SHARED_TABLE='1')[:2], (7, ['child sees nothing', 'open', 'wait:2500']))

    def test_it_ends_when_nobody_ever_asked(self):
        self.assertEqual(self.service('wait:3000')[:2], (0, ['child sees nothing', 'preferences written', 'ended']))

    def test_it_stays_while_it_has_something_to_do(self):
        self.assertEqual(self.service('open', 'wait:2500')[:2], (7, ['child sees nothing', 'open', 'wait:2500']))
        self.assertEqual(self.service('wait:2500', BUSY_FROM_THE_START='1')[:2], (7, ['child sees nothing', 'wait:2500']))

    def test_the_time_begins_after_the_last_question(self):
        code, said, took, _ = self.service('ask', 'wait:3000')
        self.assertEqual((code, said), (0, ['child sees nothing', 'ask', 'preferences written', 'ended']))
        self.assertTrue(2.8 < took < 4, took)

    def test_a_question_in_the_last_moment_is_answered(self):
        code, said, _, _ = self.service('wait:1500', 'close', 'wait:3000', LAST_MOMENT='1')
        self.assertEqual((code, said), (0, ['child sees nothing', 'preferences written', 'not now', 'wait:1500', 'close', 'preferences written', 'ended']))

    def test_without_the_time_or_with_another_libxpc_nothing_changes(self):
        for seconds in (None, '0', 'x'):
            code, said, _, err = self.service('open', 'close', 'wait:1500', seconds=seconds)
            self.assertEqual((code, said[1:], err), (7, ['open', 'close', 'wait:1500'], ''))
        code, said, _, err = self.service('wait:1500', ANOTHER_TABLE='1')
        self.assertEqual((code, said), (7, ['child sees nothing', 'wait:1500']))
        self.assertIn('is not the one it knows (1 1 1); the service stays', err)


class TheLauncher(unittest.TestCase):
    def test_each_start_doubles_the_time(self):
        out = run_c('#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n%s\n%s\n' % (
            function(LAUNCHER, 'static int tag_listed(const char *list,const char *s) {'), function(LAUNCHER, 'static int daemon_idle_end_s(')) + r'''
int main(void) {
 for (int starts = 0; starts < 10; starts++) printf("%d ", daemon_idle_end_s("30", "remindd,calaccessd", "calaccessd", starts));
 printf("| %d %d %d %d %d\n", daemon_idle_end_s("30", "remindd,calaccessd", "calacc", 1), daemon_idle_end_s(NULL, "calaccessd", "calaccessd", 1),
        daemon_idle_end_s("30", NULL, "calaccessd", 1), daemon_idle_end_s("-3", "calaccessd", "calaccessd", 1), daemon_idle_end_s("86401", "calaccessd", "calaccessd", 1));
 return 0; }''')
        self.assertEqual(out, '30 30 60 120 240 480 960 1920 1920 1920 | 0 0 0 0 0\n')

    def test_a_job_is_told_by_the_launcher_alone(self):
        self.assertEqual(LAUNCHER.count('denv_unset(&e,"FROSTLINE_JOB_IDLE_END");'), 1)
        self.assertIn('int ends=ukm&&!sp->ext?daemon_idle_end_s(', LAUNCHER)


class TheJobs(unittest.TestCase):
    def test_apples_own_list_says_who_may_end(self):
        tree = ast.parse(RUN.read_text())
        wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('job_may_end_idle', 'idle_end_tags')]
        here = {}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), str(RUN), 'exec'), here)   # pylint: disable=exec-used
        jobs = {'calaccessd': {'EnablePressuredExit': True}, 'storekitd': {'EnableTransactions': True}, 'kbd': {}, 'configd_sim': {'EnableTransactions': True, 'KeepAlive': True},
                'assetsd': {'EnablePressuredExit': True, 'KeepAlive': {'Crashed': True}}, 'tccd': {'EnableTransactions': True}, 'remindd': {'EnableTransactions': True},
                'lsd': {'EnableTransactions': True, 'EnablePressuredExit': False}}
        demand = ['calaccessd', 'storekitd', 'kbd', 'configd_sim', 'assetsd', 'tccd', 'lsd']   # not remindd
        self.assertEqual(here['idle_end_tags'](jobs, demand, 'tccd@ui,kbd@ui'), ['calaccessd', 'storekitd', 'assetsd'])
        self.assertEqual(here['idle_end_tags'](jobs, demand, None), ['calaccessd', 'storekitd', 'assetsd', 'tccd'])

    def test_the_part_is_in_the_library_of_every_job(self):
        mark = (PART.parent / 'uikit_mark.c').read_text()
        self.assertIn('#include "job_idle_end.h"', mark)
        self.assertRegex(re.sub(r'\s+', ' ', mark), r'frostline_uikit_mark_init\(void\) \{ [^}]*frostline_job_idle_end_init\(\); \}')


if __name__ == '__main__':
    unittest.main()
