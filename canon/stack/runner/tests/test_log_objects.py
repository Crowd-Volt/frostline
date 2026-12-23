"""Host tests (ASan/UBSan) for the log objects of a phone whose system log is off: runtime/linux-ui-observer/fl_log_objects.h (the table)
and log_objects.m (which entries it may move, and that the runner builds it in).

1. The table: one object per subsystem and category, the same one for the same pair, from many threads too; a copy of the disabled
   object; the disabled one itself without a name, when it is not the kind that is never freed, and when all pairs are taken.
2. The entry: the four instructions of os_log_create in iOS 26.5 may run at another address; branches and address loads may not.
On a phone only: that Swift's OSLog goes through it, what a log call costs, and a log that is switched on."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBS = REPO / "runtime" / "linux-ui-observer"

TABLE = r"""
#include <stdio.h>
#include "fl_log_objects.h"
static int failed;
#define EXPECT(what) do { if (!(what)) { printf("line %d: %s\n", __LINE__, #what); failed = 1; } } while (0)
static struct { void *kind; int32_t counts[2]; char rest[FL_LOG_OBJECT - 16]; } off = {&failed, {INT32_MAX, INT32_MAX}, {7, [FL_LOG_OBJECT - 17] = 9}};
static void *at[8][500];
static void *work(void *arg) {
    void **out = arg;
    char name[16];
    for (int i = 0; i < 500; i++) {
        snprintf(name, sizeof name, "c%d", i);
        out[i] = fl_log_object(&off, "threads", name);
    }
    return NULL;
}
int main(void) {
    void *one = fl_log_object(&off, "app", "one"), *two = fl_log_object(&off, "app", "two");
    EXPECT(one && two && one != two && one != (void *)&off);
    EXPECT(fl_log_object(&off, "app", "one") == one && fl_log_object(&off, "app", "two") == two);
    EXPECT(fl_log_object(&off, "other", "one") != one);
    EXPECT(fl_log_object(&off, "appo", "ne") != one && fl_log_object(&off, "ap", "pone") != one);   /* where one name ends counts */
    EXPECT(fl_log_object(&off, "", "") && fl_log_object(&off, "", "") != one);
    EXPECT(!memcmp(one, &off, FL_LOG_OBJECT));
    for (int i = FL_LOG_OBJECT; i < FL_LOG_ROOM; i++) EXPECT(((char *)one)[i] == 0);
    EXPECT(!fl_log_object(&off, NULL, "one") && !fl_log_object(&off, "app", NULL));
    off.counts[0] = 1;
    EXPECT(!fl_log_object(&off, "app", "one"));
    off.counts[0] = INT32_MAX; off.counts[1] = 0;
    EXPECT(!fl_log_object(&off, "app", "one"));
    off.counts[1] = INT32_MAX;
    pthread_t t[8];
    for (int i = 0; i < 8; i++) pthread_create(&t[i], NULL, work, at[i]);
    for (int i = 0; i < 8; i++) pthread_join(t[i], NULL);
    for (int i = 1; i < 8; i++) EXPECT(!memcmp(at[0], at[i], sizeof at[0]));
    for (int i = 0; i < 499; i++) EXPECT(at[0][i] && at[0][i] != at[0][i + 1]);
    char name[16];
    void *before = one;
    for (int i = 0; i < 300; i++) {   /* more than there are rows: the same category, another subsystem */
        snprintf(name, sizeof name, "s%d", i);
        void *now = fl_log_object(&off, name, "one");
        EXPECT(now && now != before && now != one);
        before = now;
    }
    int made = 0;
    for (int i = 0; i < FL_LOG_PAIRS; i++) {
        snprintf(name, sizeof name, "%d", i);
        made += fl_log_object(&off, "many", name) != NULL;
    }
    EXPECT(made < FL_LOG_PAIRS && fl_log_pairs == FL_LOG_PAIRS);
    EXPECT(!fl_log_object(&off, "many", "one more") && fl_log_object(&off, "app", "one") == one);
    return failed;
}
"""


def body(name: str) -> str:
    """The function NAME of log_objects.m, as it is written there."""
    found = re.search(
        r"^static [^\n]*\b" + name + r"\([^\n]*\{\n.*?^\}$",
        (OBS / "log_objects.m").read_text(),
        re.S | re.M,
    )
    assert found, name
    return found.group(0)


ENTRY = r"""
#include <stdint.h>
#include <stdio.h>
@MOVABLE@
int main(void) {
    static const uint32_t yes[] = {0xa9bb67fa, 0xa9015ff8, 0xa90257f6, 0xa9034ff4, 0xa9047bfd, 0x910103fd, 0xd10043ff, 0xd503237f};
    static const uint32_t no[] = {0x14000001, 0x94000001, 0xb4000040, 0x54000040, 0x90000088, 0x10000008, 0x58000050, 0xf9414108,
                                  0xa9434ff4, 0xa9015033, 0xaa0103f6, 0xd65f03c0};
    int failed = 0;
    for (unsigned i = 0; i < sizeof yes / sizeof *yes; i++) if (!movable(yes[i])) { printf("%x may move\n", yes[i]); failed = 1; }
    for (unsigned i = 0; i < sizeof no / sizeof *no; i++) if (movable(no[i])) { printf("%x may not\n", no[i]); failed = 1; }
    return failed;
}
"""


@unittest.skipUnless(shutil.which("cc") or shutil.which("clang"), "no C compiler")
class LogObjects(unittest.TestCase):
    def run_program(self, source: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            program = Path(d) / "t.c"
            program.write_text(source)
            cc = shutil.which("clang") or "cc"
            built = subprocess.run(
                [
                    cc,
                    "-std=gnu11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-g",
                    "-fsanitize=address,undefined",
                    "-I",
                    str(OBS),
                    str(program),
                    "-o",
                    f"{d}/t",
                    "-lpthread",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(built.returncode, 0, built.stderr[-3000:])
            ran = subprocess.run(
                [f"{d}/t"],
                capture_output=True,
                text=True,
                timeout=120,
                env={"ASAN_OPTIONS": "detect_leaks=0"},
            )  # the objects stay for good
            return (
                ""
                if ran.returncode == 0
                else ran.stdout + ran.stderr[-3000:] + f"exit {ran.returncode}"
            )

    def test_one_object_for_each_category(self) -> None:
        self.assertEqual(self.run_program(TABLE), "")

    def test_only_a_frame_is_moved(self) -> None:
        self.assertEqual(
            self.run_program(ENTRY.replace("@MOVABLE@", body("movable"))), ""
        )

    def test_only_the_disabled_answer_is_replaced(self) -> None:
        program = r"""
