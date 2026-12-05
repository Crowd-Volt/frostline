"""webgl lane: WebGL in WKWebView, off by default behind the launch variant webgl.

What runs where (all of this file runs in the pool, on any Linux host with a C compiler):
- launch.py webgl_decision and the flmslc wiring;
- run.py webgl_setup, called for real on temporary folders (receipt, layer choice, refusals, record);
- runtime/linux-webkit-bridge/wkb_webgl.h, built with the host cc under ASan/UBSan: helper roles, the receipt parser and the
  receipt loader with its write probes on real files;
- runtime/indium-metal/fl_webgl.h, the same way: the Mach-O slot finder on a synthesized image, /proc/self/maps protection and
  the installer (flw_swap_slot) on a real read-only page, calling through the slot and calling the stock function;
- source checks that the Apple-side code (webkit_bridge.m, FLIndiumMetal.mm) uses them as described.
On a lab only (needs the simulator SDK and a device): the GPU helper loading the layer, the two slots rebound in WebCore and
libANGLE-shared, and CoreAnimation never getting the device; canon/valtools/webgl-probe/README.md has the lab check.
Nothing is launched here."""
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
spec = importlib.util.spec_from_file_location('launch_under_test_webgl', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
rspec = importlib.util.spec_from_file_location('runner_under_test_webgl', ROOT / 'runtime/demoapp-launch/run.py')
runner = importlib.util.module_from_spec(rspec)
rspec.loader.exec_module(runner)


def build_and_run(test, program, include, args=()):
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        test.skipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / 't.c'
        exe = Path(d) / 't'
        src.write_text(program)
        build = subprocess.run([cc, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', str(include), str(src), '-o', str(exe)],
                               capture_output=True, text=True)
        test.assertEqual(build.returncode, 0, build.stderr)
        run = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=60,
                             env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
        test.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout


def body(src, start, end):
    return src[src.index(start):src.index(end, src.index(start))]


def safe_tmp(test):
    """A temporary folder whose parents only root or this user can change (the WebGL checks refuse anything else); removed
    at cleanup."""
    for base in (os.environ.get('TMPDIR'), '/dev/shm', '/tmp'):
        if not base or not os.path.isdir(base):
            continue
        d = tempfile.mkdtemp(dir=base)
        os.chmod(d, 0o700)
        probe = Path(d) / 'probe'
        probe.write_bytes(b'')
        probe.chmod(0o644)
        ok = runner.webgl_kit_file(probe, os.getuid())
        probe.unlink()
        if ok:
            test.addCleanup(shutil.rmtree, d, True)
            return Path(d)
        shutil.rmtree(d)
    test.skipTest('no temporary folder whose parents only root or this user can change')


class WebGLDecision(unittest.TestCase):
    def test_table(self):
        self.assertEqual(launch.webgl_decision(set(), True), (False, None))
        self.assertEqual(launch.webgl_decision({'indiummetal'}, True), (False, None))
        on, note = launch.webgl_decision({'webgl'}, True)
        self.assertTrue(on)
        self.assertIn("GPU helper", note)
        # the core reads this line from the run's launch.stdout to say whether the running launch has WebGL
        self.assertTrue(note.startswith('webgl: WKWebView WebGL on'), note)
        on, note = launch.webgl_decision({'webgl'}, False)
        self.assertFalse(on)
        self.assertIn('ignored', note)

    def test_variant_is_known_and_wired(self):
        self.assertIn('webgl', launch.ACCEPTED_TOKENS)
        src = (HERE.parent / 'launch.py').read_text()
        self.assertIn("flags += ['--webgl'] if webgl_on else []", src)

    def test_view_services_stay_on_with_webgl(self):
        # web sign-in sheets work under webgl: view-service jobs never get the receipt (FROSTLINE_CHILD_ENV_: the app child only)
        src = (HERE.parent / 'launch.py').read_text()
        block = body(src, "    viewsvc_asked = 'viewsvc' in tokens\n", '    # canon4.25 goal 3')
        self.assertNotIn('webgl', block)

    def test_msl_service_for_webgl_with_or_without_overlays(self):
        src = (HERE.parent / 'launch.py').read_text()
        block = body(src, '    global FLMSL', '    FLMSL = flmsl')
        self.assertIn("if ('indiummetal' in tokens or ut_indium or 'webgl' in tokens) and INSTALLED:", block)
        self.assertNotIn('overlay_requested', block)
        # #1514: the cache is host space made here (ensure_cache); run.py --msl-cache grants req/ only
        self.assertIn("cache = FS.ensure_cache(FL_STATE, FS.cache_dir(FL_STATE, msl))", block)
        self.assertIn("flags += ['--msl-cache', str(cache)]", block)
        self.assertNotIn('FROSTLINE_INDIUM_MSL_CACHE', src)   # one route: run.py --msl-cache


BRIDGE_PROGRAM = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <sys/prctl.h>
#include "wkb_webgl.h"
extern char **environ;
static int prctl_nnp(void) { return prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0); }
static const char *P(const char *t, struct wkb_webgl *w) { return wkb_webgl_parse(t, strlen(t), w); }
static void put(const char *path, const char *text, int mode) {
    FILE *f = fopen(path, "w"); assert(f); fputs(text, f); fclose(f); assert(!chmod(path, mode));
}
/* The loader's Linux calls through libc. EMULATE (no Landlock on this host, or the emulated half of the test): reopening a file
 * for writing under CONTROL fails with EACCES, as the launch's Landlock domain makes it fail outside every guest write root. */
static int emulate; static char control_root[1024];
static long t_open_at(long dirfd, const char *name, enum wkb_open how) {
    if (how == WKB_OPEN_REWRITE && emulate) {
        char target[1024]; ssize_t n = readlink(name, target, sizeof target - 1);
        if (n > 0) { target[n] = 0; if (!strncmp(target, control_root, strlen(control_root))) return -EACCES; }
    }
    int flags = how == WKB_OPEN_DIR ? O_PATH | O_DIRECTORY | O_NOFOLLOW : how == WKB_OPEN_READ ? O_RDONLY | O_NONBLOCK | O_NOFOLLOW : O_WRONLY | O_NONBLOCK;
    int fd = openat((int)dirfd, name, flags | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}
/* FOREIGN: the inode whose owner is reported as FOREIGN_UID (a file of root or of another user, which this test cannot make) */
static unsigned long long foreign; static unsigned int foreign_uid;
static long t_stat_fd(long fd, struct wkb_statx *st) {
    if (syscall(SYS_statx, (int)fd, "", AT_EMPTY_PATH, 0x7ff, st)) return -errno;
    if (foreign && st->ino == foreign) st->uid = foreign_uid;
    return 0;
}
static unsigned long long ino_of(const char *path) { struct stat sb; assert(!lstat(path, &sb)); return (unsigned long long)sb.st_ino; }
static long t_read_fd(long fd, void *buf, unsigned long n) { ssize_t r = read((int)fd, buf, n); return r < 0 ? -errno : r; }
static void t_close_fd(long fd) { close((int)fd); }
static struct wkb_sys S;
static const char *L(const char *receipt, struct wkb_webgl *w) { return wkb_webgl_load(&S, receipt, w); }
/* Landlock as source_guard.py applies it: one write rights set (WRITE_FILE, REMOVE_*, MAKE_*, REFER, TRUNCATE when the ABI has
 * it) on each guest root. Returns 0, or -1 when this host has no Landlock. */
static int landlock_guest_root(const char *root) {
    long abi = syscall(444, NULL, 0, 1UL);
    if (abi < 1) return -1;
    unsigned long long write = (1ULL << 1);
    for (int b = 4; b <= (abi >= 3 ? 14 : abi >= 2 ? 13 : 12); b++) write |= 1ULL << b;
    struct { unsigned long long handled; } attr = {write};
    long rs = syscall(444, &attr, sizeof attr, 0UL); if (rs < 0) return -1;
    struct __attribute__((packed)) { unsigned long long allowed; int fd; } rule = {write, open(root, O_PATH | O_CLOEXEC)};
    assert(rule.fd >= 0 && !syscall(445, rs, 1, &rule, 0) && !prctl_nnp() && !syscall(446, rs, 0));
    close(rule.fd); close((int)rs);
    return 0;
}
int main(int argc, char **argv) {
    (void)argc;
    /* roles come from the one identity -> executable table */
    const struct wkb_helper *h = wkb_helper_for("com.apple.WebKit.GPU");
    assert(h && h->role == WKB_ROLE_GPU && !strcmp(h->exe, "com.apple.WebKit.GPU") && !strcmp(h->appex, "GPUExtension.appex"));
    assert((h = wkb_helper_for("com.example.app.GPU")) && h->role == WKB_ROLE_GPU);
    assert((h = wkb_helper_for("com.example.app.WebContent.CaptivePortal")) && h->role == WKB_ROLE_WEBCONTENT
           && !strcmp(h->exe, "com.apple.WebKit.WebContent.CaptivePortal"));
    assert((h = wkb_helper_for("com.apple.WebKit.WebContent")) && h->role == WKB_ROLE_WEBCONTENT);
    assert((h = wkb_helper_for("x.Networking")) && h->role == WKB_ROLE_NETWORKING);
    assert(!wkb_helper_for("com.apple.WebKit.GPUX") && !wkb_helper_for(".GPU") && !wkb_helper_for("GPU") && !wkb_helper_for(NULL));
    /* the receipt */
    struct wkb_webgl w;
    const char *ok = "frostline-webgl/1\nlayer=/Volumes/SystemRoot/r/control/x/webgl/libFrostlineIndiumMetal.dylib\n"
                     "vulkan_dir=/r/dn/p/runtime-resources/usr/lib/frostline-vulkan\nmsl_cache=/r/flmsl/0123456789ab\n";
    assert(!P(ok, &w));
    assert(!strcmp(w.layer, "/Volumes/SystemRoot/r/control/x/webgl/libFrostlineIndiumMetal.dylib"));
    assert(!strcmp(w.vulkan, "/r/dn/p/runtime-resources/usr/lib/frostline-vulkan") && !strcmp(w.msl, "/r/flmsl/0123456789ab"));
    assert(!P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w) && !w.msl[0]);
    assert(P("frostline-webgl/2\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(!strcmp(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v", &w),
                   "receipt is not complete text"));                                                                   /* incomplete */
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\nscope=all\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\nvulkan_dir=/w\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=v\n", &w));      /* relative */
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/../libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/./libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot//libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer=/bin/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));          /* a guest path */
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRootX/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/long/folder/name/libOtherLibraryName.dylib\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\n", &w));         /* no vulkan_dir */
    assert(P("frostline-webgl/1\nvulkan_dir=/v\n", &w));
    assert(P("frostline-webgl/1\nlayer\n", &w));
    assert(P("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a\x01/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n", &w));
    assert(wkb_webgl_parse("frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\0\nvulkan_dir=/v\n", 81, &w));
    static char big[WKB_WEBGL_RECEIPT_MAX + 64];
    snprintf(big, sizeof big, "frostline-webgl/1\nlayer=/Volumes/SystemRoot/a/libFrostlineIndiumMetal.dylib\nvulkan_dir=/v\n");
    size_t bl = strlen(big); memset(big + bl, '#', sizeof big - bl - 2); big[sizeof big - 2] = '\n'; big[sizeof big - 1] = 0;
    assert(wkb_webgl_parse(big, strlen(big), &w));
    /* the GPU helper's settings, and the inherited Indium settings it drops */
    char s[WKB_WEBGL_MAX][WKB_WEBGL_LEN];
    assert(!P(ok, &w) && wkb_webgl_helper_env(&w, s) == 3);
    assert(!strcmp(s[0], "FROSTLINE_INDIUM_WEBGL=gpu-helper"));
    assert(!strcmp(s[1], "FROSTLINE_INDIUM_VULKAN_DIR=/r/dn/p/runtime-resources/usr/lib/frostline-vulkan"));
    assert(!strcmp(s[2], "FROSTLINE_INDIUM_MSL_CACHE=/r/flmsl/0123456789ab"));
    w.msl[0] = 0; assert(wkb_webgl_helper_env(&w, s) == 2);
    assert(wkb_webgl_inherited("FROSTLINE_INDIUM_METAL_SCOPE=all") && wkb_webgl_inherited("FROSTLINE_INDIUM_METAL_IMAGES=QuartzCore"));
    assert(wkb_webgl_inherited("FROSTLINE_INDIUM_VULKAN_DIR=/guest") && !wkb_webgl_inherited("FROSTLINE_WK_SERVICE=x"));
    assert(!wkb_webgl_inherited("DYLD_INSERT_LIBRARIES=/x"));
    /* the environment scrub: every FROSTLINE_WK_WEBGL* variable goes, nothing else */
    assert(!setenv("FROSTLINE_WK_WEBGL_RECEIPT", "/x", 1) && !setenv("FROSTLINE_WK_WEBGL_OTHER", "1", 1) && !setenv("FROSTLINE_WK_SERVICE", "s", 1));
    assert(wkb_webgl_scrub(environ) == 2 && !getenv("FROSTLINE_WK_WEBGL_RECEIPT") && !getenv("FROSTLINE_WK_WEBGL_OTHER"));
    assert(getenv("FROSTLINE_WK_SERVICE") && wkb_webgl_scrub(environ) == 0);
    /* a helper's inserts: the bridge, the runner's guards by exact path; the WebGL GPU helper gets the layer and nothing else */
    char ins[2048]; struct wkb_webgl lw; memset(&lw, 0, sizeof lw); strcpy(lw.layer, "/Volumes/SystemRoot/k/libFrostlineIndiumMetal.dylib");
    const char *app = "/g/libFrostlineTLS19.dylib:/usr/lib/libFrostlineTLS19.dylib:/x.dylib:/bin/LinuxAXLookupCache.dylib:/tmp/bin/LinuxAXLookupCache.dylib";
    assert(!wkb_helper_inserts("/b/FrostlineWebKitBridge.dylib", app, &lw, 0, ins, sizeof ins));
    assert(!strcmp(ins, "/b/FrostlineWebKitBridge.dylib:/usr/lib/libFrostlineTLS19.dylib:/bin/LinuxAXLookupCache.dylib"));
    assert(!wkb_helper_inserts("/b/FrostlineWebKitBridge.dylib", app, &lw, 1, ins, sizeof ins));
    assert(!strcmp(ins, "/b/FrostlineWebKitBridge.dylib:/Volumes/SystemRoot/k/libFrostlineIndiumMetal.dylib"));
    assert(!wkb_helper_inserts("/b/B.dylib", NULL, &lw, 0, ins, sizeof ins) && !strcmp(ins, "/b/B.dylib"));
    assert(wkb_helper_inserts("/b/B.dylib", app, &lw, 1, ins, 20) == -1 && wkb_helper_inserts("/b/B.dylib", app, &lw, 0, ins, 30) == -1);
    /* the loader, on real files under argv[1]: kit files (owned by this uid standing for root), control files under control/ */
    S = (struct wkb_sys){t_open_at, t_stat_fd, t_read_fd, t_close_fd, (unsigned int)getuid(), (unsigned int)getuid()};
    const char *d = argv[1]; char p[1024], q[1024], r[1024], t[4096];
    snprintf(control_root, sizeof control_root, "%s/control/", d);
    snprintf(p, sizeof p, "%s/kit/lib/frostline-vulkan", d); assert(!mkdir(p, 0755) || errno == EEXIST);
    for (int i = 0; i < 3; i++) { snprintf(p, sizeof p, "%s/kit/lib/frostline-vulkan/%s", d, wkb_webgl_vulkan_files[i]); put(p, "x", 0644); }
    snprintf(p, sizeof p, "%s/kit/lib/libFrostlineIndiumMetal.dylib", d); put(p, "x", 0644);
    snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/kit/lib/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/kit/lib/frostline-vulkan\n"
             "msl_cache=/s/flmsl/0123456789ab\n", d, d);
    snprintf(r, sizeof r, "/Volumes/SystemRoot%s/control/run/webgl/receipt", d);
    snprintf(p, sizeof p, "%s/control/run/webgl/receipt", d); put(p, t, 0600);
    snprintf(q, sizeof q, "%s/guest/receipt", d); put(q, t, 0600);
    emulate = 1;
    const char *why = L(r, &w);
    if (why) { printf("load: %s\n", why); return 1; }
    snprintf(q, sizeof q, "/Volumes/SystemRoot%s/kit/lib/libFrostlineIndiumMetal.dylib", d); assert(!strcmp(w.layer, q));
    assert(!strcmp(w.msl, "/s/flmsl/0123456789ab"));
    /* the receipt: a guest-written one (any folder the guest can write), the wrong mode, two links, a link, a FIFO, not a host path */
    snprintf(q, sizeof q, "/Volumes/SystemRoot%s/guest/receipt", d); assert(L(q, &w) && !w.layer[0]);
    assert(!chmod(p, 0400) && L(r, &w) && !chmod(p, 0644) && L(r, &w) && !chmod(p, 0600) && !L(r, &w));
    snprintf(q, sizeof q, "%s/control/run/webgl/second", d); assert(!link(p, q) && L(r, &w) && !unlink(q) && !L(r, &w));
    snprintf(q, sizeof q, "%s/control/run/webgl/lnk", d); assert(!symlink(p, q));
    snprintf(q, sizeof q, "/Volumes/SystemRoot%s/control/run/webgl/lnk", d); assert(L(q, &w));
    const char *NOT_CONTROL = "receipt is not a runner-written file outside every guest write root";
    snprintf(q, sizeof q, "%s/control/run/webgl/fifo", d); assert(!mkfifo(q, 0600));
    snprintf(q, sizeof q, "/Volumes/SystemRoot%s/control/run/webgl/fifo", d);
    why = L(q, &w); assert(why && !strcmp(why, NOT_CONTROL));                       /* refused as not regular, without blocking */
    foreign = ino_of(p); foreign_uid = getuid() + 1;                                 /* a receipt of another owner */
    why = L(r, &w); assert(why && !strcmp(why, NOT_CONTROL)); foreign = 0; assert(!L(r, &w));
    assert(L(r + strlen(WKB_WEBGL_HOST), &w) && L(NULL, &w) && L("/Volumes/SystemRoot/nonexistent/receipt", &w));
    snprintf(q, sizeof q, "/Volumes/SystemRooX%s", r + strlen(WKB_WEBGL_HOST)); assert(L(q, &w));   /* not the host prefix */
    snprintf(q, sizeof q, "/Volumes/SystemRoot%s/control/run/webgl/../webgl/receipt", d); assert(L(q, &w));
    /* the folders above it: writable by others, or a link */
    snprintf(q, sizeof q, "%s/control/run", d); assert(!chmod(q, 0770) && L(r, &w) && !chmod(q, 0700) && !L(r, &w));
    snprintf(q, sizeof q, "%s/control", d); assert(!chmod(q, 0702) && L(r, &w) && !chmod(q, 0700) && !L(r, &w));
    assert(!chmod(q, 01777) && L(r, &w) && !chmod(q, 0700) && !L(r, &w));   /* sticky helps only in a root-owned folder */
    snprintf(q, sizeof q, "%s/control/run", d); char moved[1024]; snprintf(moved, sizeof moved, "%s/control/run.real", d);
    assert(!rename(q, moved) && !symlink("run.real", q) && L(r, &w) && !unlink(q) && !rename(moved, q) && !L(r, &w));
    /* without the Landlock refusal (a receipt this process may write) it is refused */
    emulate = 0; assert(L(r, &w)); emulate = 1; assert(!L(r, &w));
    /* kit files: writable by others, a folder writable by others, a link, missing, another owner */
    snprintf(q, sizeof q, "%s/kit/lib/libFrostlineIndiumMetal.dylib", d); assert(!chmod(q, 0664) && L(r, &w) && !chmod(q, 0644) && !L(r, &w));
    snprintf(q, sizeof q, "%s/kit/lib/frostline-vulkan/lvp_icd.json", d); assert(!chmod(q, 0646) && L(r, &w) && !chmod(q, 0644) && !L(r, &w));
    snprintf(q, sizeof q, "%s/kit/lib", d); assert(!chmod(q, 0775) && L(r, &w) && !chmod(q, 0755) && !L(r, &w));
    snprintf(q, sizeof q, "%s/kit/lib/frostline-vulkan/libvulkan_lvp.so", d); snprintf(moved, sizeof moved, "%s/kit/moved", d);
    assert(!rename(q, moved) && L(r, &w) && !symlink(moved, q) && L(r, &w) && !unlink(q) && !rename(moved, q) && !L(r, &w));
    if (getuid()) { S.kit_owner = getuid() + 1; assert(L(r, &w)); S.kit_owner = getuid(); assert(!L(r, &w)); }
    /* a kit file of another owner than root (or the kit owner) */
    snprintf(q, sizeof q, "%s/kit/lib/libFrostlineIndiumMetal.dylib", d); foreign = ino_of(q); foreign_uid = getuid() + 1;
    why = L(r, &w); assert(why && !strcmp(why, "layer is not the kit's root-owned file"));
    /* a kit-owned file under folders of the launch user (not root, not the kit owner): the chain is refused */
    S.kit_owner = getuid() + 1; why = L(r, &w); assert(why && !strcmp(why, "layer is not the kit's root-owned file"));
    S.kit_owner = getuid(); foreign = 0; assert(!L(r, &w));
    /* the layer: a guest file is refused; a dev overlay's copy is accepted only as a control file in the receipt's own folder */
    snprintf(q, sizeof q, "%s/guest/libFrostlineIndiumMetal.dylib", d); put(q, "x", 0644);
    snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/guest/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/kit/lib/frostline-vulkan\n", d, d);
    assert(!chmod(p, 0600) && !unlink(p)); put(p, t, 0600);
    if (getuid()) {   /* here the guest's files and the kit's have one owner: a kit owner other than this uid tells them apart */
        S.kit_owner = getuid() + 1; why = L(r, &w); assert(why && !strcmp(why, "layer is not the kit's root-owned file")); S.kit_owner = getuid();
    }
    snprintf(q, sizeof q, "%s/control/run/webgl/libFrostlineIndiumMetal.dylib", d); put(q, "overlay", 0600);
    snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/control/run/webgl/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/kit/lib/frostline-vulkan\n", d, d);
    assert(!unlink(p)); put(p, t, 0600); assert(!L(r, &w));
    char other[1024]; snprintf(other, sizeof other, "%s/control/other/libFrostlineIndiumMetal.dylib", d); put(other, "overlay", 0600);
    if (getuid()) {   /* the layer step's verdict, with the kit's files told apart (the Vulkan step after it then refuses) */
        const char *VK = "a Vulkan file is not the kit's root-owned file", *OV = "overlay layer is not a runner-written file outside every guest write root";
        S.kit_owner = getuid() + 1;
        assert(!strcmp(L(r, &w), VK));                                                   /* the overlay copy is a control file */
        assert(!chmod(q, 0755) && !strcmp(L(r, &w), OV) && !chmod(q, 0600) && !strcmp(L(r, &w), VK));          /* its mode */
        snprintf(moved, sizeof moved, "%s/control/run/webgl/second", d); assert(!link(q, moved) && !strcmp(L(r, &w), OV) && !unlink(moved));
        snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/control/other/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/kit/lib/frostline-vulkan\n", d, d);
        assert(!unlink(p)); put(p, t, 0600); assert(!strcmp(L(r, &w), "layer is not the kit's root-owned file"));   /* another folder */
        S.kit_owner = getuid();
    }
    snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/kit/lib/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/guest\n", d, d);
    assert(!unlink(p)); put(p, t, 0600); assert(L(r, &w));                                              /* guest Vulkan files */
    snprintf(q, sizeof q, "%s/bad", d); put(q, "frostline-webgl/1\nscope=all\n", 0600);
    snprintf(t, sizeof t, "frostline-webgl/1\nscope=all\n"); assert(!unlink(p)); put(p, t, 0600); assert(L(r, &w));
    /* real Landlock, as the launch applies it (guest/ is the only write root): the control receipt is accepted, the guest's refused */
    snprintf(t, sizeof t, "frostline-webgl/1\nlayer=/Volumes/SystemRoot%s/kit/lib/libFrostlineIndiumMetal.dylib\nvulkan_dir=%s/kit/lib/frostline-vulkan\n", d, d);
    assert(!unlink(p)); put(p, t, 0600); assert(!L(r, &w));
    snprintf(q, sizeof q, "%s/guest/receipt", d); assert(!unlink(q)); put(q, t, 0600);
    fflush(stdout);
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        emulate = 0;
        snprintf(q, sizeof q, "%s/guest", d);
        if (landlock_guest_root(q)) { puts("landlock: unavailable on this host (emulated above)"); fflush(stdout); _exit(0); }
        snprintf(q, sizeof q, "/Volumes/SystemRoot%s/guest/receipt", d);
        why = L(r, &w);
        if (why) { printf("landlock: control receipt refused: %s\n", why); fflush(stdout); _exit(1); }
        if (!L(q, &w)) { puts("landlock: guest receipt accepted"); fflush(stdout); _exit(1); }
        puts("landlock: real, control receipt accepted, guest receipt refused"); fflush(stdout); _exit(0);
    }
    int status = 0; assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    puts("bridge ok");
    return 0;
}
'''

INDIUM_PROGRAM = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
/* a slot change racing the swap (between the protection change and the compare-and-swap), and a refused mprotect */
static uintptr_t *race_slot; static uintptr_t race_value;
#define FLW_BEFORE_CAS(slot) do { if ((slot) == race_slot) { *(slot) = race_value; race_slot = NULL; } } while (0)
static int mprotect_fail_at, mprotect_calls;
static int t_mprotect(void *a, size_t n, int prot) {
    if (mprotect_fail_at && ++mprotect_calls == mprotect_fail_at) { errno = EACCES; return -1; }
    return mprotect(a, n, prot);
}
#define FLW_MPROTECT t_mprotect
#include "fl_webgl.h"
static long t_open_at(long dirfd, const char *name, int dir) {
    int fd = openat((int)dirfd, name, (dir ? O_PATH | O_DIRECTORY : O_RDONLY | O_NONBLOCK) | O_NOFOLLOW | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}
static long t_stat_fd(long fd, struct flw_statx *st) { return syscall(SYS_statx, (int)fd, "", AT_EMPTY_PATH, 0x7ff, st) ? -errno : 0; }
static void t_close_fd(long fd) { close((int)fd); }
static void put(const char *path, int mode) { int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600); assert(fd >= 0 && write(fd, "x", 1) == 1); close(fd); assert(!chmod(path, mode)); }
static int stock_calls, repl_calls;
static void *stock_fn(void) { stock_calls++; return (void *)0x5; }
static void *repl_fn(void) { repl_calls++; return (void *)0x7; }
typedef void *(*fn_t)(void);
static int prot_of(const void *a) {
    static char buf[1 << 20]; int fd = open("/proc/self/maps", O_RDONLY); assert(fd >= 0);
    size_t n = 0; ssize_t r; while ((r = read(fd, buf + n, sizeof buf - n)) > 0) n += (size_t)r; close(fd);
    return flw_maps_prot(buf, n, (uintptr_t)a);
}
/* A synthesized dylib image: header, LC_ID_DYLIB NAME, one __DATA_CONST segment with a __got (non-lazy pointers) and a __const
 * section, both 4 pointers, at offsets 0x1000 and 0x1020 of the same buffer (vmaddr 0 + slide = buffer). */
struct img { struct flw_mh mh; struct flw_dylib id; char name[96]; struct flw_seg seg; struct flw_sect sect[2]; };
static uint8_t *make(const char *name, uint32_t flags, uintptr_t **got, uintptr_t **cnst) {
    long pg = sysconf(_SC_PAGESIZE);
    uint8_t *b = mmap(NULL, 0x1000 + (size_t)pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); assert(b != MAP_FAILED);
    struct img *m = (struct img *)b; memset(m, 0, sizeof *m);
    m->mh.magic = FLW_MH_MAGIC_64; m->mh.flags = flags; m->mh.ncmds = 2;
    m->mh.sizeofcmds = sizeof m->id + sizeof m->name + sizeof m->seg + sizeof m->sect;
    m->id.cmd = FLW_LC_ID_DYLIB; m->id.cmdsize = sizeof m->id + sizeof m->name; m->id.name = sizeof m->id;
    snprintf(m->name, sizeof m->name, "%s", name);
    m->seg.cmd = FLW_LC_SEGMENT_64; m->seg.cmdsize = sizeof m->seg + sizeof m->sect; memcpy(m->seg.segname, "__DATA_CONST", 13);
    m->seg.vmaddr = 0x1000; m->seg.vmsize = (uint64_t)pg; m->seg.nsects = 2;
    memcpy(m->sect[0].sectname, "__got", 6); m->sect[0].addr = 0x1000; m->sect[0].size = 32; m->sect[0].flags = FLW_S_NON_LAZY_SYMBOL_POINTERS;
    memcpy(m->sect[1].sectname, "__const", 8); m->sect[1].addr = 0x1020; m->sect[1].size = 32; m->sect[1].flags = 0;
    *got = (uintptr_t *)(b + 0x1000); *cnst = (uintptr_t *)(b + 0x1020);
    return b;
}
int main(int argc, char **argv) {
    assert(argc == 2);
    long pg = sysconf(_SC_PAGESIZE);
    const char *WC = "/System/Library/PrivateFrameworks/WebCore.framework/WebCore";
    const char *AN = "/System/Library/PrivateFrameworks/WebCore.framework/Frameworks/libANGLE-shared.dylib";
    uintptr_t *got, *cnst, *slots[4];
    uint8_t *b = make(AN, FLW_MH_DYLIB_IN_CACHE, &got, &cnst);
    const struct flw_mh *mh = (const struct flw_mh *)b;
    /* identity: the exact install name, a shared cache image, inside the mapped cache */
    assert(!strcmp(flw_install_name(mh), AN));
    assert(flw_webgl_image(mh, 1) == 1 && flw_webgl_image(mh, 0) == -1);
    ((struct img *)b)->mh.flags = 0; assert(flw_webgl_image(mh, 1) == -1); ((struct img *)b)->mh.flags = FLW_MH_DYLIB_IN_CACHE;
    snprintf(((struct img *)b)->name, 96, "%s", WC); assert(flw_webgl_image(mh, 1) == 0);
    snprintf(((struct img *)b)->name, 96, "/x/WebCore"); assert(flw_webgl_image(mh, 1) == -1);
    snprintf(((struct img *)b)->name, 96, "/System/Library/Frameworks/QuartzCore.framework/QuartzCore"); assert(flw_webgl_image(mh, 1) == -1);
    snprintf(((struct img *)b)->name, 96, "%s", AN);
    ((struct img *)b)->id.name = 400; assert(!flw_install_name(mh)); ((struct img *)b)->id.name = sizeof(struct flw_dylib);
    ((struct img *)b)->mh.magic = 0; assert(flw_webgl_image(mh, 1) == -1 && !flw_install_name(mh)); ((struct img *)b)->mh.magic = FLW_MH_MAGIC_64;
    /* the slot finder: the GOT section only, never another section holding the same value */
    uintptr_t stock = (uintptr_t)(void *)stock_fn, slide = (uintptr_t)b;
    got[2] = stock; cnst[1] = stock;
    assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == 1 && slots[0] == &got[2]);
    got[3] = stock; assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == 2);
    assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 1) == -1); got[3] = 0;
    assert(flw_find_slots(mh, (intptr_t)slide, 0x1234, slots, 4) == 0);
    ((struct img *)b)->sect[0].size = (uint64_t)pg + 8; assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == -1);   /* past its segment */
    ((struct img *)b)->sect[0].size = 32;
    ((struct img *)b)->seg.cmdsize = 8; assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == -1);
    ((struct img *)b)->seg.cmdsize = sizeof(struct flw_seg) + 2 * sizeof(struct flw_sect);
    ((struct img *)b)->seg.nsects = 9; assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == -1); ((struct img *)b)->seg.nsects = 2;
    /* the installer on a real read-only page */
    assert(flw_find_slots(mh, (intptr_t)slide, stock, slots, 4) == 1);
    uintptr_t *slot = slots[0];
    assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ));
    assert(prot_of(slot) == PROT_READ && prot_of(b) == (PROT_READ | PROT_WRITE));
    assert(((fn_t)*slot)() == (void *)0x5 && stock_calls == 1);
    assert(flw_swap_slot(slot, stock, (uintptr_t)(void *)repl_fn, prot_of(slot), pg) == FLW_OK);
    assert(prot_of(slot) == PROT_READ);                                  /* the page's protection is back */
    assert(((fn_t)*slot)() == (void *)0x7 && repl_calls == 1);          /* callers through the slot reach the replacement */
    assert(stock_fn() == (void *)0x5 && stock_calls == 2);              /* the stock function is untouched and still answers */
    assert(*(fn_t *)&cnst[1] == stock_fn);                               /* other pointers to it are untouched */
    assert(flw_swap_slot(slot, stock, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_NOT_STOCK);   /* already rebound */
    assert(prot_of(slot) == PROT_READ && *slot == (uintptr_t)(void *)repl_fn);
    /* refusals leave the slot alone */
    assert(flw_swap_slot((uintptr_t *)((uint8_t *)slot + 4), stock, 1, PROT_READ, pg) == FLW_BAD);
    assert(flw_swap_slot(slot, (uintptr_t)(void *)repl_fn, stock, PROT_READ, 3000) == FLW_BAD);
    assert(flw_swap_slot(slot, (uintptr_t)(void *)repl_fn, stock, PROT_WRITE, pg) == FLW_BAD);
    assert(flw_swap_slot(slot, (uintptr_t)(void *)repl_fn, stock, -1, pg) == FLW_BAD);
    assert(flw_swap_slot(NULL, 0, 0, PROT_READ, pg) == FLW_BAD && *slot == (uintptr_t)(void *)repl_fn);
    /* a writable page is swapped without protection changes */
    assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ | PROT_WRITE));
    assert(flw_swap_slot(slot, (uintptr_t)(void *)repl_fn, stock, PROT_READ | PROT_WRITE, pg) == FLW_OK && *slot == stock);
    assert(prot_of(slot) == (PROT_READ | PROT_WRITE));
    /* mprotect refused (a read-only shared file mapping cannot become writable): FLW_PROTECT, nothing written */
    char tmpl[] = "/tmp/flw-XXXXXX"; int tfd = mkstemp(tmpl); assert(tfd >= 0);
    uintptr_t words[512] = {0}; words[0] = stock; assert(write(tfd, words, sizeof words) == (ssize_t)sizeof words); close(tfd);
    tfd = open(tmpl, O_RDONLY); assert(tfd >= 0); unlink(tmpl);
    uintptr_t *ro = mmap(NULL, sizeof words, PROT_READ, MAP_SHARED, tfd, 0); assert(ro != MAP_FAILED); close(tfd);
    assert(flw_swap_slot(ro, stock, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_PROTECT && ro[0] == stock);
    assert(flw_swap_slot(ro, 0x99, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_NOT_STOCK);
    munmap(ro, sizeof words);
    /* a slot changed by someone else between the protection change and the swap: nothing written, the protection is back */
    assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ) && *slot == stock);
    race_slot = slot; race_value = 0x1234;
    assert(flw_swap_slot(slot, stock, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_NOT_STOCK);
    assert(prot_of(slot) == PROT_READ && *slot == 0x1234 && !race_slot);
    assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ | PROT_WRITE)); *slot = stock; assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ));
    /* the protection cannot be put back: the slot goes back to the stock entry while the page is still writable (FLW_RESTORE) */
    mprotect_calls = 0; mprotect_fail_at = 2;
    assert(flw_swap_slot(slot, stock, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_RESTORE);
    assert(*slot == stock && ((fn_t)*slot)() == (void *)0x5 && (prot_of(slot) & PROT_WRITE));
    assert(!mprotect(b + 0x1000, (size_t)pg, PROT_READ));
    mprotect_calls = 0; mprotect_fail_at = 1;   /* the first mprotect refused: FLW_PROTECT, nothing written */
    assert(flw_swap_slot(slot, stock, (uintptr_t)(void *)repl_fn, PROT_READ, pg) == FLW_PROTECT && *slot == stock && prot_of(slot) == PROT_READ);
    mprotect_fail_at = 0;
    /* maps parsing */
    assert(flw_maps_prot("1000-2000 r-xp 0 0:0 0 x\n3000-4000 rw-p 0 0:0 0\n", 46, 0x1fff) == (PROT_READ | PROT_EXEC));
    assert(flw_maps_prot("1000-2000 r-xp 0 0:0 0 x\n3000-4000 rw-p 0 0:0 0\n", 46, 0x3000) == (PROT_READ | PROT_WRITE));
    assert(flw_maps_prot("1000-2000 r-xp 0 0:0 0 x\n3000-4000 rw-p 0 0:0 0\n", 46, 0x2000) == -1);
    assert(flw_maps_prot("zz-2000 r-xp\n", 13, 0x1000) == -1);
    /* the GPU helper executable: exactly WebKit's, under the first DYLD_ROOT_PATH entry */
    const char *R = "/Volumes/SystemRoot/s/dn-1/p/runtime-resources";
    assert(flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", R));
    assert(flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU",
                              "/Volumes/SystemRoot/s/dn-1/p/runtime-resources:/other"));
    assert(!flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/Documents/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", R));
    assert(!flw_gpu_helper_exe("/x/GPUExtension.appex/com.apple.WebKit.GPU", R) && !flw_gpu_helper_exe("/S/com.apple.WebKit.GPU.xpc/com.apple.WebKit.GPU", R));
    assert(!flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/WebContentExtension.appex/com.apple.WebKit.WebContent", R));
    assert(!flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPUX", R));
    assert(!flw_gpu_helper_exe("/Volumes/SystemRoot/s/dn-1/p/runtime-resources-x/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", R));
    assert(!flw_gpu_helper_exe("/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", NULL));
    assert(!flw_gpu_helper_exe("/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", ""));
    assert(!flw_gpu_helper_exe("//System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", "/"));
    assert(!flw_gpu_helper_exe(NULL, R) && !flw_gpu_helper_exe("", R));
    /* under Darling the helper sees its path inside the prefix, where the runtime view is mounted at /runtime-resources */
    const char *IN = "/runtime-resources/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU";
    assert(flw_gpu_helper_exe(IN, R) && flw_gpu_helper_exe(IN, "/Volumes/SystemRoot/s/sr-1/p/runtime-resources:/x"));
    assert(!flw_gpu_helper_exe(IN, "/Volumes/SystemRoot/s/dn-1/p/other") && !flw_gpu_helper_exe(IN, "/x/my-runtime-resources"));
    assert(flw_gpu_helper_exe(IN, "/runtime-resources") && !flw_gpu_helper_exe(IN, "//runtime-resources"));   /* the first: exactly ROOT + helper */
    assert(!flw_gpu_helper_exe("/runtime-resources/x/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", R));
    assert(!flw_gpu_helper_exe("/Documents/runtime-resources/System/Library/ExtensionKit/Extensions/GPUExtension.appex/com.apple.WebKit.GPU", R));
    /* the pinned Vulkan directory (files owned by this uid stand for root's) */
    const struct flw_sys S = {t_open_at, t_stat_fd, t_close_fd};
    unsigned int me = (unsigned int)getuid();
    char dir[1024], f[1100], m2[1100]; snprintf(dir, sizeof dir, "%s/vk", argv[1]); assert(!mkdir(dir, 0755));
    for (int i = 0; i < 3; i++) { snprintf(f, sizeof f, "%s/%s", dir, flw_vulkan_files[i]); put(f, 0644); }
    long vfd = flw_vulkan_dir(&S, dir, me); assert(vfd >= 0);
    snprintf(f, sizeof f, "/proc/self/fd/%ld/lvp_icd.json", vfd); int rfd = open(f, O_RDONLY); assert(rfd >= 0); close(rfd);
    snprintf(m2, sizeof m2, "%s.moved", dir); assert(!rename(dir, m2));     /* the descriptor follows the checked directory */
    rfd = open(f, O_RDONLY); assert(rfd >= 0); close(rfd); assert(!rename(m2, dir)); close((int)vfd);
    snprintf(f, sizeof f, "%s/lvp_icd.json", dir); assert(!chmod(f, 0664) && flw_vulkan_dir(&S, dir, me) < 0 && !chmod(f, 0644));
    assert(!chmod(dir, 0757) && flw_vulkan_dir(&S, dir, me) < 0 && !chmod(dir, 0755));
    if (me) assert(!chmod(dir, 01777) && flw_vulkan_dir(&S, dir, me) < 0 && !chmod(dir, 0755));
    snprintf(f, sizeof f, "%s/libvulkan.so.1", dir); snprintf(m2, sizeof m2, "%s/moved", argv[1]);
    assert(!rename(f, m2) && flw_vulkan_dir(&S, dir, me) < 0 && !symlink(m2, f) && flw_vulkan_dir(&S, dir, me) < 0 && !unlink(f) && !rename(m2, f));
    snprintf(m2, sizeof m2, "%s/vlink", argv[1]); assert(!symlink(dir, m2) && flw_vulkan_dir(&S, m2, me) < 0);
    if (me) assert(flw_vulkan_dir(&S, dir, me + 1) < 0);
    snprintf(m2, sizeof m2, "%s/", dir); assert(flw_vulkan_dir(&S, m2, me) < 0);
    snprintf(m2, sizeof m2, "%s/../vk", dir); assert(flw_vulkan_dir(&S, m2, me) < 0);
    assert(flw_vulkan_dir(&S, "vk", me) < 0 && flw_vulkan_dir(&S, NULL, me) < 0);
    vfd = flw_vulkan_dir(&S, dir, me); assert(vfd >= 0); close((int)vfd);
    puts("indium ok");
    return 0;
}
'''


