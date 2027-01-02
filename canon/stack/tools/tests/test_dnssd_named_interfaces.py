"""The network interfaces over which a device's DNS-SD daemon answers are those a program on the device can name.

A program is told of the interfaces with an IPv4 address. The daemon also answered over those that have an IPv6 address alone:
on a machine with containers, the host's end of each one's veth. Apple's NWBrowser asks for the name of the interface of every
service it is told of, and when the last one of an answer has none, the app hears of no service. An app that looks for itself to
learn whether the local network is allowed (Expo Go for SDK 55 before it opens a project, and many others) then waited for ever.

The upstream source is not in this tree, so the test compiles the function that patch 0008 adds and the condition it leaves in the
walk, around a list of interfaces as such a machine has it.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PATCH = (
    Path(__file__).resolve().parents[4]
    / "runtime/arm-dnssd/patches/0008-leave-out-an-interface-that-programs-cannot-name.patch"
)

WALK_C = r"""
#include <ifaddrs.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#define HAVE_IPV6 1
#define mDNSlocal static
#define mDNStrue 1
#define mDNSfalse 0
typedef int mDNSBool;
@FUNCTION@
int main(void) {
    struct sockaddr four = {.sa_family = AF_INET}, six = {.sa_family = AF_INET6}, link = {.sa_family = AF_PACKET};
    struct ifaddrs all[] = {
        {.ifa_name = "lo", .ifa_addr = &link, .ifa_flags = IFF_UP | IFF_LOOPBACK}, {.ifa_name = "eth0", .ifa_addr = &link, .ifa_flags = IFF_UP},
        {.ifa_name = "lo", .ifa_addr = &four, .ifa_flags = IFF_UP | IFF_LOOPBACK}, {.ifa_name = "eth0", .ifa_addr = &four, .ifa_flags = IFF_UP},
        {.ifa_name = "tun0", .ifa_addr = &four, .ifa_flags = IFF_UP | IFF_POINTOPOINT}, {.ifa_name = "none", .ifa_flags = IFF_UP},
        {.ifa_name = "lo", .ifa_addr = &six, .ifa_flags = IFF_UP | IFF_LOOPBACK}, {.ifa_name = "eth0", .ifa_addr = &six, .ifa_flags = IFF_UP},
        {.ifa_name = "veth1", .ifa_addr = &link, .ifa_flags = IFF_UP}, {.ifa_name = "veth1", .ifa_addr = &six, .ifa_flags = IFF_UP},
    };
    int many = sizeof all / sizeof *all;
    for (int k = 0; k + 1 < many; k++) all[k].ifa_next = &all[k + 1];
    struct ifaddrs *intfList = all;
    for (struct ifaddrs *i = all; i; i = i->ifa_next)
        if (i->ifa_addr != NULL && ((i->ifa_addr->sa_family == AF_INET) || (i->ifa_addr->sa_family == AF_INET6)
@CONDITION@
            printf("%s %d ", i->ifa_name, i->ifa_addr->sa_family == AF_INET ? 4 : 6);
    return 0;
}
"""


class NamedInterfaces(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_an_interface_without_ipv4_is_left_out(self) -> None:
        function, walk = PATCH.read_text().split("\n@@ ")[1:]
        added = "\n".join(
            line[1:] for line in function.splitlines() if line.startswith("+")
        )
        kept = [line[1:] for line in walk.splitlines()[1:] if line[:1] in " +"]
        start = next(n for n, line in enumerate(kept) if "IFF_UP" in line)
        end = next(
            n for n, line in enumerate(kept) if line.strip() == "{" and n > start
        )
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / "walk.c", Path(folder) / "walk"
            source.write_text(
                WALK_C.replace("@FUNCTION@", added).replace(
                    "@CONDITION@", "\n".join(kept[start:end])
                )
            )
            subprocess.run(["cc", "-o", program, source], check=True)
            done = subprocess.run(
                [program], capture_output=True, text=True, timeout=30, check=True
            )
        self.assertEqual(
            done.stdout.split(), ["lo", "4", "eth0", "4", "lo", "6", "eth0", "6"]
        )


if __name__ == "__main__":
    unittest.main()
