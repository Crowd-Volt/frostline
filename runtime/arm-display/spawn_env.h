/* Explicit environment vectors for spawned jobs (launcher.c daemon_spawn and the device-generation loop).
 *
 * lab 2 C16 introduced the builder: a job starts from a borrowed base environment (DisplayHost's snapshot, or environ) plus
 * per-job changes. lab 2 t70 (pre-integration review 4.36, #452) moved it here so it can be tested on the host and fixed its
 * ownership:
 *   - strings from the base are borrowed and never freed;
 *   - strings denv_set made are owned. denv_unset (and denv_set replacing a key) frees an owned string. Before, a replaced
 *     owned value was only dropped from the vector, which leaked it.
 *   - denv_release frees every owned string and the vector. Every daemon_spawn exit, refusals included, goes through it. Before,
 *     the refusal branches (an unexpected library path, a full vector, malloc failure: C180's Indium checks among them)
 *     returned -15 without freeing the vector or the strings already set, so repeated refused spawns leaked DisplayHost heap.
 * Plain C, no Darwin or Linux specifics: tests/test_spawn_env.py builds it with the host cc under AddressSanitizer. */
#ifndef FROSTLINE_SPAWN_ENV_H
#define FROSTLINE_SPAWN_ENV_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct denv { char **v; int n, cap; char *const *base; int base_n; };

/* v = a copy of base[0..base_n) (borrowed) with room for extra more entries and the NULL terminator; 0 or -1 (no memory) */
static int denv_init(struct denv *e, char *const *base, int base_n, int extra) {
    memset(e, 0, sizeof(*e));
    if (base_n < 0 || extra < 0) return -1;
    e->cap = base_n + extra + 1;
    e->v = calloc((size_t)e->cap, sizeof(char *));
    if (!e->v) return -1;
    for (int i = 0; i < base_n; i++) e->v[e->n++] = base[i];
    e->base = base; e->base_n = base_n;
    return 0;
}
static int denv_borrowed(const struct denv *e, const char *s) {
    for (int i = 0; i < e->base_n; i++) if (e->base[i] == s) return 1;
    return 0;
}
static const char *denv_get(const struct denv *e, const char *k) {
    size_t kl = strlen(k);
    for (int i = 0; i < e->n; i++) if (!strncmp(e->v[i], k, kl) && e->v[i][kl] == '=') return e->v[i] + kl + 1;
    return NULL;
}
static void denv_unset(struct denv *e, const char *k) {
    size_t kl = strlen(k);
    for (int i = 0; i < e->n; i++)
        if (!strncmp(e->v[i], k, kl) && e->v[i][kl] == '=') {
            if (!denv_borrowed(e, e->v[i])) free(e->v[i]);
            e->v[i] = e->v[--e->n]; e->v[e->n] = NULL; i--;
        }
}
/* 0, or -1 when the vector is full or there is no memory (the key is then unset) */
static int denv_set(struct denv *e, const char *k, const char *val) {
    denv_unset(e, k);
    if (e->n + 1 >= e->cap) return -1;
    size_t n = strlen(k) + strlen(val) + 2; char *s = malloc(n); if (!s) return -1;
    snprintf(s, n, "%s=%s", k, val); e->v[e->n++] = s; e->v[e->n] = NULL; return 0;
}
static void denv_release(struct denv *e) {
    if (e->v) for (int i = 0; i < e->n; i++) if (!denv_borrowed(e, e->v[i])) free(e->v[i]);
    free(e->v);
    memset(e, 0, sizeof(*e));
}

/* The Indium Metal layer's settings for one job: lab 2 C180's UI test app under test, or a hosted daemon that draws with Metal
 * through the runtime's own frameworks (iconservicesagent: CoreUI renders the layered app icons with a Metal device; without one
 * it traps and every icon stays a grey tile). uind is the layer path the job asked for (NULL or "" = not this job); the only
 * accepted value is the layer's fixed path. Every FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_<X>=<v> in the base becomes
 * FROSTLINE_INDIUM_<X>=<v>. system_images = 1 (a daemon) also sets FROSTLINE_INDIUM_METAL_SCOPE=all: the device goes to the
 * runtime's frameworks, which are the only Metal callers there (the app's own images are the scope otherwise), and its shader
 * cache is LINUX_DISPLAY_DAEMON_INDIUM_CACHE (the app's FROSTLINE_INDIUM_CACHE is dropped).
 * 0 (with *added = how many), -1 = refused value, -2 = the vector is full or no memory. The caller releases e on failure. */
