"""A file by its number (runtime/linux-ui-observer/file_by_number.h): what the core cannot say of a number that another process saw is
looked for below the job's home. fsgetpath of the hosted jobs (job_identity.c) is compiled here from its own source and asked for real files."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = (ROOT / "runtime/app-runner/job_identity.c").read_text()
PROVIDER = (ROOT / "runtime/linux-xpc-service/xpc_service_role.m").read_text()
HEADER = ROOT / "runtime/linux-ui-observer/file_by_number.h"

HARNESS = r"""
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#define fsid_t darwin_fsid_t
typedef struct { int32_t val[2]; } fsid_t;
#include "HEADER"
CODE
static int answer; static int asked;
static ssize_t core(char *buf, size_t size, fsid_t *fsid, uint64_t id) {
    (void)size; (void)fsid; (void)id; asked++;
    if (answer > 0) { strcpy(buf, "/of the core"); return answer; }
    errno = -answer; return -1;
}
static int failed;
#define EXPECT(what) do { if (!(what)) { printf("line %d: %s (errno %d)\n", __LINE__, #what, errno); failed = 1; } } while (0)
int main(int argc, char **argv) {
    (void)argc; char buf[PATH_MAX]; struct stat st; fsid_t fsid = {{0, 0}};
    fl_real_fsgetpath = core; setenv("HOME", argv[1], 1);
    if (lstat(argv[2], &st)) return 9;
    fsid.val[0] = (int32_t)st.st_dev;
    answer = 13; EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == 13 && !strcmp(buf, "/of the core"));      /* what the core knows stays */
    answer = -ENOENT; EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == -1 && errno == ENOENT && asked == 2);   /* iOS 26.5: as the core says */
    fl_one_table = true; asked = 1; EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == (ssize_t)strlen(argv[2]) + 1 && !strcmp(buf, argv[2]));
    EXPECT(fl_fsgetpath(buf, strlen(argv[2]), &fsid, st.st_ino) == -1 && errno == ENOSPC);
    EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, 1) == -1 && errno == ENOENT);                                          /* no such file */
    fsid.val[0]++; EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == -1 && errno == ENOENT); fsid.val[0]--;     /* another volume's */
    answer = -EINVAL; EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == -1 && errno == EINVAL);                /* another error is no question */
    answer = -ENOENT; unsetenv("HOME"); EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == -1 && errno == ENOENT);
    EXPECT(asked == 7);
    setenv("HOME", argv[1], 1); char up[PATH_MAX]; strcpy(up, argv[1]);                                                /* from the home to the root */
    for (;;) {
        EXPECT(!lstat(up, &st)); fsid.val[0] = (int32_t)st.st_dev;
        EXPECT(fl_fsgetpath(buf, sizeof buf, &fsid, st.st_ino) == (ssize_t)strlen(up) + 1 && !strcmp(buf, up));
        if (!up[1]) break;
        char *cut = strrchr(up, '/'); cut[cut == up] = 0;
    }
    lstat(argv[2], &st);
    unsigned budget = 3; EXPECT(!fl_file_by_number(argv[1], st.st_dev, st.st_ino, 12, &budget, buf) && !budget);        /* the walk ends */
    budget = 50000; EXPECT(!fl_file_by_number(argv[1], st.st_dev, st.st_ino, 1, &budget, buf) && budget);
    return failed;
}
"""


class FileByNumber(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "no host cc")
    def test_a_number_nobody_asked_for_here_is_looked_for(self) -> None:
        code = "#include <stdbool.h>\nstatic bool fl_one_table;" + SOURCE.split("static bool fl_one_table;", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            (home / "a/b/c").mkdir(parents=True)
            for i in range(9):
                (home / f"name{i}").write_text("")
            (home / "a/again").symlink_to("b")   # a link is not followed
            wanted = home / "a/b/c/photo"
            wanted.write_text("x")
            source, program = Path(d) / "t.c", Path(d) / "t"
            source.write_text(HARNESS.replace("HEADER", str(HEADER)).replace("CODE\n", code))
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", str(source), "-o", str(program)], check=True)
            ran = subprocess.run([str(program), str(home), str(wanted)], capture_output=True, text=True, timeout=30)
        self.assertEqual((ran.returncode, ran.stdout), (0, ""))

    def test_ios_27_is_told_by_its_one_table(self) -> None:
        added = SOURCE.split("static void fl_add_image(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("int shared = fl_shared_rebind(", added)
        self.assertIn("if (shared) fl_one_table = true;", added)
        self.assertEqual(SOURCE.count("fl_one_table = "), 1)

    def test_both_users_have_the_one_walk(self) -> None:
        for text in (SOURCE, PROVIDER):
            self.assertIn('#include "../linux-ui-observer/file_by_number.h"', text)
            self.assertNotIn("readdir(", text)
        self.assertIn("fl_file_by_number(home, (dev_t)dev, (ino_t)id, 12, &budget, out)", PROVIDER)


if __name__ == "__main__":
    unittest.main()