class BridgeReceipt(unittest.TestCase):
    def test_header(self):
        d = safe_tmp(self)
        for sub, mode in (('kit', 0o755), ('kit/lib', 0o755), ('kit/lib/frostline-vulkan', 0o755), ('control', 0o700),
                          ('control/run', 0o700), ('control/run/webgl', 0o700), ('control/other', 0o700), ('guest', 0o700)):
            (d / sub).mkdir()
            os.chmod(d / sub, mode)
        out = build_and_run(self, BRIDGE_PROGRAM, ROOT / 'runtime/linux-webkit-bridge', [str(d)])
        self.assertIn('bridge ok', out)
        self.assertIn('landlock: ', out)
        print('\n' + [line for line in out.splitlines() if line.startswith('landlock:')][0])

    def test_bridge_uses_it(self):
        src = (ROOT / 'runtime/linux-webkit-bridge/webkit_bridge.m').read_text()
        self.assertIn('#include "wkb_webgl.h"', src)
        # the decision is the receipt, read once in the UI role before anything else can use it; no other WebGL variable is read
        snap = body(src, 'static void wkb_webgl_snapshot(void) {', '\n}\n')
        self.assertIn('getenv("FROSTLINE_WK_WEBGL_RECEIPT")', snap)
        # the receipt path is copied, then every WebGL variable leaves the environment (wkb_webgl_scrub), before any return
        self.assertLess(snap.index('snprintf(receipt, sizeof receipt'), snap.index('wkb_webgl_scrub(environ);'))
        self.assertLess(snap.index('wkb_webgl_scrub(environ);'), snap.index('if (!r) return;'))
        # raw Linux calls, the process's own host uid, root as the only kit owner
        self.assertIn('(unsigned int)wkb_linux(WKB_L_GETUID, 0, 0, 0, 0, 0), .kit_owner = 0', snap)
        self.assertIn('wkb_webgl_load(&sys, receipt, &wkb_webgl)', snap)
        self.assertIn('wkb_webgl_ready = !why;', snap)
        self.assertEqual(src.count('getenv("FROSTLINE_WK_WEBGL'), 2)   # the receipt, and the WebContent helper's watch
        opener = body(src, 'static long wkb_l_open_at(', '\n}\n')
        self.assertIn('how == WKB_OPEN_DIR ? WKB_LO_PATH | WKB_LO_DIRECTORY | WKB_LO_NOFOLLOW', opener)
        self.assertIn('how == WKB_OPEN_READ ? WKB_LO_NONBLOCK | WKB_LO_NOFOLLOW', opener)
        self.assertIn('flags | WKB_LO_CLOEXEC', opener)
        for define in ('#define WKB_L_STATX 291', '#define WKB_L_GETUID 174', '#define WKB_LO_NONBLOCK 04000', '#define WKB_LO_DIRECTORY 040000',
                       '#define WKB_LO_NOFOLLOW 0100000', '#define WKB_LO_CLOEXEC 02000000', '#define WKB_LO_PATH 010000000',
                       '#define WKB_L_AT_EMPTY_PATH 0x1000'):   # Linux arm64 UAPI values
            self.assertIn(define, src)
        self.assertIn('return wkb_linux(WKB_L_STATX, fd, (long)"", WKB_L_AT_EMPTY_PATH, 0x7ff /* STATX_BASIC_STATS */, (long)st);', src)
        init = body(src, '    WKB_LOG("ui role loaded");', '\n}\n')
        self.assertLess(init.index('wkb_webgl_snapshot();'), init.index('wkb_install_ui();'))
        # the role of the executable wkb_appex_for picks (one table), the GPU helper only
        appex = body(src, 'static NSString *wkb_appex_for(NSString *bundleID) {', '\n}\n')
        self.assertIn('wkb_helper_for(bundleID.UTF8String)', appex)
        env = body(src, 'static char **wkb_child_env(', 'struct wkb_reap {')
        self.assertIn('const struct wkb_helper *helper = wkb_helper_for(bundle);', env)
        self.assertIn('int webgl = wkb_webgl_ready && helper && helper->role == WKB_ROLE_GPU;', env)
        self.assertIn('if (webgl && wkb_webgl_inherited(*e)) continue;', env)
        # the helper's inserts come from wkb_helper_inserts only (the layer for the WebGL GPU helper, exact guard paths otherwise)
        self.assertIn('wkb_helper_inserts(wkb_self_path(), inserts.UTF8String, &wkb_webgl, webgl, keep, sizeof keep)', env)
        self.assertIn('[out addObject:[@"DYLD_INSERT_LIBRARIES=" stringByAppendingString:@(keep)]];', env)
        self.assertNotIn('addObject:@(wkb_webgl.layer)', env)
        self.assertNotIn('hasSuffix:@"/libFrostlineTLS19.dylib"', src)
        self.assertIn('int nwebgl = webgl ? wkb_webgl_helper_env(&wkb_webgl, webglEnv) : 0;', env)
        self.assertIn('for (int i = 0; i < nwebgl; i++) [out addObject:@(webglEnv[i])];', env)
        self.assertNotIn('webglEnv[', env.replace('[out addObject:@(webglEnv[i])]', '').replace('char webglEnv[', ''))
        self.assertIn('[s hasPrefix:@"FROSTLINE_WK_"]', env)   # the UI-only variables never reach a helper
        # the three UI settings (DOM rendering default, accelerated drawing, GPU features) follow the receipt only
        ui = body(src, 'static void wkb_install_ui(void) {', 'static void wkb_image_added(')
        self.assertIn('@"WebKit2GPUProcessForDOMRendering": @(wkb_webgl_ready != 0)', ui)
        self.assertIn('if (wkb_webgl_ready)\n                WKB_LOG("ui WKWebView init: accelerated drawing kept (WebGL on)");', ui)
        self.assertIn('&& wkb_webgl_ready) {', ui)


    def test_a_refused_request_is_logged_and_unchanged(self):
        src = (ROOT / 'runtime/linux-webkit-bridge/webkit_bridge.m').read_text()
        env = body(src, 'static char **wkb_child_env(', 'struct wkb_reap {')
        # only a WebContent helper of a launch without WebGL watches
        self.assertIn('if (!wkb_webgl_ready && helper && helper->role == WKB_ROLE_WEBCONTENT) '
                      '[out addObject:@"FROSTLINE_WK_WEBGL_WATCH=1"];', env)
        helper = body(src, '    if (getenv("FROSTLINE_WK_SERVICE")) {', '    WKB_LOG("ui role loaded");')
        self.assertIn('if (getenv("FROSTLINE_WK_WEBGL_WATCH")) wkb_watch_webgl();', helper)
        asked = body(src, 'static void *wkb_webgl_asked(void) {', '\n}\n')
        self.assertIn('void *device = wkb_metal_device();', asked)
        self.assertTrue(asked.rstrip().endswith('return device;'))   # Metal's own answer
        self.assertIn('!device && ', asked)
        self.assertIn('strstr(caller.dli_sname, "GraphicsContextGL")', asked)
        # the line the core looks for
        go = (ROOT / 'canon/go/service/webgl/watch.go').read_text()
        self.assertIn('Mark = "frostline-webgl-wanted"', go)
        self.assertIn('WKB_LOG("frostline-webgl-wanted: ', asked)
        self.assertIn('wkb_rebind("/WebCore.framework/WebCore", ', body(src, 'static void wkb_watch_webgl(void) {', '\n}\n'))


