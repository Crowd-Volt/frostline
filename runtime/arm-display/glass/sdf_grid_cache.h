/* np1 2a, SEC-2740 F1/F2: DisplayHost's cache of the distance grids the hints name (sdf_grid.h). A file is read once per id (its
 * name is its content hash) and kept least recently used first out; an id that fails to load is not retried until FG_GRIDS other
 * ids failed. One hint parse reads at most FG_GRID_PASS_LOADS new files and FG_GRID_PASS_BYTES: a hint can name up to 192 ids,
 * and without the caps a hint naming more ids than the cache holds reread every file on every parse (MEASURED by the security
 * read: about 130 ms of render thread per parse for 192 files of 512 KiB, 6-7 ms for 9 small ones). The ids past a cap stay
 * capsules for this parse and set `deferred`, which glass_ca.c turns into another parse; FG_GRIDS holds a normal working set (the
 * app's 8, glass_hint.m GH_GRIDS, plus view services'), so after the first parses nothing is read again.
 * POSIX only: unit-tested on the host (canon/stack/runner/tests/test_glass_sdf_grid.py). */
#ifndef FROSTLINE_GLASS_SDF_GRID_CACHE_H
#define FROSTLINE_GLASS_SDF_GRID_CACHE_H
#include "sdf_grid.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

#define FG_GRIDS 32
#define FG_GRID_PASS_LOADS 6
#define FG_GRID_PASS_BYTES (2u << 20)

typedef struct fg_grid_cache {
    fg_grid g[FG_GRIDS]; uint64_t used[FG_GRIDS], clock;
    uint64_t failed[FG_GRIDS]; int fail_next;
    int pass_loads, deferred; size_t pass_bytes;   /* this parse's reads; deferred: an id was left for a later parse */
} fg_grid_cache;

static inline const fg_grid *fg_grid_cache_find(fg_grid_cache *c, uint64_t id) {
    for (int i = 0; id && i < FG_GRIDS; i++) if (c->g[i].d && c->g[i].id == id) { c->used[i] = ++c->clock; return &c->g[i]; }
    return NULL;
}
static inline void fg_grid_cache_pass(fg_grid_cache *c) { c->pass_loads = 0; c->pass_bytes = 0; c->deferred = 0; }

/* 0 = cached (now or before), 1 = left for a later parse (a cap), < 0 = refused (-8 no file in any dir, -9 short read, else
 * fg_grid_parse's code); a refused id is remembered. dirs: where the app writes the files, first found wins. */
static inline int fg_grid_cache_load(fg_grid_cache *c, uint64_t id, const char *const dirs[], int ndirs) {
    if (!id) return -8;
    if (fg_grid_cache_find(c, id)) return 0;
    for (int i = 0; i < FG_GRIDS; i++) if (c->failed[i] == id) return -8;
    if (c->pass_loads >= FG_GRID_PASS_LOADS || c->pass_bytes >= FG_GRID_PASS_BYTES) { c->deferred = 1; return 1; }
    c->pass_loads++;
    int why = -8;
    for (int k = 0; k < ndirs && why; k++) {
        char path[192]; snprintf(path, sizeof(path), "%s/frostline-glass-sdf-%016llx.bin", dirs[k], (unsigned long long)id);
        int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
        if (fd < 0) continue;
        struct stat st; uint8_t *b = NULL; size_t n = 0;
        if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size >= FG_GRID_HEADER && st.st_size <= FG_GRID_MAX_BYTES && (b = (uint8_t *)malloc((size_t)st.st_size))) {
            c->pass_bytes += (size_t)st.st_size;
            while (n < (size_t)st.st_size) { ssize_t r = read(fd, b + n, (size_t)st.st_size - n); if (r < 0 && errno == EINTR) continue; if (r <= 0) break; n += (size_t)r; }
            fg_grid g; memset(&g, 0, sizeof(g));
            why = n == (size_t)st.st_size ? fg_grid_parse(b, n, id, &g) : -9;
            if (!why) {
                int v = 0;   /* an empty slot, else the least recently used */
                for (int i = 0; i < FG_GRIDS; i++) { if (!c->g[i].d) { v = i; break; } if (c->used[i] < c->used[v]) v = i; }
                fg_grid_free(&c->g[v]); c->g[v] = g; c->used[v] = ++c->clock;
            }
        }
        free(b); close(fd);
    }
    if (why) c->failed[c->fail_next++ % FG_GRIDS] = id;
    return why;
}
#endif
