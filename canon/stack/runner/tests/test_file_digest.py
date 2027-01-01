"""DisplayHost reads a pinned framework through once (runtime/arm-genuine-ca/file_digest.h): the header in a host program of two objects, as
DisplayHost has several, with a digest made up here that counts the bytes it is given."""

import ast
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[4]
SOURCE = ast.parse((REPO / "runtime/app-runner/run.py").read_text())
RUN: dict = {"os": os, "time": time}   # the runner's function alone, and its number
exec(compile(ast.Module([n for n in SOURCE.body if "checked_file" == getattr(n, "name", "") or
                         isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "CHECKED_FILE_YOUNG_NS"], []), "run.py", "exec"), RUN)
DIGEST = r"""
#ifndef MADE_UP_DIGEST
#define MADE_UP_DIGEST
#include <stdint.h>
#include <string.h>
#define CC_SHA256_DIGEST_LENGTH 32
typedef uint32_t CC_LONG;
typedef struct { uint64_t h; } CC_SHA256_CTX;
extern unsigned long hashed;
static inline int CC_SHA256_Init(CC_SHA256_CTX *c) { c->h = 14695981039346656037u; return 1; }
static inline int CC_SHA256_Update(CC_SHA256_CTX *c, const void *p, CC_LONG n) {
    hashed += n;
    for (CC_LONG i = 0; i < n; i++) c->h = (c->h ^ ((const unsigned char *)p)[i]) * 1099511628211u;
    return 1;
}
static inline int CC_SHA256_Final(unsigned char *d, CC_SHA256_CTX *c) { for (int i = 0; i < 4; i++) memcpy(d + 8 * i, &c->h, 8); return 1; }
#endif
"""
OTHER = r"""
#include "file_digest.h"
int other_is(int fd, const char *hex) { return fl_file_is(fd, hex); }
unsigned other_count(void) { return fl_files_count; }
"""
# a line `PATH HEX` asks for one file, in this object or ("+" before it) in the other; the answer is the result and the bytes that were hashed
MAIN = r"""
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include "file_digest.h"
unsigned long hashed;
int other_is(int fd, const char *hex);
unsigned other_count(void);
int main(void) {
    char line[8192], path[4096], hex[128];
    while (fgets(line, sizeof(line), stdin)) {
        int other = line[0] == '+';
        if (sscanf(line + other, "%4095s %127s", path, hex) != 2) return 2;
        int fd = open(path, O_RDONLY);
        if (fd < 0) return 3;
        if (!strcmp(hex, "?")) {   /* the file holds the runner's rows */
            char rows[4096] = {0};
            if (read(fd, rows, sizeof(rows) - 1) < 0) return 6;
            printf("%d\n", fl_files_checked(rows));
        } else if (!strcmp(hex, "-")) {
            unsigned char d[32];
            if (fl_file_digest(fd, d)) return 4;
            for (int i = 0; i < 32; i++) printf("%02x", d[i]);
            printf("\n");
        } else {
            lseek(fd, 3, SEEK_SET);   /* where the caller stands in the file does not matter */
            int e = other ? other_is(fd, hex) : fl_file_is(fd, hex);
            printf("%s %lu\n", !e ? "same" : e == EACCES ? "another" : strerror(e), hashed);
        }
        fflush(stdout);
        close(fd);
        hashed = 0;
    }
    return other_count() == fl_files_count ? 0 : 5;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class FileDigest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        d = Path(tmp.name)
        (d / "CommonCrypto").mkdir()
        for name, text in {"CommonCrypto/CommonDigest.h": DIGEST, "main.c": MAIN, "other.c": OTHER}.items():
            (d / name).write_text(text)
        cls.exe = d / "main"
        build = subprocess.run(
            ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-g", "-fsanitize=address,undefined", "-pthread", "-DFL_FILE_YOUNG_NS=50000000ll"]
            + ["-I", str(d), "-I", str(REPO / "runtime/arm-genuine-ca"), str(d / "main.c"), str(d / "other.c"), "-o", str(cls.exe)],
            capture_output=True,
            text=True,
        )
        assert build.returncode == 0, build.stderr

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "image"
        self.file.write_bytes(os.urandom(200_000))
        self.run_ = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.ended)
        self.digest = self.old()

    def old(self, path: Path | None = None) -> str:
        """the file's digest, asked once it is old enough to be remembered"""
        time.sleep(0.08)
        return self.ask("-", path)

    def ended(self) -> None:
        self.run_.communicate(timeout=20)
        self.assertEqual(self.run_.returncode, 0)   # both objects hold one table

    def ask(self, hex_: str, path: Path | None = None, other: bool = False) -> str:
        assert self.run_.stdin and self.run_.stdout
        self.run_.stdin.write(f"{'+' * other}{path or self.file} {hex_}\n")
        self.run_.stdin.flush()
        return self.run_.stdout.readline().strip()

    def test_a_file_is_read_once_in_all_objects(self) -> None:
        link = self.file.with_name("by-another-name")
        link.symlink_to(self.file)
        for other in (False, True):
            self.assertEqual(self.ask(self.digest, other=other), "same 0")
            self.assertEqual(self.ask(self.digest, link, other), "same 0")

    def test_what_is_known_of_a_file_is_still_compared(self) -> None:
        for wrong in ("0" * 64, self.digest[:-1], self.digest + "0", self.digest[:-1] + ("0" if self.digest[-1] != "0" else "1")):
            self.assertEqual(self.ask(wrong), "another 0")

    def test_any_change_reads_it_again(self) -> None:
        size, was = self.file.stat().st_size, self.file.stat()
        with self.file.open("r+b") as f:   # one byte, and the time of writing put back: when it was changed is the kernel's alone
            f.seek(size - 1)
            last = f.read(1)
            f.seek(size - 1)
            f.write(bytes([last[0] ^ 1]))
        os.utime(self.file, ns=(was.st_atime_ns, was.st_mtime_ns))
        self.assertEqual(self.file.stat().st_mtime_ns, was.st_mtime_ns)
        self.assertEqual(self.ask(self.digest), f"another {size}")
        changed = self.old()
        self.assertEqual(self.ask(changed), "same 0")
        copy = self.file.with_name("copy")
        shutil.copy2(self.file, copy)
        os.replace(copy, self.file)   # the same bytes and time in another file
        self.assertEqual(self.ask(changed), f"same {size}")   # too young to be told from a change that follows at once
        self.assertEqual(self.ask(changed), f"same {size}")
        self.assertEqual(self.old(), changed)
        self.assertEqual(self.ask(changed), "same 0")
        self.file.chmod(0o600 if self.file.stat().st_mode & 0o077 else 0o644)
        self.assertEqual(self.ask(changed), f"same {size}")

    def test_more_files_than_it_keeps(self) -> None:
        digests = {}
        for n in range(20):
            path = self.file.with_name(f"image{n}")
            path.write_bytes(bytes([n]) * 100)
            digests[path] = ""
        digests = {path: self.old(path) for path in digests}
        said = [self.ask(digest, path) for path, digest in digests.items()]
        self.assertEqual(said, ["same 0"] * 15 + ["same 100"] * 5)   # with the first file sixteen

    def test_the_runner_says_nothing_of_a_file_that_changed_moments_before(self) -> None:
        header = (REPO / "runtime/arm-genuine-ca/file_digest.h").read_text()
        self.assertIn(f"#define FL_FILE_YOUNG_NS {RUN['CHECKED_FILE_YOUNG_NS']}ll\n", header)
        self.file.touch()
        self.assertEqual(RUN["checked_file"](self.file, "ab" * 32, lambda path: "ab" * 32), "")
        self.assertIsNone(RUN["checked_file"](self.file, "ab" * 32, lambda path: "cd" * 32))

        def slow(_path: object) -> str:   # old enough when it has been read, and too young before
            time.sleep(0.3)
            return "ab" * 32

        with mock.patch.dict(RUN, CHECKED_FILE_YOUNG_NS=200_000_000):
            self.file.touch()
            self.assertEqual(RUN["checked_file"](self.file, "ab" * 32, slow), "")

    def test_what_the_runner_checked_is_not_read_here(self) -> None:
        runner = RUN["checked_file"]
        young = mock.patch.dict(RUN, CHECKED_FILE_YOUNG_NS=50_000_000)   # as the program here is built
        young.start()
        self.addCleanup(young.stop)
        image, rows = self.file.with_name("framework"), self.file.with_name("rows")
        image.write_bytes(os.urandom(70_000))
        time.sleep(0.08)
        digest = "ab" * 32   # a digest no content here has: who answers "same" went by the runner's word
        row = runner(image, digest, lambda path: digest)
        self.assertIsNone(runner(image, digest, lambda path: "cd" * 32))
        whole = row + row.replace("ab", "0f")
        for text, taken in ((row[:-1], 0), ("x" + row, 0), (row.replace(digest, digest[2:]), 0), ("", 0), (row, 1), (whole, 2), (row + "junk", 1)):
            rows.write_text(text)
            self.assertEqual(self.ask("?", rows), str(taken), text)
        self.assertEqual(self.ask(digest, image), "same 0")
        self.assertEqual(self.ask("0f" * 32, image), "another 0")
        was = image.stat()
        image.write_bytes(os.urandom(70_000))
        os.utime(image, ns=(was.st_atime_ns, was.st_mtime_ns))
        self.assertEqual(self.ask(digest, image), "another 70000")


if __name__ == "__main__":
    unittest.main()