class SavedSetting(unittest.TestCase):
    def test_tokens(self):
        for tokens, saved, want in (
                ({'lean'}, False, ({'lean'}, '')),
                ({'lean'}, 'learned', ({'lean', 'webgl'}, 'learned')),
                ({'lean'}, 'set', ({'lean', 'webgl'}, 'set')),
                ({'nowebgl'}, 'set', ({'webgl'}, 'set')),   # over what a recipe replays
                ({'lean', 'webgl'}, 'off', ({'lean'}, '')),
                ({'webgl'}, None, ({'webgl'}, '')),
                ({'nowebgl'}, '', ({'nowebgl'}, '')),
                ({'webgl', 'nowebgl'}, False, ({'nowebgl'}, ''))):
            self.assertEqual(launch.webgl_tokens(tokens, saved), want, (tokens, saved))
        self.assertIn('nowebgl', launch.ACCEPTED_TOKENS)

    def test_wiring(self):
        src = (ROOT / 'canon/stack/runner/launch.py').read_text()
        self.assertIn("INSTALLED and not args.xct and os.environ.get('FROSTLINE_WEBGL_SAVED'))", src)
        # applied before anything reads the webgl token
        self.assertLess(src.index('tokens, webgl_by = webgl_tokens('), src.index("'webgl' in tokens) and INSTALLED"))
        up = (ROOT / 'canon/stack/tools/frostline_commands/up_effects.py').read_text()
        self.assertIn('env.pop("FROSTLINE_WEBGL_SAVED", None)', up)
        self.assertIn('env["FROSTLINE_WEBGL_SAVED"] = saved', up)
        self.assertIn('(not said or "variant" in intent.replayed)', up)   # a replayed recipe is not the caller's word
        self.assertIn('r"^webgl launch: on, (learned|set)$"', up)
        self.assertIn("print('webgl launch: on, ' + webgl_by, flush=True)", src)


