"""XCUIApplication.resetAuthorizationStatus(for:) on a phone whose app has no privacy text, so that DisplayHost answers TCC itself
(tccd_stub.c): XCTest's daemon may have an answer forgotten, nobody else may. Both sides are compiled here from their own sources."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
STUB = (ROOT / "runtime/arm-display/tccd_stub.c").read_text()
LAUNCHER = (ROOT / "runtime/arm-display/launcher.c").read_text()


def function(source: str, head: str) -> str:
    """the function that begins with HEAD, to the brace in the first column that ends it"""
    start = source.index(head)
    return source[start : source.index("\n}\n", start) + 3]


DAEMON = "//var/lib/frostline/cache/runtimes/ios/RuntimeRoot/usr/libexec/testmanagerd"
JOBS = r"""
#include <stdio.h>
#include <string.h>
struct spec { char tag[64], prog[256]; int ext, top_app, live; };
static struct spec daemon_specs[1]; static long daemon_pids[1] = {7}; static int daemon_count = 1;
%s
int main(int argc, char **argv) {
    snprintf(daemon_specs[0].tag, 64, "%%s", argv[1]); snprintf(daemon_specs[0].prog, 256, "%%s", argv[2]);
    daemon_specs[0].ext = argv[3][0] == 'e'; daemon_specs[0].top_app = argv[3][0] == 'a'; daemon_specs[0].live = argv[3][0] != 'd';
    printf("%%d%%d\n", cv_job_tcc_resets(7), cv_job_tcc_resets(8)); return 0;
}
"""
SERVICE = r"""
#include <dlfcn.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef const char **xpc_object_t;
static const char *xpc_dictionary_get_string(xpc_object_t m, const char *k) { for (; *m; m += 2) if (!strcmp(*m, k)) return m[1]; return NULL; }
#define TC_LOG(...) fprintf(stderr, __VA_ARGS__)
static struct { char exe[512], bundle[256], service[128]; uint64_t value; } tc_records[4];
static struct { char bundle[256], service[128]; uint64_t value; } tc_set[4];
static unsigned tc_nrecords, tc_nset; static bool tc_set_seen; static char tc_set_path[8] = "x"; static int full;
static void tc_set_load(void) { if (!tc_set_seen) { tc_nset = 1; strcpy(tc_set[0].bundle, "a.app"); strcpy(tc_set[0].service, "photos"); tc_set_seen = true; } }
static int tc_set_save(void) { return full; }
int cv_job_tcc_resets(long pid) { return pid == 7; }
%s
static void kept(const char *b, const char *s) { strcpy(tc_records[tc_nrecords].bundle, b); strcpy(tc_records[tc_nrecords++].service, s); }
int main(int argc, char **argv) {
    const char *msg[] = {"client_type", argv[2], "client", argv[3], "service", argv[4], NULL};
    full = argc > 5; kept("a.app", "photos"); kept("b.app", "photos"); kept("a.app", "camera"); tc_set_load();
    int ok = tc_reset_for(atoi(argv[1]), msg);
    printf("%%d set=%%u asked=%%u\n", ok, tc_nset, tc_nrecords); return 0;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class PermissionReset(unittest.TestCase):
    def build(self, text: str) -> str:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source, program = Path(folder.name) / "p.c", Path(folder.name) / "p"
        source.write_text(text)
        subprocess.run(
            ["cc", "-D_GNU_SOURCE", "-Wall", "-Wno-unused-function", "-rdynamic"]
            + [str(source), "-o", str(program), "-ldl"],
            check=True,
        )
        return str(program)

    def said(self, *command: str) -> str:
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def test_only_xctests_own_daemon_may(self) -> None:
        parts = [
            function(LAUNCHER, "static int tcc_job_of("),
            function(LAUNCHER, "static int tcc_sealed_job("),
            function(
                LAUNCHER,
                '__attribute__((visibility("default"))) int cv_job_tcc_resets(',
            ),
        ]
        jobs = self.build(JOBS % "".join(parts))
        self.assertEqual(self.said(jobs, "testmanagerd", DAEMON, "job"), "10")
        for tag, program, kind in (
            ("assetsd", DAEMON, "job"),
            ("testmanagerd", DAEMON, "app"),
            ("testmanagerd", DAEMON, "extension"),
            ("testmanagerd", DAEMON, "dead"),
            ("testmanagerd", "//home/u/Hello.app/usr/libexec/testmanagerd", "job"),
            ("testmanagerd", DAEMON.replace("usr", "../usr"), "job"),
        ):
            with self.subTest(tag=tag, program=program, kind=kind):
                self.assertEqual(self.said(jobs, tag, program, kind), "00")

    def test_one_answer_of_one_app_is_forgotten(self) -> None:
        heads = ("int tc_set_find(", "void tc_forget(", "bool tc_reset_for(")
        both = "".join(function(STUB, f"static {head}") for head in heads)
        service = self.build(SERVICE % both)
        ask = ("bundle", "a.app", "photos")
        self.assertEqual(self.said(service, "7", *ask), "1 set=0 asked=2")
        self.assertEqual(
            self.said(service, "7", "bundle", "a.app", "motion"), "1 set=1 asked=3"
        )
        self.assertEqual(self.said(service, "8", *ask), "0 set=1 asked=3")
        self.assertEqual(
            self.said(service, "7", "path", "a.app", "photos"), "0 set=1 asked=3"
        )
        not_kept = self.said(service, "7", *ask, "the file cannot be written")
        self.assertTrue(not_kept.startswith("0 "), not_kept)
        self.assertTrue(not_kept.endswith("asked=3"), not_kept)

    def test_the_daemon_hears_yes(self) -> None:
        handle = function(STUB, "static void tc_handle(")
        self.assertRegex(
            handle,
            re.compile(
                r'"TCCAccessResetInternal"\) && tc_reset_for\(pid, msg\)\) \{\s*if \(reply\) \{ xpc_dictionary_set_bool\(reply, "result", true\)'
            ),
        )


if __name__ == "__main__":
    unittest.main()
