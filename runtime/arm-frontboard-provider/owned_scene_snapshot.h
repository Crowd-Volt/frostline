/* Owner authority for a CURRENT measured scene. Not a producer fence.
 * All state is private to one host-scene lease. No Apple calls under mutex.
 * Include the exact reviewed arm-genuine-ca/owned_portrait_policy.h. */
#ifndef CV_OWNED_SCENE_SNAPSHOT_H
#define CV_OWNED_SCENE_SNAPSHOT_H
#include "owned_portrait_policy.h"
#include <pthread.h>

typedef struct {
    uint64_t epoch;
    CVGCAOwnedPortraitGeometry geometry;
    size_t count;
    CVGCAOwnedPortraitLayer layers[CVGCAOwnedPortraitMaxLayers];
} CVOwnedSceneSnapshot;

typedef struct {
    pthread_mutex_t mutex;
    uint64_t epoch;
    uint32_t width, height;
    int live, has_snapshot;
    CVOwnedSceneSnapshot snapshot;
} CVOwnedSceneAuthority;

/* Call init exactly once before exposing to other threads. The containing
 * host/retained gate owns its lifetime until ALL readers and copies finish. */
int cv_owned_scene_init(CVOwnedSceneAuthority *, uint32_t width, uint32_t height);

/* BEFORE an authenticated genuine settings apply, invalidate the old snapshot
 * and advance. Publish later using this returned epoch. Private getters/apply
 * run outside this mutex. A failed apply/ABI or real lease retirement retires.
 * Even an unsupported/empty new layer set invalidates the previous snapshot. */
int cv_owned_scene_begin_update(CVOwnedSceneAuthority *, uint64_t *epoch);
int cv_owned_scene_epoch(CVOwnedSceneAuthority *, uint64_t *epoch);
int cv_owned_scene_publish(CVOwnedSceneAuthority *, const CVOwnedSceneSnapshot *);
int cv_owned_scene_read(CVOwnedSceneAuthority *, CVOwnedSceneSnapshot *);
void cv_owned_scene_retire(CVOwnedSceneAuthority *);

/* Caller FIRST holds the existing C framebuffer/child/resource lease lock.
 * This nests the snapshot mutex only long enough for full field comparison
 * and one synchronous bounded pure-C copy. No allocation, Apple/private call,
 * callback into host settings, or other lock acquisition by copy is allowed.
 * No path may acquire the framebuffer lock while holding the snapshot mutex.
 * The expected snapshot must be an independent captured value, not &a->snapshot.
 * Return 0 only if the actual copy succeeded. Copy failure is never success. */
int cv_owned_scene_with_snapshot(CVOwnedSceneAuthority *, const CVOwnedSceneSnapshot *,
                                int (*copy)(void *), void *context);

/* Pure field equality, including full RID64 and every transform coefficient.
 * Padding, unused layer slots, and incidental object addresses are excluded. */
int cv_owned_scene_snapshots_equal(const CVOwnedSceneSnapshot *, const CVOwnedSceneSnapshot *);

/* Only after retire AND externally established quiescence; cannot race a gate.
 * Success destroys the mutex. Do not use the authority again except fresh init. */
int cv_owned_scene_destroy_quiescent(CVOwnedSceneAuthority *);
#endif