class IndiumWebGLMode(unittest.TestCase):
    def test_header(self):
        out = build_and_run(self, INDIUM_PROGRAM, ROOT / 'runtime/indium-metal', [str(safe_tmp(self))])
        self.assertIn('indium ok', out)

    def test_layer_uses_it(self):
        src = (ROOT / 'runtime/indium-metal/FLIndiumMetal.mm').read_text()
        self.assertIn('#include "fl_webgl.h"', src)
        self.assertFalse((ROOT / 'runtime/indium-metal/fl_callers.h').exists())
        self.assertNotIn('FROSTLINE_INDIUM_METAL_CALLERS', src)   # no caller mode an app could enter
        init = body(src, '__attribute__((constructor)) static void fl_init(void) {', '\n}\n')
        # the mode needs the key AND WebKit's GPU helper executable; anything else refuses and loads nothing
        gate = body(init, 'if (const char *wg = getenv("FROSTLINE_INDIUM_WEBGL"))', 'fl_webgl_mode = 1;')
        self.assertIn('strcmp(wg, "gpu-helper") || _NSGetExecutablePath(exe, &en) || !flw_gpu_helper_exe(exe, getenv("DYLD_ROOT_PATH"))', gate)
        self.assertIn('return; }', gate)
        # in the mode: no CAMetalLayer swizzle, no GOT rebinder for other images, no scope=all
        mode = body(init, '    if (fl_webgl_mode) {', '        return;\n    }')
        self.assertIn('fl_webgl_init();', mode)
        self.assertLess(init.index('    if (fl_webgl_mode) {'), init.index('@selector(nextDrawable)'))
        if 'fl_sendEvent' in init:   # #1156's rest cap swizzles UIApplication sendEvent:, never in the GPU helper
            self.assertLess(init.index('    if (fl_webgl_mode) {'), init.index('fl_sendEvent'))
        self.assertLess(init.index('    if (fl_webgl_mode) {'), init.index('_dyld_register_func_for_add_image(fl_image_added)'))
        self.assertIn('fl_scope_all = !fl_webgl_mode && scope && !strcmp(scope, "all");', init)
        self.assertIn('apple = fl_webgl_mode ? 3 : v ? atoi(v) : 0;', src)
        self.assertIn('if (fl_webgl_mode && (!dir || dir[0] != \'/\')) { fl_webgl_refuse(', src)   # no default Vulkan driver
        # webgl mode: the Vulkan files only through the pinned root-owned directory (flw_vulkan_dir), raw Linux calls, root only
        bind = body(src, 'static bool fl_vulkan_bind(void) {', '\n}\n')
        pin = body(bind, '    if (fl_webgl_mode) {', '\n    }\n')
        for need in ('long vfd = fl_webgl_vulkan_dir(dir);', 'if (vfd < 0) { fl_webgl_refuse(', 'return false; }',
                     'snprintf(pinned, sizeof pinned, "/proc/self/fd/%ld", vfd);', 'dir = pinned;'):
            self.assertIn(need, pin)
        self.assertLess(bind.index('dir = pinned;'), bind.index('snprintf(icd, sizeof icd, "%s/lvp_icd.json", dir)'))
        self.assertIn('return flw_vulkan_dir(&sys, dir, 0 /* root only */);', src)
        self.assertIn('(dir ? PATH | DIRECTORY : NONBLOCK) | NOFOLLOW | CLOEXEC', src)
        self.assertIn('NONBLOCK = 04000, DIRECTORY = 040000, NOFOLLOW = 0100000, CLOEXEC = 02000000, PATH = 010000000', src)
        self.assertIn('fl_linux5(291 /* statx */, fd, (long)"", 0x1000 /* AT_EMPTY_PATH */, 0x7ff, (long)st)', src)
        self.assertIn('if (!fl_layer_on || fl_webgl_mode || !path) return 0;', src)            # SpriteKit switch off
        # Metal's own entry, verified before anything is rebound; listed images only; the live answer, never frozen
        wi = body(src, 'static void fl_webgl_init(void) {', '\n}\n')
        for need in ('strcmp(name, FLW_METAL)', 'strcmp(d.dli_sname, "MTLCreateSystemDefaultDevice")', '(uintptr_t)d.dli_saddr != m',
                     'm < lo || m >= lo + len', 'fl_webgl_metal = m;', '_dyld_register_func_for_add_image(fl_webgl_image_added);'):
            self.assertIn(need, wi)
        self.assertLess(wi.index('fl_webgl_refuse('), wi.index('fl_webgl_metal = m;'))
        added = body(src, 'static void fl_webgl_image_added(', '\n}\n')
        self.assertIn('flw_webgl_image(mh, lo && (uintptr_t)mh >= lo && (uintptr_t)mh < lo + len)', added)
        self.assertIn('if (which < 0 || !fl_webgl_metal) return;', added)
        self.assertIn('flw_find_slots(mh, slide, fl_webgl_metal, slots, 4)', added)
        self.assertIn('flw_swap_slot(slots[i], fl_webgl_metal, (uintptr_t)(void *)fl_webgl_device, prot, getpagesize())', added)
        self.assertIn('if (e == FLW_RESTORE) fl_webgl_page_writable(flw_images[which]);\n        else if (e != FLW_OK) fl_webgl_refuse(', added)
        writable = body(src, 'static void fl_webgl_page_writable(const char *image) {', '\n}\n')
        self.assertIn('"webgl-got-page-left-writable"', writable)
        self.assertIn('"stock-metal-page-writable"', writable)
        self.assertNotIn('fl_webgl_refuse', writable)
        dev = body(src, 'static void *fl_webgl_device(void) {', '\n}\n')
        self.assertIn('void *sys = ((void *(*)(void))fl_webgl_metal)();\n    if (sys) return sys;\n', dev)
        self.assertNotIn('fl_system_device', dev)


