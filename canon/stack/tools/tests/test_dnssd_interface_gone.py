"""A network interface that goes away while a device's DNS-SD daemon reads the list of them.

Upstream's SetupInterfaceList (mDNSPosix.c) walked the list of getifaddrs() and did `continue` without a step when an
interface had no index any more. The daemon then looked at that one entry for ever: half a CPU for each device, and no answer
to any client again. Seen on a box where a container ended beside running devices.

The upstream source is not in this tree, so the test compiles the lines patch 0004 leaves in that walk, around a list in which
the middle interface has gone.
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DNSSD = Path(__file__).resolve().parents[4] / "runtime/arm-dnssd"
PATCH = DNSSD / "patches/0004-skip-an-interface-that-went-away.patch"

WALK_C = r"""
#include <ifaddrs.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
static unsigned index_of(const char *name) { return strcmp(name, "gone") ? 7 : 0; }
#define if_nametoindex index_of
int main(void) {
    struct ifaddrs last = {.ifa_name = "lo", .ifa_flags = IFF_LOOPBACK}, gone = {.ifa_next = &last, .ifa_name = "gone"},
                   first = {.ifa_next = &gone, .ifa_name = "lo", .ifa_flags = IFF_LOOPBACK}, *i = &first;
    int seen = 0;
    alarm(5); /* the walk that never ends */
    while (i) {
@LINES@
                { seen += ifIndex; }
        i = i->ifa_next;
    }
    printf("%d\n", seen);
    return 0;
}
"""


def after(patch: str) -> str:
    """the lines of the patch's one hunk as they are once it is applied"""
    hunk = patch.split("@@\n", 1)[1].splitlines()
    return "\n".join(line[1:] for line in hunk if line[:1] in " +")


class InterfaceGone(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_the_walk_goes_on_past_an_interface_that_went_away(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / "walk.c", Path(folder) / "walk"
            source.write_text(WALK_C.replace("@LINES@", after(PATCH.read_text())))
            subprocess.run(["cc", "-o", program, source], check=True)
            done = subprocess.run([program], capture_output=True, text=True, timeout=30)
        self.assertEqual(
            (done.returncode, done.stdout),
            (0, "14\n"),
            "the walk did not see the interfaces on both sides",
        )

    def test_every_patch_is_pinned_and_none_is_left_out(self) -> None:
        inputs = json.loads((DNSSD / "inputs.json").read_text())
        pinned = {
            p["file"]: p["sha256"]
            for p in [inputs["patch"], *inputs["additional_patches"]]
        }
        found = {
            f"patches/{p.name}": hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (DNSSD / "patches").iterdir()
        }
        self.assertEqual(pinned, found)


if __name__ == "__main__":
    unittest.main()
