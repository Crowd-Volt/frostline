#!/usr/bin/env bash
# D348: libkqueue's listen registry (src/darling/listenregistry.c) keeps the descriptors listen() was called on in an int
# vector whose capacity counts ints. It was allocated as REGISTRY_VECTOR_INITIAL_CAPACITY bytes (8 bytes for 8 ints)
# and grown by capacity * 2 bytes, so from the third listener on it wrote past its block; the fifth and sixth landed
# as one {fd, fd} word on the next heap block's first word (an object's isa). Unregister read one element past the
# end. The registry is built for the host with AddressSanitizer and driven through: eight listeners (the initial
# capacity) and an unregister of the first, then twenty more (growth), duplicates, unknown descriptors, and emptying it.
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_listen_registry_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mkdir -p "$tmp/darling" "$tmp/common"
cp "$darling/src/external/libkqueue/src/darling/listenregistry.c" "$darling/src/external/libkqueue/src/darling/listenregistry.h" "$tmp/darling/"
cat > "$tmp/common/private.h" <<'STUB'
#include <stdbool.h>
#define VISIBLE __attribute__((visibility("default")))
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include <stdio.h>
#include "darling/listenregistry.h"

static int failures;
#define CHECK(cond, ...) do { if (!(cond)) { fprintf(stderr, "FAIL " __VA_ARGS__); fputc('\n', stderr); failures++; } } while (0)

static void expect_range(int first, int last, bool listening)
{
    for (int fd = first; fd <= last; fd++)
        CHECK(__darling_kqueue_get_listen_status(fd) == listening, "fd %d listening=%d, expected %d", fd,
              __darling_kqueue_get_listen_status(fd), listening);
}

int main(void)
{
    /* Eight listeners fill the initial capacity exactly; unregistering the first swaps in the last element. */
    for (int fd = 100; fd < 108; fd++)
        __darling_kqueue_register_listen(fd);
    expect_range(100, 107, true);
    __darling_kqueue_unregister_listen(100);
    expect_range(100, 100, false);
    expect_range(101, 107, true);

    /* Twenty more grow the vector twice (the S18 overwrite began at the fifth listener). */
    for (int fd = 200; fd < 220; fd++)
        __darling_kqueue_register_listen(fd);
    expect_range(101, 107, true);
    expect_range(200, 219, true);

    /* A descriptor registered twice (listen() twice, or a dup of a listener) is held once. */
    __darling_kqueue_register_listen(205);
    __darling_kqueue_unregister_listen(205);
    expect_range(205, 205, false);

    /* Unknown descriptors change nothing. */
    __darling_kqueue_unregister_listen(999);
    expect_range(999, 999, false);
    expect_range(200, 204, true);
    expect_range(206, 219, true);

    /* Every other one, then all of them, then the registry is used again. */
    for (int fd = 200; fd < 220; fd += 2)
        __darling_kqueue_unregister_listen(fd);
    for (int fd = 201; fd < 220; fd += 2)
        CHECK(__darling_kqueue_get_listen_status(fd) == (fd != 205), "fd %d after removing the even ones", fd);
    for (int fd = 100; fd < 220; fd++)
        __darling_kqueue_unregister_listen(fd);
    expect_range(100, 219, false);
    __darling_kqueue_register_listen(42);
    expect_range(42, 42, true);

    if (failures)
        return 1;
    puts("PASS libkqueue listen registry: 28 listeners across two growths, swap-with-last unregister, duplicates and "
         "unknown descriptors, no access outside the vector (AddressSanitizer)");
    return 0;
}
PROBE
${CC:-cc} -std=gnu11 -O1 -g -fsanitize=address -fno-omit-frame-pointer -w -I"$tmp" -o "$tmp/probe" "$tmp/probe.c" \
    "$tmp/darling/listenregistry.c" -lpthread
ASAN_OPTIONS=detect_leaks=0 timeout 60 "$tmp/probe"