def fake_kit(root, ro=True, files=True):
    """An installed kit's runtime additions: the kit's own tree KIT/derive/additions-car/files/resources (owned by this uid,
    standing for root) and the launch's derived copy STATE/derived/additions-car (additions.verify's record names that copy),
    plus a read-only view record and a control folder. -> (kit lib folder, additions record, kit home, control, view)"""
    kit_home = Path(root) / 'kit'
    lib = kit_home / 'derive/additions-car/files/resources/usr/lib'
    derived = Path(root) / 'state/derived/additions-car'
    (lib / 'frostline-vulkan').mkdir(parents=True)
    (derived / 'resources/usr/lib/frostline-vulkan').mkdir(parents=True)
    d = lib / 'frostline-vulkan'
    while d != Path(root):
        os.chmod(d, 0o755)
        d = d.parent
    rows = []
    if files:
        for rel, data in [('usr/lib/libFrostlineIndiumMetal.dylib', b'kit-layer')] + \
                         [('usr/lib/frostline-vulkan/' + n, n.encode()) for n in runner.WEBGL_VULKAN]:
            for base in (lib.parent.parent, derived / 'resources'):
                (base / rel).write_bytes(data)
                os.chmod(base / rel, 0o644)
            rows.append({'relative': rel, 'source': str(derived / 'resources' / rel), 'sha256': runner.hashlib.sha256(data).hexdigest()})
    additions = {'directory': str(derived), 'resources': rows + [{'relative': 'usr/share/x', 'source': '/x', 'sha256': '0'}]}
    view = {'view_generation': {'mount': {'options': 'ro,relatime' if ro else 'rw,relatime'}}}
    control = Path(root) / 'control/20261125T000000Z-abcd'
    control.mkdir(parents=True)
    return lib, additions, kit_home, control, view


