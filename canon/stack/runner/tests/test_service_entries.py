"""An app's extension on iOS 27: xpc_main and two more of libxpc's functions lead to ours at their entry (xpc_service_role.m).

iOS 26 has a slot for every function that a library calls in another one, and the slots are rewritten. Apple's own library cache of iOS 27
has none: the calls go straight to the function. So there the first 16 bytes of the function are written, once, before anything calls it.
The pieces are cut out of the source and run here on functions made of the same words Apple's begin with.
"""

import platform
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
SOURCE = (RUNTIME / "linux-xpc-service/xpc_service_role.m").read_text()


def function(name: str) -> str:
    """The function NAME of xpc_service_role.m, as it is written there."""
    found = re.search(
        r"^static [^\n]*\b" + name + r"\([^\n]*\{\n.*?^\}$", SOURCE, re.S | re.M
    )
    assert found, name
    return found.group(0)


PROGRAM = r"""
#define _GNU_SOURCE
#include <stdio.h>
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "entry_patch.h"
@MAY_END@
@LEAD_ENTRY@
static int ours(int x) { return x + 1000; }
int failed;
#define EXPECT(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); failed = 1; } } while (0)
typedef int (*fn)(int);
/* xpc_main of 24B8117: a frame, then the argument is kept; here it goes on to return the argument */
static const uint32_t whole[] = {0xa9be4ff4, 0xa9017bfd, 0x910043fd, 0xaa0003f3, 0xaa1303e0, 0xa9417bfd, 0xa8c24ff4, 0xd65f03c0};
int main(void) {
    static const uint32_t ends[] = {0xd65f03c0, 0xd65f0bff, 0xd65f0fff, 0xd61f0200, 0xd71f0a11, 0x14000001, 0x17ffffa1};
    static const uint32_t goes_on[] = {0xd63f0200, 0x97fffe5b, 0x54000001, 0xaa0003f3, 0xa9be4ff4, 0xd503237f, 0xd10143ff, 0x90000161};
    for (unsigned i = 0; i < sizeof ends / 4; i++) if (!fxs_may_end(ends[i])) { printf("%x may end\n", ends[i]); failed = 1; }
    for (unsigned i = 0; i < sizeof goes_on / 4; i++) if (fxs_may_end(goes_on[i])) { printf("%x goes on\n", goes_on[i]); failed = 1; }
    size_t page = (size_t)getpagesize();
    for (int at = 0; at < 4; at++) {   /* a function begins at any word; the last one lies across two pages */
        uint32_t *code = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        uint32_t *site = at == 3 ? code + page / 4 - 2 : code + 8 + at;
        memcpy(site, whole, sizeof whole);
        uint32_t before = site[-1], after = site[4];
        FL_ENTRY_FLUSH(code, 2 * page);
        EXPECT(!mprotect(code, 2 * page, PROT_READ | PROT_EXEC));
        EXPECT(((fn)site)(7) == 7);
        EXPECT(!fxs_lead_entry(site, (const void *)ours));
        EXPECT(((fn)site)(7) == 1007);
        EXPECT(site[-1] == before && site[4] == after);
    }
    for (int k = 0; k < 4; k++) {   /* a function that ends within its 16 bytes: what follows is another one's */
        uint32_t *code = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0), copy[4];
        memcpy(code, whole, sizeof whole);
        code[k] = 0xd65f03c0;
        memcpy(copy, code, 16);
        EXPECT(fxs_lead_entry(code, (const void *)ours) != NULL);
        EXPECT(!memcmp(copy, code, 16));
    }
    return failed;
}
"""


class TheEntry(unittest.TestCase):
    @unittest.skipUnless(platform.machine() == "aarch64", "arm64 code runs here")
    @unittest.skipUnless(shutil.which("cc") or shutil.which("clang"), "no C compiler")
    def test_every_call_comes_to_ours_and_a_short_function_is_left_alone(self) -> None:
        program = PROGRAM.replace("@MAY_END@", function("fxs_may_end"))
        program = program.replace("@LEAD_ENTRY@", function("fxs_lead_entry"))
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "t.c"
            source.write_text(program)
            built = subprocess.run(
                [
                    shutil.which("clang") or "cc",
                    "-std=gnu11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I",
                    str(RUNTIME / "linux-ui-observer"),
                    str(source),
                    "-o",
                    f"{d}/t",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(built.returncode, 0, built.stderr[-3000:])
            ran = subprocess.run([f"{d}/t"], capture_output=True, text=True, timeout=60)
            self.assertEqual((ran.returncode, ran.stdout), (0, ""))


class OnlyWhereTheCallsAreDirect(unittest.TestCase):
    def test_ios_26_keeps_its_slots(self) -> None:
        """no entry is written unless fxs_calls_are_direct() says so, and it says so from iOS 27 on"""
        self.assertIn("majorVersion >= 27", function("fxs_calls_are_direct"))
        calls = re.findall(r"^.*fxs_lead_entry\(\(uint32_t \*\).*$", SOURCE, re.M)
        self.assertEqual(len(calls), 1)
        self.assertRegex(calls[0], r"^\s*if \(fxs_calls_are_direct\(\)\) FXS_LOG\(")
        self.assertEqual(SOURCE.count("fl_entry_write("), 1)

    def test_the_slots_are_rewritten_on_both(self) -> None:
        """the app's own program has slots on iOS 27 too: the pass over the images stays"""
        body = function("fxs_image_added")
        self.assertLess(
            body.index("fxs_lead_entry"), body.index("fxs_rebind_into(x, _dyld")
        )


class TheScreenOfAnExtension(unittest.TestCase):
    """runningboard_stub.m, which answers a host's request to start an extension. It runs on a phone only, so this reads the source."""

    STUB = (RUNTIME / "arm-display/runningboard_stub.m").read_text()

    def test_the_second_launch_may_name_the_view_service_domain(self) -> None:
        """iOS 27 names it, iOS 26 does not; a first launch that names it stays ExtensionKit's and is declined"""
        launch = self.STUB[self.STUB.index("static BOOL rb_ext_launch(") :]
        let_through = launch.index(
            "if (NSProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 && [rb_ext_viewservice.allValues containsObject:ownDomain]) [ekIds removeObject:ownDomain];"
        )
        self.assertIn(
            '(xpcId.length ? xpcId : bid) stringByAppendingString:@".viewservice"]',
            launch[:let_through],
        )
        self.assertLess(
            let_through, launch.index("if (ekIds.count && !nonui"), "before the refusal"
        )
        # the table names only extensions that this stub has started
        self.assertLess(
            launch.index("linux_display_job_spawn_extension(tag"),
            launch.index("rb_ext_viewservice[@((pid_t)jp)] ="),
        )


if __name__ == "__main__":
    unittest.main()