#include <stdio.h>
struct os_log_s { char bytes[64]; } _os_log_disabled;
typedef void *(*CreateFn)(const char *, const char *);
static struct os_log_s apple, own;
static int disabled, asked, full;
static void *real(const char *s, const char *c) { (void)s; (void)c; return disabled ? (void *)&_os_log_disabled : (void *)&apple; }
static CreateFn g_real = real;
static void *fl_log_object(const void *d, const char *s, const char *c) { asked++; return d == &_os_log_disabled && *s == 's' && *c == 'c' && !full ? &own : 0; }
@CREATE@
int main(void) {
    if (create("s", "c") != &apple || asked) return 1;
    disabled = 1;
    if (create("s", "c") != &own || asked != 1) return 2;
    full = 1;
    return create("s", "c") != &_os_log_disabled;
}
"""
        self.assertEqual(
            self.run_program(program.replace("@CREATE@", body("create"))), ""
        )

    def test_of_two_copies_in_a_process_one_works(self) -> None:
        """An extension loads two of our libraries. `protected`: a library sees its own mark and others find it, as always on iOS."""
        copy = """
#include <stdio.h>
#include "first_copy.h"
FL_FIRST_COPY(the_mark)
__attribute__((constructor)) static void start(void) { if (fl_first_copy()) puts(NAME); }
"""
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            header = (OBS / "first_copy.h").read_text()
            self.assertEqual(header.count('visibility("default")'), 1)
            (d / "first_copy.h").write_text(header.replace('"default"', '"protected"'))
            (d / "copy.c").write_text(copy)
            (d / "main.c").write_text("int main(void) { return 0; }")
            both = [d / "libone.so", d / "libtwo.so"]
            cc = [
                shutil.which("clang") or "cc",
                "-D_GNU_SOURCE",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-I",
                str(d),
            ]
            for lib in both:
                name = f'-DNAME="{lib.stem}"'
                build = [*cc, "-shared", "-fPIC", name]
                subprocess.run([*build, d / "copy.c", "-o", lib], check=True)
            for order in both, both[::-1]:
                link = ["-Wl,--no-as-needed", *order, f"-Wl,-rpath,{d}"]
                subprocess.run([*cc, d / "main.c", *link, "-o", d / "app"], check=True)
                said = subprocess.run([d / "app"], capture_output=True, text=True)
                self.assertEqual(said.stdout, order[0].stem + "\n")

    def test_the_runner_builds_it_into_every_library_an_app_loads(self) -> None:
        run = (REPO / "runtime/app-runner/run.py").read_text()
        self.assertIn("observer_o2('log-objects-compile', 'log_objects.m')", run)
        # an app's extensions and the app under a UI test load no observer, but these two libraries
        self.assertIn(
            "['-lobjc', '-framework', 'Foundation'], [xl_obj])",
            run[run.index("xl_obj = log_objects(") :][:600],
        )
        # and there it is linked in, in front of what starts threads while the library loads
        self.assertIn("objs = [*more, obj]", run)
        self.assertIn("'/bin/' + name, *objs, '-o', lib", run)
        self.assertIn("ht_objs, ht_fw = [log_objects('hosted_log_objects.o'", run)
        self.assertIn("FrostlineHostedTree.dylib', *ht_objs, '-o', ht_lib", run)
        source = (OBS / "log_objects.m").read_text()
        self.assertIn('getenv("FROSTLINE_LOG_OBJECTS")', source)
        self.assertIn("|| !fl_first_copy()) return;", source)
        self.assertLess(
            source.index("!movable(site[i])"), source.index("fl_entry_write(site")
        )


if __name__ == "__main__":
    unittest.main()