#define DENV_INDIUM_LAYER "/usr/lib/libFrostlineIndiumMetal.dylib"
#define DENV_CHILD_ENV_PREFIX "FROSTLINE_CHILD_ENV_"
static int denv_add_indium(struct denv *e, const char *uind, int system_images, int *added) {
    *added = 0;
    if (!uind || !*uind) return 0;
    if (strcmp(uind, DENV_INDIUM_LAYER)) return -1;
    const size_t pl = sizeof(DENV_CHILD_ENV_PREFIX) - 1;   /* 20 */
    for (int i = 0; i < e->base_n; i++) {
        const char *kv = e->base[i];
        if (strncmp(kv, DENV_CHILD_ENV_PREFIX "FROSTLINE_INDIUM_", pl + 17)) continue;   /* 37 */
        const char *eq = strchr(kv + pl, '='); char k[128]; size_t kl = eq ? (size_t)(eq - (kv + pl)) : 0;
        if (!eq || kl >= sizeof(k)) continue;
        memcpy(k, kv + pl, kl); k[kl] = 0;
        if (system_images && !strcmp(k, "FROSTLINE_INDIUM_CACHE")) continue;   /* SEC-3490 F1: a daemon never takes the app's cache */
        if (denv_set(e, k, eq + 1)) return -2;
        (*added)++;
    }
    if (system_images) {
        if (denv_set(e, "FROSTLINE_INDIUM_METAL_SCOPE", "all")) return -2;
        (*added)++;
        /* SEC-3490 F1: its own shader cache, a folder only the device host may write (run.py --daemon-indium-cache), never one an
         * app generation can: Mesa's entries there are native code the daemon runs. Not set = no cache. */
        const char *dc = denv_get(e, "LINUX_DISPLAY_DAEMON_INDIUM_CACHE");
        if (dc && *dc) {
            if (denv_set(e, "FROSTLINE_INDIUM_CACHE", dc)) return -2;
            (*added)++;
        }
    }
    return 0;
}

/* 1 when tag is one entry of the comma list (NULL or empty: no) */
static int denv_tag_listed(const char *list, const char *tag) {
    size_t tl = strlen(tag);
    for (const char *q = list; q && *q;) {
        const char *qe = strchr(q, ',');
        size_t n = qe ? (size_t)(qe - q) : strlen(q);
        if (n == tl && !strncmp(q, tag, n)) return 1;
        q = qe ? qe + 1 : NULL;
    }
    return 0;
}

/* 1 when the job is a hosted daemon named in LINUX_DISPLAY_DAEMON_INDIUM_METAL (an exact tag of the comma list): its Indium layer
 * (denv_add_indium with system_images = 1). Never an extension job (ext) or a view service (tag vs_*). */
static int denv_daemon_indium(struct denv *e, const char *tag, int ext) {
    return !ext && strncmp(tag, "vs_", 3) && denv_tag_listed(denv_get(e, "LINUX_DISPLAY_DAEMON_INDIUM_METAL"), tag);
}

/* The GPU family the layer claims in one daemon (FLIndiumMetal.mm supportsFamily; its own default claims Common1 and Apple2 alone).
 * MapKit's snapshot service: VectorKit takes the largest picture it may draw from the family (Apple1: 8192 pixels a side, Apple3:
 * 16384) and refuses every size with neither ("Image size or content scale too small to produce an image", MKErrorDomain 2).
 * Apple1's own demand, reading the pixel under a fragment, the layer does. A caller's own value stays. 0, or -1 with no room. */
static int denv_daemon_gpu_family(struct denv *e, const char *tag) {
    if (strcmp(tag, "com_apple_mapkit_snapshotservice") || denv_get(e, "FROSTLINE_INDIUM_APPLE_FAMILY")) return 0;
    return denv_set(e, "FROSTLINE_INDIUM_APPLE_FAMILY", "1");
}

/* The os_log mode of a hosted job (launcher.c daemon_spawn). Every job runs with OS_ACTIVITY_MODE=disable, as the app child
 * does (run.py): no diagnosticd runs under Frostline, and the simulator's libsystem_trace otherwise streams every message,
 * debug ones included, as a synchronous xpc_pipe_simpleroutine send per line to DisplayHost's diagnosticd stub, which drops
 * it unread. MEASURED (parity-mapkit, lab 7, 4.38.31): geod's one networking-workloop worker sat in
 * _os_activity_stream_reflect -> _xpc_pipe_simpleroutine under boringssl's and Network's debug lines in 4 of 4 stack
 * snapshots over 15 s, while ~100 of its sockets held up to 2.4 MB unread; its tile requests timed out (-1001) and MapKit drew
 * the empty grid. lab 2 C69 measured the same for SafariViewService (20-60 s per keyboard bring-up) and turned it off for
 * view services only; this replaces that and the UI-test target's own setting.
 * A diagnostic job named in LINUX_DISPLAY_DAEMON_LOGS (run.py --daemon-logs) mirrors its os_log to stderr instead
 * (OS_ACTIVITY_DT_MODE=YES, mode unset), with info and debug messages too when also named in
 * LINUX_DISPLAY_DAEMON_DEBUG_LOGS (OS_ACTIVITY_MODE=debug). 0, or -1 when the vector is full or there is no memory. */
static int denv_set_os_log_mode(struct denv *e, const char *tag) {
    if (!denv_tag_listed(denv_get(e, "LINUX_DISPLAY_DAEMON_LOGS"), tag))
        return denv_set(e, "OS_ACTIVITY_MODE", "disable");
    denv_unset(e, "OS_ACTIVITY_MODE");
    if (denv_set(e, "OS_ACTIVITY_DT_MODE", "YES")) return -1;
    if (denv_tag_listed(denv_get(e, "LINUX_DISPLAY_DAEMON_DEBUG_LOGS"), tag))
        return denv_set(e, "OS_ACTIVITY_MODE", "debug");
    return 0;
}
#endif
