"""The account name of a hosted job (runtime/app-runner/job_identity.c, FROSTLINE_JOB_UID=<uid>:<name>): the icon service keeps its drawn
icons only when their owner has the name _iconservices and the system's version file can be read. The two answers are compiled here from the
library's own source and asked as Foundation asks; then who gets a name (run.py) and that the launcher has room for it (launcher.c).
On a phone only: that the service asks through these two functions and keeps its folder."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = (ROOT / "runtime/app-runner/job_identity.c").read_text()
LAUNCHER = (ROOT / "runtime/arm-display/launcher.c").read_text()
RUNNER = (ROOT / "runtime/app-runner/run.py").read_text()

HARNESS = r"""
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#define FL_OWN_APPS "own"
struct passwd { char *pw_name, *pw_passwd; uid_t pw_uid; gid_t pw_gid; char *pw_class, *pw_gecos, *pw_dir, *pw_shell; };   /* Darwin's */
static uid_t fl_uid = 501;
static gid_t fl_gid = 501;
%s
static int failed, asked, given_flags, given_mode;
static char given[2][PATH_MAX];
#define EXPECT(what) do { if (!(what)) { printf("line %%d: %%s\n", __LINE__, #what); failed = 1; } } while (0)
static struct passwd phone = {.pw_name = "mobile", .pw_uid = 7};
static int accounts(uid_t uid, struct passwd *p, char *buf, size_t size, struct passwd **out) {
    (void)buf; (void)size;
    if (uid == 9) return EIO;
    *out = NULL;
    if (uid == 7) { *p = phone; *out = p; }
    return 0;
}
static int have_version, other_error;
static int files(const char *path, int flags, ...) {
    va_list ap; va_start(ap, flags);
    given_mode = flags & O_CREAT ? va_arg(ap, int) : -1; va_end(ap);
    given_flags = flags;
    snprintf(given[asked++ %% 2], PATH_MAX, "%%s", path);
    if (other_error) { errno = other_error; return -1; }
    if (!strncmp(path, "/root/", 6) || !strcmp(path, "/there") || have_version) return 42;
    errno = ENOENT;
    return -1;
}
#define VERSION "/System/Library/CoreServices/SystemVersion.plist"
int main(void) {
    struct passwd p, *r = &p;
    char buf[64];
    fl_name = "_iconservices"; fl_real_getpwuid_r = accounts; fl_real_open = files;
    EXPECT(!fl_getpwuid_r(501, &p, buf, sizeof buf, &r) && r == &p && !strcmp(p.pw_name, "_iconservices") && p.pw_uid == 501);
    EXPECT(!*p.pw_passwd && !*p.pw_dir && !*p.pw_shell && !*p.pw_gecos && !*p.pw_class);
    EXPECT(!fl_getpwuid_r(501, &p, buf, 14, &r) && r == &p);
    r = &p;
    EXPECT(fl_getpwuid_r(501, &p, buf, 13, &r) == ERANGE);                        /* the caller comes again with more room */
    EXPECT(!fl_getpwuid_r(7, &p, buf, sizeof buf, &r) && r && !strcmp(p.pw_name, "mobile"));   /* an account the phone has */
    fl_uid = 7;                                                                   /* also when it is the job's own */
    EXPECT(!fl_getpwuid_r(7, &p, buf, sizeof buf, &r) && r && !strcmp(p.pw_name, "mobile"));
    fl_uid = 501;
    EXPECT(!fl_getpwuid_r(502, &p, buf, sizeof buf, &r) && !r);                   /* nobody stays nobody */
    EXPECT(fl_getpwuid_r(9, &p, buf, sizeof buf, &r) == EIO);

    EXPECT(!fl_own_apps());                                                       /* asked anew at each call, only a plain file counts */
    fclose(fopen("own", "w")); EXPECT(fl_own_apps());
    if (geteuid()) { chmod("own", 0); EXPECT(!fl_own_apps()); chmod("own", 0600); }
    EXPECT(!rename("own", "elsewhere") && !symlink("elsewhere", "own") && !fl_own_apps());
    EXPECT(!unlink("own") && !mkdir("own", 0700) && !fl_own_apps());
    EXPECT(!rmdir("own") && !fl_own_apps());

    unsetenv("SIMULATOR_ROOT");
    EXPECT(fl_open(VERSION, O_RDONLY) == -1 && errno == ENOENT && asked == 1);
    setenv("SIMULATOR_ROOT", "/root", 1); asked = 0;
    EXPECT(fl_open(VERSION, O_RDONLY | O_CLOEXEC) == 42 && asked == 2 && !strcmp(given[1], "/root" VERSION) && given_flags == (O_RDONLY | O_CLOEXEC));
    asked = 0; have_version = 1;
    EXPECT(fl_open(VERSION, O_RDONLY) == 42 && asked == 1);                       /* a phone that has the file reads its own */
    asked = 0; have_version = 0; other_error = EMFILE;
    EXPECT(fl_open(VERSION, O_RDONLY) == -1 && errno == EMFILE && asked == 1);
    asked = 0; other_error = 0;
    EXPECT(fl_open(VERSION "x", O_RDONLY) == -1 && errno == ENOENT && asked == 1);
    EXPECT(fl_open("/there", O_RDWR | O_CREAT, 0640) == 42 && given_mode == 0640);
    asked = 0;                                                                    /* the runtime's file is only ever read */
    EXPECT(fl_open(VERSION, O_RDWR) == -1 && errno == ENOENT && asked == 1);
    EXPECT(fl_open(VERSION, O_RDONLY | O_CREAT, 0600) == -1 && errno == ENOENT && asked == 2);
    char *longest = malloc(PATH_MAX); memset(longest, 'a', PATH_MAX - 1); longest[PATH_MAX - 1] = 0;
    setenv("SIMULATOR_ROOT", longest, 1); asked = 0;
    EXPECT(fl_open(VERSION, O_RDONLY) == -1 && errno == ENOENT && asked == 1);
    free(longest);
    return failed;
}
"""


class JobAccountName(unittest.TestCase):
    def test_the_two_answers(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        if cc is None:
            self.skipTest("no C compiler")
        start = SOURCE.index("static const char *fl_name;")
        answers = SOURCE[start : SOURCE.index("static void fl_patch(")]
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.c", Path(tmp) / "t"
            src.write_text(HARNESS % answers)
            flags = [
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Wno-format-truncation",
                "-fsanitize=address,undefined",
            ]
            made = subprocess.run(
                [cc, *flags, "-o", exe, src], capture_output=True, text=True
            )
            self.assertEqual(made.returncode, 0, made.stderr)
            ran = subprocess.run(
                [exe], cwd=tmp, capture_output=True, text=True, timeout=60
            )
        self.assertEqual((ran.returncode, ran.stdout + ran.stderr), (0, ""))

    def test_a_job_with_a_name_gets_these_two_and_nothing_else(self) -> None:
        names = re.search(r"names\[FL_N\] = \{([^}]*)\}", SOURCE)
        assert names is not None
        self.assertEqual(
            re.findall(r'"(\w+)"', names[1]),
            ["getuid", "geteuid", "getgid", "getegid", "statfs", "fstatfs"]
            + ["getfsstat", "fsgetpath", "getpwuid_r", "open"],
        )
        self.assertIn("enum { FL_NAMED = 8, FL_N = 10 };", SOURCE)
        self.assertIn(
            "for (int k = fl_name ? FL_NAMED : 0; k < nk; k++)",
            SOURCE,
        )
        self.assertIn(
            'int nk = fl_name ? FL_N : va && !strcmp(va, "0") ? 4 : FL_NAMED;',
            SOURCE,
        )

    def test_the_name_is_only_given_while_the_runtimes_own_apps_ran(self) -> None:
        """the file is asked for at each start of the service, before anything of it is changed"""
        start = SOURCE[SOURCE.index("static void fl_job_identity_init(void)") :]
        gate = start.index("if (name && !fl_own_apps()) return;")
        self.assertLess(gate, start.index("fl_targets[k] = dlsym"))
        self.assertLess(gate, start.index("_dyld_register_func_for_add_image("))
        path = re.search(r'#define FL_OWN_APPS "/([^"]+)"', SOURCE)
        assert path is not None
        self.assertIn(f"ICON_OWN_APPS = '{path[1]}'", RUNNER)

    def test_only_the_icon_service_has_a_name(self) -> None:
        self.assertIn(
            "job_users.append('%s=501%s' % (tag, ':' + job['UserName'] if tag == 'iconservicesagent' else ''))",
            RUNNER,
        )
        self.assertIn(
            "ju = os.environ.get('FROSTLINE_JOB_USERNAME', 'fileproviderd,geod,iconservicesagent')",
            RUNNER,
        )

    def test_the_launcher_has_room_for_the_name(self) -> None:
        spec = LAUNCHER[LAUNCHER.index('"LINUX_DISPLAY_JOB_USERS"') :]
        room = re.search(r"char uidv\[(\d+)\]", spec)
        assert room is not None
        self.assertGreater(int(room[1]), len("501:_iconservices"))


if __name__ == "__main__":
    unittest.main()
