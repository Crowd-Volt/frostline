#!/usr/bin/env bash
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_map_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
cp "$darling/src/external/libkqueue/src/common/map.c" "$tmp"
cat > "$tmp/private.h" <<'STUB'
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#define slowpath(condition) (condition)
#define dbg_perror(...) ((void)0)
#define dbg_printf(...) ((void)0)

static void *atomic_ptr_cas(void **slot, void *old_value, void *new_value)
{
    __atomic_compare_exchange_n(slot, &old_value, new_value, 0,
        __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    return old_value;
}
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <unistd.h>
#include "map.c"

static void record(int idx, void *value, void *context)
{
    int **next_index = context;
    assert(idx == **next_index);
    assert(*(int *)value == idx);
    (*next_index)++;
}

int main(void)
{
    size_t page_size = sysconf(_SC_PAGESIZE);
    struct map *map = map_new(page_size * 2 / sizeof(void *));
    assert(map);
    // Reading an empty slot in the unused tail would fault.
    assert(mprotect((char *)map->data + page_size, page_size, PROT_NONE) == 0);

    int expected[] = { 2, 17 };
    int *next_index = expected;
    map_foreach(map, record, &next_index);
    assert(next_index == expected);

    assert(map_insert(map, 2, &expected[0]) == 0);
    assert(map_replace(map, 17, NULL, &expected[1]) == 0);
    map_foreach(map, record, &next_index);
    assert(next_index == expected + 2);

    assert(map_delete(map, 2) == &expected[0]);
    next_index = expected + 1;
    map_foreach(map, record, &next_index);
    assert(next_index == expected + 2);
    assert(munmap(map->data, page_size * 2) == 0);
    free(map);
    return 0;
}
PROBE
"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS libkqueue walks populated slots in order without reading the unused tail'