class RunnerWebGLSetup(unittest.TestCase):
    def setUp(self):
        self.root = safe_tmp(self)
        self.me = os.getuid()

    def test_kit_layer_receipt(self):
        lib, additions, kit_home, control, view = fake_kit(self.root)
        env, rec = runner.webgl_setup(control, view, additions, kit_home, msl_cache='/s/flmsl/0123456789ab', kit_owner=self.me)
        receipt = control / 'webgl/receipt'
        self.assertEqual(env, {'FROSTLINE_CHILD_ENV_FROSTLINE_WK_WEBGL_RECEIPT': '/Volumes/SystemRoot' + str(receipt)})
        # the kit's own files, where the kit keeps them (never the prefix or its runtime-resources mount)
        self.assertEqual(receipt.read_text(), 'frostline-webgl/1\nlayer=/Volumes/SystemRoot%s\nvulkan_dir=%s\nmsl_cache=/s/flmsl/0123456789ab\n'
                         % (lib / 'libFrostlineIndiumMetal.dylib', lib / 'frostline-vulkan'))
        self.assertNotIn('runtime-resources', receipt.read_text())
        self.assertNotIn('state/derived', receipt.read_text())   # never the launch user's derived copy
        self.assertEqual(oct(receipt.stat().st_mode & 0o777), '0o600')   # writable by mode: only Landlock refuses the guest
        self.assertEqual(oct((control / 'webgl').stat().st_mode & 0o777), '0o700')
        self.assertEqual(rec['layer_sha256'], runner.hashlib.sha256(b'kit-layer').hexdigest())
        self.assertEqual(rec['layer'], str(lib / 'libFrostlineIndiumMetal.dylib'))
        self.assertFalse(rec['overlay'])
        self.assertEqual(sorted(rec['vulkan']), sorted(runner.WEBGL_VULKAN))
        self.assertIn("GPU helper", rec['scope'])

    def test_overlay_layer_goes_to_the_control_folder(self):
        lib, additions, kit_home, control, view = fake_kit(self.root)
        seen = []

        def copy(src, dst, digest):
            seen.append((src, dst, digest))
            dst.write_bytes(b'overlay')
            os.chmod(dst, 0o755)   # as frostline_overlay.copy_to_prefix leaves it
            return digest
        env, rec = runner.webgl_setup(control, view, additions, kit_home, overlay_source=Path('/o/lib.dylib'), overlay_digest='d' * 64, copy=copy,
                                      kit_owner=self.me)
        self.assertEqual(seen, [(Path('/o/lib.dylib'), control / 'webgl/libFrostlineIndiumMetal.dylib', 'd' * 64)])
        self.assertEqual(oct((control / 'webgl/libFrostlineIndiumMetal.dylib').stat().st_mode & 0o777), '0o600')   # a control file
        self.assertIn('layer=/Volumes/SystemRoot%s\n' % (control / 'webgl/libFrostlineIndiumMetal.dylib'),
                      (control / 'webgl/receipt').read_text())
        self.assertIn('vulkan_dir=%s\n' % (lib / 'frostline-vulkan'), (control / 'webgl/receipt').read_text())
        self.assertNotIn('msl_cache', (control / 'webgl/receipt').read_text())
        self.assertEqual(rec['layer_sha256'], 'd' * 64)   # the hash of the artifact actually selected
        self.assertTrue(rec['overlay'])
        self.assertNotIn('/bin/', (control / 'webgl/receipt').read_text())

    def test_refusals(self):
        lib, additions, kit_home, control, view = fake_kit(self.root)
        for kw, text in ((dict(uitest_target=True), "UI test's app under test"),):
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me, **kw)
            self.assertIn(text, str(e.exception))
        for bad in (None, {}, {'view_generation': {}}, {'view_generation': {'mount': {'options': 'rw,relatime'}}},
                    {'view_generation': {'mount': {'options': 'rorw'}}}):
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, bad, additions, kit_home, kit_owner=self.me)
            self.assertIn('read-only resource view', str(e.exception))
        for bad in (None, {}, {'resources': []}, {'resources': additions['resources'][1:]}):
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, view, bad, kit_home, kit_owner=self.me)
            self.assertIn('does not provision', str(e.exception))
        # kit files the launch user could change: another owner than root (the default), writable by others, a link, changed bytes
        if self.me:
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, view, additions, kit_home)
            self.assertIn('root-owned', str(e.exception))
        layer = lib / 'libFrostlineIndiumMetal.dylib'
        for change, undo in ((lambda: os.chmod(layer, 0o664), lambda: os.chmod(layer, 0o644)),
                             (lambda: os.chmod(lib, 0o775), lambda: os.chmod(lib, 0o755)),
                             (lambda: os.chmod(lib / 'frostline-vulkan/lvp_icd.json', 0o646), lambda: os.chmod(lib / 'frostline-vulkan/lvp_icd.json', 0o644))):
            change()
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me)
            self.assertIn('root-owned', str(e.exception))
            undo()
        for home in (None, '', 'relative/kit'):
            with self.assertRaises(SystemExit) as e:
                runner.webgl_setup(control, view, additions, home, kit_owner=self.me)
            self.assertIn('installed kit', str(e.exception))
        (lib / 'frostline-vulkan/libvulkan_lvp.so').unlink()   # in the derived copy only: the kit's own file is required
        with self.assertRaises(SystemExit) as e:
            runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me)
        self.assertIn('root-owned', str(e.exception))
        (lib / 'frostline-vulkan/libvulkan_lvp.so').write_bytes(b'libvulkan_lvp.so')
        os.chmod(lib / 'frostline-vulkan/libvulkan_lvp.so', 0o644)
        layer.write_bytes(b'other')
        with self.assertRaises(SystemExit) as e:
            runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me)
        self.assertIn('sealed digest', str(e.exception))
        layer.write_bytes(b'kit-layer')
        self.assertFalse((control / 'webgl').exists())
        src = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
        self.assertIn("os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)", src)
        # a receipt is written once (exclusive create): a second setup in the same run is refused
        runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me)
        with self.assertRaises(FileExistsError):
            runner.webgl_setup(control, view, additions, kit_home, kit_owner=self.me)

    def test_kit_file(self):
        lib, additions, kit_home, control, view = fake_kit(self.root)
        layer = lib / 'libFrostlineIndiumMetal.dylib'
        self.assertTrue(runner.webgl_kit_file(layer, self.me))
        if self.me:
            self.assertFalse(runner.webgl_kit_file(layer))   # root only by default
        (self.root / 'kitlink').symlink_to(self.root / 'kit')
        self.assertFalse(runner.webgl_kit_file(str(layer).replace(str(self.root / 'kit'), str(self.root / 'kitlink')), self.me))
        self.assertFalse(runner.webgl_kit_file(lib, self.me))                      # a directory
        self.assertFalse(runner.webgl_kit_file(lib / 'missing', self.me))
        self.assertFalse(runner.webgl_kit_file('relative/libFrostlineIndiumMetal.dylib', self.me))
        self.assertFalse(runner.webgl_kit_file(str(lib) + '/../lib/libFrostlineIndiumMetal.dylib', self.me))

    def test_the_launch_parser_takes_webgl_with_msl_cache(self):
        # one --msl-cache (#1514's) for indiummetal and webgl: a second registration fails every launch at argparse
        from types import SimpleNamespace
        config = runner.stack_config(self.root, self.root / 'stack/runner/run.py', installed=False, xctest=False)
        parser = runner.launch_parser(config, SimpleNamespace(cli_opt_in=lambda parser: None))
        args, _ = parser.parse_known_args(['--core-record', 'c.json', '--core-sha256', 'c', '--app-directory', 'A.app',
                                           '--runtime-composition', 'r.json', '--runtime-receipt', 'r',
                                           '--webgl', '--webkit-bridge', '--msl-cache', '/s/flmsl/0123456789ab'])
        self.assertTrue(args.webgl)
        self.assertEqual(args.msl_cache, '/s/flmsl/0123456789ab')

    def test_run_py_wiring(self):
        src = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
        self.assertIn("ap.add_argument('--webgl'", src)
        self.assertIn("ap.add_argument('--msl-cache'", src)
        block = body(src, '        if args.webgl:   # webgl lane', '        # lab 2 C180')
        self.assertIn("raise SystemExit('--webgl needs --webkit-bridge')", block)
        self.assertIn('webgl_setup(', block)
        self.assertIn("control, record.get('resource_view'), record.get('runtime_additions'), os.environ.get('FROSTLINE_HOME'),", block)
        self.assertIn("overlay_source=overlay_paths.get('indium_metal')", block)
        # a launch without a dev overlay has no overlay module (lab 3 12-02: every plain webgl launch died with
        # AttributeError: 'NoneType' object has no attribute 'copy_to_prefix')
        self.assertIn('copy=overlay.copy_to_prefix if overlay is not None else None,', block)
        self.assertIn("uitest_target=(record.get('uitest_target_job') or {}).get('tag') == 'uitarget'", block)
        self.assertNotIn('view_services', block)
        self.assertIn("applied_overlays['indium_metal'] = record['webgl']['layer_sha256']", block)
        self.assertNotIn('DYLD_INSERT_LIBRARIES', block)   # the app child itself does not load the layer
        self.assertNotIn('FROSTLINE_WK_WEBGL', src.replace('FROSTLINE_WK_WEBGL_RECEIPT', ''))
        self.assertIn("'indium_metal': args.indium_metal or args.webgl", src)
        # flmslc requests (#1514): only the checked req/ folder of the host-space cache is granted, with or without an overlay,
        # and the WebGL receipt names the cache only when that grant was made (msl_request_folder: lstat chain, owner, mode)
        self.assertIn("*(['--allow-output', str(msl_requests)] if msl_requests else []),", src)
        req = body(src, '    msl_requests = None\n', '    applied_overlays = {}')
        self.assertIn("msl_requests = msl_request_folder(args.msl_cache, workspace.output_root())", req)
        self.assertIn("raise SystemExit('--msl-cache needs the guest write guard", req)
        self.assertIn("msl_cache=args.msl_cache if msl_requests else None", block)
        ind = body(src, '        if args.indium_metal:   # lab 3 0249', '        if args.webgl:   # webgl lane')
        self.assertIn("if msl_requests:", ind)
        self.assertEqual(ind.count("env['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_MSL_CACHE'] = args.msl_cache"), 1)


if __name__ == '__main__':
    unittest.main()
