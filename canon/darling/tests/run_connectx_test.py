#!/usr/bin/env python3
"""Exercise the Darling typed loopback wrapper and the indirect arity guard."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def compile_and_run(source):
    with tempfile.TemporaryDirectory(prefix="connectx-") as directory:
        folder = Path(directory)
        probe = folder / "probe.c"
        executable = folder / "probe"
        probe.write_text(source)
        subprocess.run([os.getenv("CC", "cc"), "-std=gnu11", "-O2", "-Werror=implicit-function-declaration",
                        str(probe), "-o", str(executable)], check=True)
        subprocess.run([str(executable)], cwd=directory, check=True)


def section(path, start):
    code = path.read_text()
    return code[code.index(start):]


def main():
    emu = Path(sys.argv[1]) / "src/external/xnu/darling/src/libsystem_kernel/emulation"
    bsd = emu / "src/xnu_syscall/bsd"
    network = bsd / "impl/network"
    table = (bsd / "bsd_syscall_table.c").read_text()
    for slot, name in ((447, "sys_connectx"), (448, "sys_disconnectx"), (450, "sys_socket_delegate")):
        assert f"[{slot}] = {name}," in table
    guest = Path(__file__).with_name("connectx_loopback.c").read_text()
    socket = section(network / "socket.c", "long sys_socket_delegate")
    connect = section(network / "connect.c", "struct bsd_sa_endpoints")
    compile_and_run("""
#include <arpa/inet.h>
#include <errno.h>
#include <stddef.h>
#include <sys/socket.h>
#define CANCELATION_POINT()
typedef unsigned int sae_connid_t;
static long sys_bind(int fd, const void *addr, int len) { return bind(fd, addr, len); }
static long sys_connect_nocancel(int fd, const void *addr, int len) { return connect(fd, addr, len); }
static long sys_socket(int domain, int type, int protocol) { return socket(domain, type, protocol); }
static long sys_shutdown(int fd, int how) { return shutdown(fd, how); }
""" + connect + socket
        + "typedef struct bsd_sa_endpoints sa_endpoints_t;\n"
        # The arm64 indirect entry forwards seven arguments and no connid.
        + "#define indirect_connectx(fd, ep, assoc, flags, iov, count, len) "
          "sys_connectx(fd, ep, assoc, flags, iov, count, (unsigned long *)(len), NULL)\n"
        + re.sub(r"\b(connectx|disconnectx)\(", r"sys_\1(",
                 guest.replace("        .sin_len = sizeof(address),\n", ""))
            .replace("syscall(450, ", "sys_socket_delegate(")
            .replace("syscall(447, ", "indirect_connectx("))

    indirect = section(bsd / "impl/misc/syscall.c", "long sys_syscall(")
    prelude = """
#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <stdint.h>

static int entered;
static uintptr_t seventh;
static long expect_seven(uintptr_t a, uintptr_t b, uintptr_t c, uintptr_t d, uintptr_t e, uintptr_t f, uintptr_t g)
{
    ++entered;
    seventh = g;
    return a + b + c + d + e + f;
}
static const void *connectx_len;
static const void *connectx_connid = (const void *) 1;
static long sys_connectx(int fd, const void *endpoints, unsigned int associd, unsigned int flags,
        const void *iov, unsigned int iovcnt, unsigned long *len, unsigned int *connid)
{
    assert(fd == 1 && endpoints == (void *) 2 && associd == 3 && flags == 4 && iov == (void *) 5 && iovcnt == 6);
    connectx_len = len;
    connectx_connid = connid;
    return 0;
}
static long (*__bsd_syscall_table[512])() = { [446] = expect_seven, [447] = expect_seven };
static long __unknown_syscall(int no) { return -ENOSYS; }
"""
    check = """
int main(void)
{
    assert(sys_syscall(446, 1, 2, 3, 4, 5, 6, 7) == 21 && seventh == 7);
#ifdef __aarch64__
    unsigned long len = 99;
    assert(sys_syscall(447, 1, 2, 3, 4, 5, 6, (uintptr_t) &len) == 0);
    assert(connectx_len == &len && connectx_connid == NULL);
#else
    assert(sys_syscall(447, 1, 2, 3, 4, 5, 6, 7) == -ENOSYS);
#endif
    assert(entered == 1);
    return 0;
}
"""
    # Darwin's arm64 syscall() wrapper loads x1-x7. Check that entry on any host.
    compile_and_run(prelude + "#undef __aarch64__\n" + indirect + check)
    compile_and_run(prelude + "#undef __aarch64__\n#define __aarch64__ 1\n" + indirect + check)
    print("PASS connectx and disconnectx loopback, delegated socket and the indirect seven-argument entry")


if __name__ == "__main__":
    main()
