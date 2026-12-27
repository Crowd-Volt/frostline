"""iOS's own network state while `frostline device conditions Offline` holds a device (runtime/app-runner/network_state.c).

The keeper lays a file into the device; the core then finds no way out of it (series D406), and this library takes the network out of
configd's state, which SCNetworkReachability and NetInfo read. The parts that look at the file and wait for it are cut out and compiled,
with a kqueue of our own.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_network_offline"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = (ROOT / "runtime/app-runner/network_state.c").read_text()

SHIM = r"""
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define O_EVTONLY O_RDONLY
enum { EVFILT_VNODE = -4, EV_ADD = 1, EV_CLEAR = 0x20, NOTE_WRITE = 2, INET_ADDRSTRLEN = 16, INET6_ADDRSTRLEN = 46 };
struct kevent { long ident; int filter, flags, fflags; };
#define EV_SET(k, i, f, l, ff, d, u) (*(k) = (struct kevent){(i), (f), (l), (ff)})
static char watched[256]; static int refuse, events, failing, slept, waited;
static int kqueue(void) { return refuse ? -1 : dup(0); }
static int kevent(int q, const struct kevent *c, int n, struct kevent *e, int room, const struct timespec *t) {
    (void)q; (void)e;
    if (n == 1 && !room) {
        char link[64]; snprintf(link, sizeof link, "/proc/self/fd/%ld", c->ident); long k = readlink(link, watched, sizeof watched - 1); if (k > 0) watched[k] = 0;
        return c->filter == EVFILT_VNODE && (c->flags & EV_ADD) && (c->flags & EV_CLEAR) && c->fflags == NOTE_WRITE ? 0 : -1; }
    if (failing) return -1;
    waited += (int)t->tv_sec; return events; }
#define sleep(s) (slept += (int)(s))
#define ns_log(...) (void)0
"""
PROGRAM = r"""
static void read_route4(struct netstate *s) { snprintf(s->ifname, sizeof s->ifname, "eth0"); }
static void read_addrs4(struct netstate *s) { s->n4 = 1; }
static void read_addrs6(struct netstate *s) { (void)s; }
static void read_dns(struct netstate *s) { s->ndns = 1; }
#define CHECK(x) do { if (!(x)) { printf("%s\n", #x); return 1; } } while (0)
int main(void) {
    struct netstate s, none; memset(&none, 0, sizeof none);
    snapshot(&s); CHECK(!strcmp(s.ifname, "eth0") && s.n4 == 1 && s.ndns == 1);
    close(open(OFFLINE, O_CREAT | O_WRONLY, 0600));
    snapshot(&s); CHECK(!memcmp(&s, &none, sizeof s));   /* as on a host without a default route */
    unlink(OFFLINE); snapshot(&s); CHECK(s.ifname[0]);
    int q = watch_run(); CHECK(q >= 0 && !strcmp(watched, RUN));
    events = 1; rest(q, 5); CHECK(waited == 5 && !slept);   /* at most until the next look, and no sleep besides */
    failing = 1; rest(q, 5); CHECK(slept == 5);   /* a queue that fails does not make the loop spin */
    rest(-1, 7); CHECK(slept == 12);
    refuse = 1; CHECK(watch_run() == -1);
    return 0; }
"""


def cut(start: str, end: str = "\n}\n") -> str:
    at = SOURCE.index(start)
    return SOURCE[at : SOURCE.index(end, at) + len(end)]


class NetworkOffline(unittest.TestCase):
    def test_the_state_follows_the_file_and_hears_of_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="network-offline-") as tmp:
            made = SOURCE[
                SOURCE.index("#define MAXA") : SOURCE.index("struct netstate {")
            ]
            made = made.replace('"/var/run"', f'"{tmp}"')
            self.assertIn(tmp, made)
            parts = [SHIM, made, cut("struct netstate {", "\n};\n")]
            program = PROGRAM.split("#define CHECK", 1)
            parts += [
                program[0],
                cut("static void snapshot("),
                cut("static void rest("),
                cut("static int watch_run("),
                "#define CHECK" + program[1],
            ]
            (Path(tmp) / "t.c").write_text("".join(parts))
            subprocess.run(
                ["cc", "-Wall", "-Werror", "-o", f"{tmp}/t", f"{tmp}/t.c"],
                check=True,
                capture_output=True,
                text=True,
            )
            ran = subprocess.run(
                [f"{tmp}/t"], capture_output=True, text=True, timeout=20
            )
            self.assertEqual((ran.returncode, ran.stdout), (0, ""))

    def test_it_looks_after_every_wait(self) -> None:
        loop = cut("static void *netstate_thread(")
        self.assertIn("queue = poll_s ? watch_run() : -1;", loop)
        self.assertLess(
            loop.index("snapshot(&cur);"),
            loop.index("rest(queue, poll_s ? (unsigned)poll_s : 1);"),
        )

    def test_the_keeper_the_core_and_this_library_mean_one_file(self) -> None:
        keeper = (ROOT / "canon/go/adapters/conditions/offline_linux.go").read_text()
        name = re.findall(r'const offlineMark = "(.+)"', keeper)
        self.assertEqual(len(name), 1)
        self.assertIn('#define RUN "/var/run"', SOURCE)
        self.assertIn(f'#define OFFLINE RUN "/{name[0]}"', SOURCE)
        core = [
            p.read_text()
            for p in sorted((ROOT / "canon/darling/series").glob("*-D406-*.patch"))
        ]
        self.assertEqual(
            [
                p.count(
                    f'+        strlcpy(vc.path, "/var/run/{name[0]}", sizeof(vc.path));'
                )
                for p in core
            ],
            [1],
        )


if __name__ == "__main__":
    unittest.main()
