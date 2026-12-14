/* fl_render_pending.h: whether this process has started Metal work that has not reached the screen yet.
 *
 * A screen that has not drawn its first Metal frame looks still: the layer shows its background while shaders compile and
 * lavapipe renders, which takes a second or more (RN Skia "Shader's Gambit": the queen 1.9 s after the tap; Hue and Gooey: 5-9
 * cold shader libraries at ~300 ms each, MEASURED lab 9 12-13). `frostline wait --still` then answered "still" on that blank
 * background. This header keeps the record the host reads instead of guessing from pixels.
 *
 * An episode of first-frame work starts when work begins (an MSL compile, a pipeline build, a committed command buffer, an
 * acquired drawable) while nothing else is in flight and no frame was shown for FL_RP_IDLE_MS. It ends when a frame is shown, or
 * when the work in flight drains without one (offscreen or compute work: the host's own quiet window then runs out as usual).
 * A layer that renders continuously never goes idle, so it never starts an episode: identical frames at 60 Hz stay "still".
 *
 * Published as "<pending> <seq>\n": pending is 0 or 1, seq counts episodes, so a reader that samples between two short episodes
 * (two compiles with a gap) still sees that work started. No locks here: the caller serializes every call. */
#ifndef FL_RENDER_PENDING_H
#define FL_RENDER_PENDING_H

#include <stdint.h>
#include <stdio.h>

#define FL_RP_IDLE_MS 500.0

struct fl_rp {
    long inflight;          /* compiles + pipeline builds + command buffers committed, not completed + drawables not shown */
    int pending;            /* an episode is open */
    unsigned long long seq; /* episodes started */
    double shownMs;         /* when a frame was last shown; < 0: never */
};

static inline void fl_rp_init(struct fl_rp *r) { r->inflight = 0; r->pending = 0; r->seq = 0; r->shownMs = -1e300; }

/* Work began. Returns 1 when the published record changed. */
static inline int fl_rp_begin(struct fl_rp *r, double nowMs) {
    long was = r->inflight++;
    if (was == 0 && !r->pending && nowMs - r->shownMs >= FL_RP_IDLE_MS) { r->pending = 1; r->seq++; return 1; }
    return 0;
}

/* Work ended (completed, failed, or dropped). Returns 1 when the published record changed. */
static inline int fl_rp_end(struct fl_rp *r) {
    if (r->inflight > 0) r->inflight--;
    if (r->inflight == 0 && r->pending) { r->pending = 0; return 1; }
    return 0;
}

/* A frame reached the layer. Returns 1 when the published record changed. */
static inline int fl_rp_shown(struct fl_rp *r, double nowMs) {
    r->shownMs = nowMs;
    if (r->pending) { r->pending = 0; return 1; }
    return 0;
}

static inline int fl_rp_format(const struct fl_rp *r, char *buf, size_t n) {
    return snprintf(buf, n, "%d %llu\n", r->pending ? 1 : 0, r->seq);
}

#endif
