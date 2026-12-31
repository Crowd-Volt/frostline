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
/* The scene goes to the phone's other screen: from now on a frame of that size is the whole one. The caller sends the settings that say
 * so right after, in a new epoch (begin_update), so no snapshot of the other size is left. */
int cv_owned_scene_screen(CVOwnedSceneAuthority *, uint32_t width, uint32_t height);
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
 * Return 0 only if the actual copy succeeded. Copy failure is never success.
 * EAGAIN: the scene moved to a newer epoch after this snapshot was captured (a settings apply such as a rotation, or a
 * keyboard fold, landed while the frame rendered). Nothing is copied; the frame is dropped and the next one renders the new
 * epoch. ESTALE: the authority is retired, it has no published snapshot at this epoch, the snapshot is newer than the
 * authority, or it differs at its own epoch; the render lane ends. */
int cv_owned_scene_with_snapshot(CVOwnedSceneAuthority *, const CVOwnedSceneSnapshot *,
                                int (*copy)(void *), void *context);

/* Pure field equality, including full RID64 and every transform coefficient.
 * Padding, unused layer slots, and incidental object addresses are excluded. */
int cv_owned_scene_snapshots_equal(const CVOwnedSceneSnapshot *, const CVOwnedSceneSnapshot *);

/* What one owned frame's outcome does to the render lane (host_scene.m ownedSample). A frame whose scene moved to a newer
 * epoch while it rendered is dropped without credit, and the next tick renders the newer epoch: it never ends the lane. MEASURED
 * (alpha-4.38.33.1, XCUITest rotation loop): ending it there froze the compositor on the old orientation's tree for the rest of
 * the run; XCUITest taps in landscapeRight then found no context (router ENOENT) and typed nothing. copied: the module copied a frame;
 * retryable: the module's disposition for a frame it did not copy; authority: the host's sampling authority still holds;
 * snapshot_epoch: the frame's captured epoch; epoch_now (with epoch_error): the authority's epoch after the frame. */
enum { CV_OWNED_FRAME_CREDITED=0, CV_OWNED_FRAME_DROPPED=1, CV_OWNED_FRAME_RETIRE=2 };
static inline int cv_owned_frame_outcome(int authority, int copied, int retryable, int same_target_after, int lease_valid_after,
                                         uint64_t snapshot_epoch, int epoch_error, uint64_t epoch_now) {
    if (!copied) return retryable ? CV_OWNED_FRAME_DROPPED : CV_OWNED_FRAME_RETIRE;
    if (!authority || epoch_error) return CV_OWNED_FRAME_RETIRE;
    if (same_target_after && snapshot_epoch==epoch_now) return CV_OWNED_FRAME_CREDITED;
    return lease_valid_after && snapshot_epoch<epoch_now ? CV_OWNED_FRAME_DROPPED : CV_OWNED_FRAME_RETIRE;
}

/* Only after retire AND externally established quiescence; cannot race a gate.
 * Success destroys the mutex. Do not use the authority again except fresh init. */
int cv_owned_scene_destroy_quiescent(CVOwnedSceneAuthority *);
#endif
