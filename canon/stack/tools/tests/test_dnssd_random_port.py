"""The port from which a device's DNS-SD daemon sends a question.

Upstream (mDNSPosix.c, mDNSPlatformSendUDP) draws a port from 0xC000 to 0xFFFF and wrote it into the socket address as it was.
The address holds it in network order, so on a little-endian machine one in 64 of these ports lay below 1024. An ordinary
account may not bind there: the question was not sent, and the daemon tried again a second later. An app that lost the
question for an IPv4 address that way twice in a row got no answer it could use.

The upstream source is not in this tree, so the test compiles the lines patch 0005 leaves in that loop, around a random number
that takes every value once and a bind() that writes the port down.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PATCH = (
    Path(__file__).resolve().parents[4]
    / "runtime/arm-dnssd/patches/0005-choose-the-random-port-in-network-order.patch"
)

PORTS_C = r"""
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
static uint32_t value;
static uint32_t mDNSRandom(uint32_t most) { return value % (most + 1); }
static char seen[65536];
static int note(int sock, struct sockaddr *a, socklen_t length) {
    (void)sock, (void)length;
    seen[ntohs(a->sa_family == AF_INET ? ((struct sockaddr_in *)a)->sin_port : ((struct sockaddr_in6 *)a)->sin6_port)] = 1;
    return 0;
}
#define bind note
struct source { struct { uint16_t NotAnInteger; } port; };
int main(void) {
    int families[2] = {AF_INET, AF_INET6}, sock = 0;
    for (int f = 0; f < 2; f++) {
        memset(seen, 0, sizeof seen);
        for (value = 0; value <= 0x3FFF; value++) {
            struct sockaddr_storage from = {.ss_family = families[f]};
            struct source it, *src = &it;
            socklen_t fromlen = sizeof from;
            uint16_t *pport = families[f] == AF_INET ? &((struct sockaddr_in *)&from)->sin_port : &((struct sockaddr_in6 *)&from)->sin6_port;
            int times = 0;
@LINES@
                        break;
                    }
                }
        }
        int least = 65536, most = 0, count = 0;
        for (int port = 0; port < 65536; port++)
            if (seen[port]) { least = port < least ? port : least; most = port; count++; }
        printf("%d %d %d\n", least, most, count);
    }
    return 0;
}
"""


def after(patch: str) -> str:
    """the lines of the patch's one hunk as they are once it is applied"""
    hunk = patch.split("@@\n", 1)[1].splitlines()
    return "\n".join(line[1:] for line in hunk if line[:1] in " +")


class RandomPort(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_every_port_is_one_that_an_ordinary_account_may_use(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / "ports.c", Path(folder) / "ports"
            source.write_text(PORTS_C.replace("@LINES@", after(PATCH.read_text())))
            subprocess.run(["cc", "-o", program, source], check=True)
            done = subprocess.run([program], capture_output=True, text=True, timeout=30)
        self.assertEqual(
            (done.returncode, done.stdout),
            (0, "49152 65535 16384\n" * 2),
            "a question leaves from a port outside 0xC000 to 0xFFFF",
        )


if __name__ == "__main__":
    unittest.main()
