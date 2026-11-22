"""active density r2 review of #1179: the raw bootstrap request evidence (bootstrap_evidence.h, bootstrap_evidence_store).

<frames> is guest-writable, so the evidence directory is not trusted because it exists: it is pinned (O_DIRECTORY|O_NOFOLLOW) or
refused, files are created relative to the pinned descriptor, a failure to store is advisory and never ends the request loop, and
the flat switch and the device-host layout keep their names. Built with the host cc under AddressSanitizer/UBSan."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "bootstrap_evidence.h"

static int exists(const char *p) { struct stat st; return lstat(p, &st) == 0; }
static int content_is(const char *p, const char *want, size_t n) {
    char buf[256]; FILE *f = fopen(p, "rb"); if (!f) return 0;
    size_t got = fread(buf, 1, sizeof buf, f); fclose(f);
    return got == n && !memcmp(buf, want, n);
}
static int entries(const char *dir) { int n = 0; DIR *d = opendir(dir); struct dirent *e; if (!d) return -1; while ((e = readdir(d))) if (e->d_name[0] != '.') n++; closedir(d); return n; }
#define CHECK(c) do { if (!(c)) { printf("FAIL %d: %s\n", __LINE__, #c); bad++; } } while (0)

int main(int argc, char **argv) {
    (void)argc;
    char frames[300], device[300], path[600], outside[300];
    const char *root = argv[1], *mode = argv[2];
    int bad = 0;
    snprintf(frames, sizeof frames, "%s/frames", root);
    snprintf(device, sizeof device, "%s/device", root);
    snprintf(outside, sizeof outside, "%s/outside", root);
    mkdir(frames, 0700); mkdir(device, 0700); mkdir(outside, 0700);
    struct bootstrap_evidence e;
    const char msg[] = "raw-bootstrap-bytes";
    if (!strcmp(mode, "default")) {
        bootstrap_evidence_init(&e, frames, NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == 0);
        CHECK(bootstrap_evidence_store(&e, 1, msg, sizeof msg) == 0);
        snprintf(path, sizeof path, "%s/bootstrap/bootstrap-1.msg", frames);
        CHECK(content_is(path, msg, sizeof msg));
        snprintf(path, sizeof path, "%s/bootstrap-0.msg", frames);
        CHECK(!exists(path));   /* nothing flat */
        CHECK(entries(frames) == 1);
        CHECK(bootstrap_evidence_store(&e, 1, msg, sizeof msg) == EEXIST);   /* O_EXCL: an existing name is refused, not overwritten */
    } else if (!strcmp(mode, "flat")) {
        bootstrap_evidence_init(&e, frames, NULL, 1);
        CHECK(bootstrap_evidence_store(&e, 7, msg, sizeof msg) == 0);
        snprintf(path, sizeof path, "%s/bootstrap-7.msg", frames);
        CHECK(content_is(path, msg, sizeof msg));
        snprintf(path, sizeof path, "%s/bootstrap", frames);
        CHECK(!exists(path));   /* the switch does not even create the directory */
    } else if (!strcmp(mode, "device")) {
        bootstrap_evidence_init(&e, frames, device, 0);
        CHECK(bootstrap_evidence_store(&e, 3, msg, sizeof msg) == 0);
        snprintf(path, sizeof path, "%s/bootstrap-3.msg", device);
        CHECK(content_is(path, msg, sizeof msg));
        CHECK(entries(frames) == 0);
    } else if (!strcmp(mode, "file-in-the-way")) {
        /* an ordinary file at the directory name: before the fix the cached "exists" made every open fail with ENOTDIR and the
           service died. Now: flat names, the file is untouched, every request is still stored or reported, never fatal. */
        snprintf(path, sizeof path, "%s/bootstrap", frames);
        FILE *f = fopen(path, "wb"); fputs("guest", f); fclose(f);
        bootstrap_evidence_init(&e, frames, NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == 0);
        CHECK(e.state == 2 && e.pin_errno == ENOTDIR);
        snprintf(path, sizeof path, "%s/bootstrap-0.msg", frames);
        CHECK(content_is(path, msg, sizeof msg));
        snprintf(path, sizeof path, "%s/bootstrap", frames);
        CHECK(content_is(path, "guest", 5));
    } else if (!strcmp(mode, "symlink-dir")) {
        /* a symlink at the directory name must not carry evidence out of <frames> */
        snprintf(path, sizeof path, "%s/bootstrap", frames);
        CHECK(symlink(outside, path) == 0);
        bootstrap_evidence_init(&e, frames, NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == 0);
        CHECK(e.state == 2 && (e.pin_errno == ELOOP || e.pin_errno == ENOTDIR));   /* the kernel says which */
        CHECK(entries(outside) == 0);
    } else if (!strcmp(mode, "swap-after-pin")) {
        /* the directory is pinned: renaming it away and planting a symlink at its name changes nothing */
        bootstrap_evidence_init(&e, frames, NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == 0);
        char moved[400]; snprintf(moved, sizeof moved, "%s/moved", frames);
        snprintf(path, sizeof path, "%s/bootstrap", frames);
        CHECK(rename(path, moved) == 0);
        CHECK(symlink(outside, path) == 0);
        CHECK(bootstrap_evidence_store(&e, 1, msg, sizeof msg) == 0);
        CHECK(entries(outside) == 0);
        snprintf(path, sizeof path, "%s/moved/bootstrap-1.msg", frames);
        CHECK(content_is(path, msg, sizeof msg));
    } else if (!strcmp(mode, "leaf-symlink")) {
        /* a symlink planted at an evidence file name is refused (O_EXCL|O_NOFOLLOW), the target is not written */
        bootstrap_evidence_init(&e, frames, NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == 0);
        char target[400]; snprintf(target, sizeof target, "%s/target", outside);
        snprintf(path, sizeof path, "%s/bootstrap/bootstrap-5.msg", frames);
        CHECK(symlink(target, path) == 0);
        CHECK(bootstrap_evidence_store(&e, 5, msg, sizeof msg) == EEXIST);
        CHECK(!exists(target));
        CHECK(bootstrap_evidence_store(&e, 6, msg, sizeof msg) == 0);   /* the next request is still kept */
    } else if (!strcmp(mode, "unusable-storage-is-advisory")) {
        /* no device directory at all: the store reports an errno and returns; the caller's loop goes on (no exit) */
        bootstrap_evidence_init(&e, frames, "/nonexistent/device", 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) == ENOENT);
        CHECK(bootstrap_evidence_store(&e, 1, msg, sizeof msg) == ENOENT);
        /* and an unwritable frames directory */
        bootstrap_evidence_init(&e, "/nonexistent/frames", NULL, 0);
        CHECK(bootstrap_evidence_store(&e, 0, msg, sizeof msg) != 0);
        CHECK(bootstrap_evidence_store(&e, 1, msg, sizeof msg) != 0);
    }
    printf("%s %s\n", mode, bad ? "MISMATCH" : "ok");
    return bad != 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'requires a C compiler')
class BootstrapEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='display-evid-')
        cls.addClassCleanup(cls.tmp.cleanup)
        src = Path(cls.tmp.name) / 'evidence.c'
        src.write_text(PROGRAM)
        cls.exe = Path(cls.tmp.name) / 'evidence'
        subprocess.run(['cc', '-std=gnu11', '-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=undefined', '-Wall', '-Wextra',
                        '-Werror', '-I', str(HERE.parent), str(src), '-o', str(cls.exe)], check=True, capture_output=True, timeout=120)

    def run_mode(self, mode):
        with tempfile.TemporaryDirectory(prefix='evid-') as root:
            p = subprocess.run([str(self.exe), root, mode], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, ASAN_OPTIONS='detect_leaks=1'))
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(mode + ' ok', p.stdout)

    def test_default_layout_is_the_bootstrap_directory(self):
        self.run_mode('default')

    def test_flat_switch_keeps_flat_names(self):
        self.run_mode('flat')

    def test_device_host_layout_is_unchanged(self):
        self.run_mode('device')

    def test_a_file_at_the_directory_name_falls_back_to_flat(self):
        self.run_mode('file-in-the-way')

    def test_a_symlink_at_the_directory_name_is_refused(self):
        self.run_mode('symlink-dir')

    def test_the_directory_is_pinned_against_a_later_swap(self):
        self.run_mode('swap-after-pin')

    def test_a_planted_leaf_symlink_is_not_followed(self):
        self.run_mode('leaf-symlink')

    def test_a_storage_failure_is_a_return_code_not_an_exit(self):
        self.run_mode('unusable-storage-is-advisory')


if __name__ == '__main__':
    unittest.main()
