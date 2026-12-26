"""lab 2 t70 (pre-integration review 4.36, #452): spawn_env.h ownership and the Indium environment (C180 and daemons), built with the host cc
under AddressSanitizer/LeakSanitizer. A leaked owned string or vector fails the run (LeakSanitizer exits non-zero).
No Apple frameworks or Mach calls."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int fail_after = -1;   /* malloc failure injection for denv_set: fail when it reaches 0 */
static void *test_malloc(size_t n) { if (fail_after == 0) return NULL; if (fail_after > 0) fail_after--; return malloc(n); }
#define malloc test_malloc
#include "spawn_env.h"
#undef malloc

static char *BASE[] = {
    "PATH=/usr/bin", "HOME=/var/root",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_VK_ICD=/frostline-vulkan/lvp.json",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_SHADER_CACHE=/tmp/indium",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=/app/cache",
    "LINUX_DISPLAY_DAEMON_INDIUM_CACHE=/daemon/cache",
    "FROSTLINE_CHILD_ENV_OTHER=1",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_NOVALUE",
};
#define NB ((int)(sizeof(BASE) / sizeof(BASE[0])))

static int run_case(const char *name, const char *uind, int system_images, int extra, int inject, int want_rc, int want_added) {
    struct denv e;
    if (denv_init(&e, BASE, NB, extra)) { printf("%s init-failed\n", name); return 1; }
    /* an owned value replaced twice: both earlier copies must be freed (the pre-t70 denv_unset dropped them) */
    if (denv_set(&e, "XPC_SERVICE_NAME", "a") || denv_set(&e, "XPC_SERVICE_NAME", "bb")) { denv_release(&e); return want_rc == -2 ? 0 : 1; }
    /* replacing a borrowed base value must not free it */
    if (denv_set(&e, "HOME", "/tmp/h")) { denv_release(&e); return want_rc == -2 ? 0 : 1; }
    fail_after = inject;
    int added = -9, rc = denv_add_indium(&e, uind, system_images, &added);
    fail_after = -1;
    int ok = rc == want_rc && (rc != 0 || added == want_added);
    if (ok && rc == 0 && want_added > 0) {
        const char *v = denv_get(&e, "FROSTLINE_INDIUM_VK_ICD"), *c = denv_get(&e, "FROSTLINE_INDIUM_SHADER_CACHE");
        ok = v && !strcmp(v, "/frostline-vulkan/lvp.json") && c && !strcmp(c, "/tmp/indium") && !denv_get(&e, "OTHER");
        const char *sc = denv_get(&e, "FROSTLINE_INDIUM_METAL_SCOPE");
        if (ok) ok = system_images ? sc && !strcmp(sc, "all") : !sc;
        /* SEC-3490 F1: a daemon's cache is the device host's own folder, never the app's */
        const char *ic = denv_get(&e, "FROSTLINE_INDIUM_CACHE");
        if (ok) ok = ic && !strcmp(ic, system_images ? "/daemon/cache" : "/app/cache");
    }
    if (ok) ok = !strcmp(denv_get(&e, "XPC_SERVICE_NAME"), "bb") && !strcmp(denv_get(&e, "HOME"), "/tmp/h") && !strcmp(BASE[1], "HOME=/var/root");
    printf("%s rc=%d added=%d %s\n", name, rc, added, ok ? "ok" : "MISMATCH");
    denv_release(&e);   /* every path, as daemon_spawn's env_fail does */
    return !ok;
}

int main(void) {
    int bad = 0;
    bad |= run_case("not-this-job", NULL, 0, 16, -1, 0, 0);
    bad |= run_case("empty-value", "", 0, 16, -1, 0, 0);
    bad |= run_case("layer", "/usr/lib/libFrostlineIndiumMetal.dylib", 0, 16, -1, 0, 3);
    bad |= run_case("daemon-layer", "/usr/lib/libFrostlineIndiumMetal.dylib", 1, 16, -1, 0, 4);
    bad |= run_case("refused-path", "/tmp/evil.dylib", 0, 16, -1, -1, 0);
    bad |= run_case("vector-full", "/usr/lib/libFrostlineIndiumMetal.dylib", 0, 2, -1, -2, 0);
    bad |= run_case("malloc-fails-2nd", "/usr/lib/libFrostlineIndiumMetal.dylib", 0, 16, 1, -2, 0);
    bad |= run_case("daemon-malloc-fails-scope", "/usr/lib/libFrostlineIndiumMetal.dylib", 1, 16, 2, -2, 0);
    bad |= run_case("daemon-malloc-fails-cache", "/usr/lib/libFrostlineIndiumMetal.dylib", 1, 16, 3, -2, 0);
    for (int i = 0; i < 1000; i++) {   /* repeated refusals: LeakSanitizer sees any per-refusal leak */
        struct denv e; if (denv_init(&e, BASE, NB, 8)) return 1;
        denv_set(&e, "A", "1"); int a; if (denv_add_indium(&e, "/x", 1, &a) != -1) bad = 1; denv_release(&e);
    }
    return bad;
}
'''


DAEMON_PROGRAM = r'''
#include <stdio.h>
#include "spawn_env.h"

static void show(const char *name, const char *tag, int ext, char **base) {
    int n = 0; while (base[n]) n++;
    struct denv e;
    if (denv_init(&e, base, n, 4)) { printf("%s init-failed\n", name); return; }
    printf("%s %d\n", name, denv_daemon_indium(&e, tag, ext));
    denv_release(&e);
}

static void family(const char *name, const char *tag, char **base) {
    int n = 0; while (base[n]) n++;
    struct denv e;
    if (denv_init(&e, base, n, 1)) { printf("%s init-failed\n", name); return; }
    int rc = denv_daemon_gpu_family(&e, tag);
    const char *f = denv_get(&e, "FROSTLINE_INDIUM_APPLE_FAMILY");
    printf("%s rc=%d family=%s\n", name, rc, f ? f : "-");
    denv_release(&e);
}

int main(void) {
    char *listed[] = {"LINUX_DISPLAY_DAEMON_INDIUM_METAL=iconservicesagent,geod", NULL};
    char *none[] = {"PATH=/usr/bin", NULL};
    char *prefix[] = {"LINUX_DISPLAY_DAEMON_INDIUM_METAL=iconservicesagentx", NULL};
    char *vs[] = {"LINUX_DISPLAY_DAEMON_INDIUM_METAL=vs_safari", NULL};
    show("listed", "iconservicesagent", 0, listed);
    show("listed-second", "geod", 0, listed);
    show("not-listed", "lsd", 0, listed);
    show("no-list", "iconservicesagent", 0, none);
    show("prefix-is-not-a-match", "iconservicesagent", 0, prefix);
    show("extension-job", "iconservicesagent", 1, listed);
    show("view-service", "vs_safari", 0, vs);
    char *asked[] = {"FROSTLINE_INDIUM_APPLE_FAMILY=0", NULL};
    family("map-pictures", "com_apple_mapkit_snapshotservice", none);
    family("map-pictures-asked", "com_apple_mapkit_snapshotservice", asked);
    family("icons", "iconservicesagent", none);
    return 0;
}
'''


OS_LOG_PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "spawn_env.h"

/* one job's os_log environment from a base that carries the given entries (NULL-terminated) */
static void show(const char *name, const char *tag, char **base) {
    int n = 0; while (base[n]) n++;
    struct denv e;
    if (denv_init(&e, base, n, 8)) { printf("%s init-failed\n", name); return; }
    int rc = denv_set_os_log_mode(&e, tag);
    const char *m = denv_get(&e, "OS_ACTIVITY_MODE"), *dt = denv_get(&e, "OS_ACTIVITY_DT_MODE");
    printf("%s rc=%d mode=%s dt=%s\n", name, rc, m ? m : "-", dt ? dt : "-");
    denv_release(&e);
}

int main(void) {
    char *plain[] = {"PATH=/usr/bin", NULL};
    char *inherited[] = {"PATH=/usr/bin", "OS_ACTIVITY_MODE=disable", NULL};
    char *logs[] = {"OS_ACTIVITY_MODE=disable", "LINUX_DISPLAY_DAEMON_LOGS=trustd,geod", NULL};
    char *debug[] = {"OS_ACTIVITY_MODE=disable", "LINUX_DISPLAY_DAEMON_LOGS=trustd,geod", "LINUX_DISPLAY_DAEMON_DEBUG_LOGS=geod", NULL};
    char *prefix[] = {"LINUX_DISPLAY_DAEMON_LOGS=geodx,geo", "LINUX_DISPLAY_DAEMON_DEBUG_LOGS=geodx", NULL};
    show("daemon-no-base-mode", "geod", plain);
    show("daemon-inherited", "geod", inherited);
    show("view-service", "vs_safari", inherited);
    show("securityd", "securityd", inherited);
    show("listed", "geod", logs);
    show("listed-debug", "geod", debug);
    show("listed-other-debug", "trustd", debug);
    show("not-listed", "locationd", debug);
    show("prefix-is-not-a-match", "geod", prefix);
    char *full[] = {"A=1", NULL};
    struct denv e; denv_init(&e, full, 1, 0);   /* no room: the job is refused, never started with a stream */
    printf("vector-full rc=%d\n", denv_set_os_log_mode(&e, "geod")); denv_release(&e);
    return 0;
}
'''


class SpawnEnvTest(unittest.TestCase):
    def build_and_run(self, program):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'
            src.write_text(program)
            build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g',
                                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(HERE.parent),
                                    str(src), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60,
                                 env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return dict(l.split(' ', 1) for l in run.stdout.splitlines())

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_ownership_and_indium_table(self):
        lines = self.build_and_run(PROGRAM)
        self.assertEqual(set(lines), {'not-this-job', 'empty-value', 'layer', 'daemon-layer', 'refused-path', 'vector-full', 'malloc-fails-2nd',
                                      'daemon-malloc-fails-scope', 'daemon-malloc-fails-cache'})
        self.assertTrue(all(v.endswith(' ok') for v in lines.values()), lines)

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_daemon_indium_names_exact_daemon_tags(self):
        """A daemon gets the layer only when its exact tag is listed; never an extension job or a view service."""
        self.assertEqual(self.build_and_run(DAEMON_PROGRAM), {
            'listed': '1', 'listed-second': '1', 'not-listed': '0', 'no-list': '0', 'prefix-is-not-a-match': '0',
            'extension-job': '0', 'view-service': '0',
            'map-pictures': 'rc=0 family=1', 'map-pictures-asked': 'rc=0 family=0', 'icons': 'rc=0 family=-',
        })

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_every_job_runs_os_log_without_a_stream(self):
        """parity-mapkit: a hosted daemon streamed every os_log line (debug included) to the diagnosticd stub, one synchronous send
        each; geod's networking worker stalled behind them and MapKit drew no tiles. Only a DAEMON_LOGS job keeps os_log, on stderr."""
        self.assertEqual(self.build_and_run(OS_LOG_PROGRAM), {
            'daemon-no-base-mode': 'rc=0 mode=disable dt=-',
            'daemon-inherited': 'rc=0 mode=disable dt=-',
            'view-service': 'rc=0 mode=disable dt=-',
            'securityd': 'rc=0 mode=disable dt=-',
            'listed': 'rc=0 mode=- dt=YES',
            'listed-debug': 'rc=0 mode=debug dt=YES',
            'listed-other-debug': 'rc=0 mode=- dt=YES',
            'not-listed': 'rc=0 mode=disable dt=-',
            'prefix-is-not-a-match': 'rc=0 mode=disable dt=-',
            'vector-full': 'rc=-1',
        })


if __name__ == '__main__':
    unittest.main()
