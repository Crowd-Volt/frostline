#!/usr/bin/env bash
# D284: BSD IP_* socket option numbers. The real sockopt_bsd_to_linux and the real option enums are compiled from the tree;
# the expectations are the Darwin numbers written out from <netinet/in.h> and the Linux ones the host's own headers give.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sockopt_ip_numbering_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
mkdir -p "$tmp/darling/emulation/conversion/network"
cp "$emu/include/conversion/network/getsockopt.h" "$tmp/darling/emulation/conversion/network/getsockopt.h"
{
    cat <<'STUB'
#include <errno.h>
#include <stddef.h>
#include <string.h>
#include <darling/emulation/conversion/network/getsockopt.h>
#define LOCAL_PEERCRED 0x001
struct xucred { int cr_version; };
STUB
    sed -n '/^int sockopt_bsd_to_linux(/,/^}/p' "$emu/src/conversion/network/getsockopt.c"
} > "$tmp/sockopt.c"
cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>

int sockopt_bsd_to_linux(int *level, int *optname, void **optval, void *optbuf);

/* netinet/in.h of macOS (Darwin): the numbers the guest passes */
enum { D_IP_OPTIONS = 1, D_IP_HDRINCL = 2, D_IP_TOS = 3, D_IP_TTL = 4, D_IP_RECVOPTS = 5, D_IP_RECVRETOPTS = 6,
       D_IP_RECVDSTADDR = 7, D_IP_RETOPTS = 8, D_IP_MULTICAST_IF = 9, D_IP_MULTICAST_TTL = 10, D_IP_MULTICAST_LOOP = 11,
       D_IP_ADD_MEMBERSHIP = 12, D_IP_DROP_MEMBERSHIP = 13, D_IP_RECVTTL = 24 };

static int map(int bsd)
{
    int level = IPPROTO_IP, name = bsd;
    char buf[64];
    void *val = NULL;
    int rc = sockopt_bsd_to_linux(&level, &name, &val, buf);
    if (rc < 0) return rc;
    assert(level == IPPROTO_IP);
    return name;
}

int main(void)
{
    /* every Darwin option lands on the Linux option of the same meaning (host <linux/in.h> numbers) */
    /* IP_OPTIONS (1) is LOCAL_PEERCRED at level 0 (SOL_LOCAL == IPPROTO_IP), answered before this switch: not asserted */
    assert(map(D_IP_HDRINCL) == IP_HDRINCL);
    assert(map(D_IP_TOS) == IP_TOS);
    assert(map(D_IP_TTL) == IP_TTL);
    assert(map(D_IP_RECVOPTS) == IP_RECVOPTS);
    assert(map(D_IP_RETOPTS) == IP_RETOPTS);
    assert(map(D_IP_MULTICAST_IF) == IP_MULTICAST_IF);
    assert(map(D_IP_MULTICAST_TTL) == IP_MULTICAST_TTL);
    assert(map(D_IP_MULTICAST_LOOP) == IP_MULTICAST_LOOP);
    assert(map(D_IP_ADD_MEMBERSHIP) == IP_ADD_MEMBERSHIP);
    assert(map(D_IP_DROP_MEMBERSHIP) == IP_DROP_MEMBERSHIP);
    assert(map(D_IP_RECVTTL) == IP_RECVTTL);
    /* IP_RECVDSTADDR has no Linux option of that shape here: refused, and never taken for IP_RETOPTS */
    assert(map(D_IP_RECVDSTADDR) == -ENOTSUP);
    puts("sockopt_ip_numbering ok");
    return 0;
}
PROBE
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter -I"$tmp" "$tmp/sockopt.c" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS BSD IP_* socket options map to the Linux option of the same meaning'
