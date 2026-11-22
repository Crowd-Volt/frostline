/* lab 3 v175 (re-check of #1099): has an animation attached to a layer the glass hints read ended yet?
 * Core Animation times are hierarchical (CAMediaTiming): a layer's local time is (parent time - beginTime) * speed + timeOffset,
 * applied from the window down, and an animation's beginTime is in the local time of the layer it is attached to. So the
 * caller passes the LAYER-LOCAL now, from -[CALayer convertTime:CACurrentMediaTime() fromLayer:nil] (Apple's own conversion
 * through every ancestor's and the layer's own beginTime, speed and timeOffset), never the global media time: under a
 * half-speed parent, global 104 s is local 52 s, and an animation that begins at local 51 s for 8 s is still to run
 * (the reviewer's case; v174 compared global time and called it ended). Pure C: the host test compiles it. */
#ifndef FROSTLINE_GLASS_ANIM_LIVE_H
#define FROSTLINE_GLASS_ANIM_LIVE_H
#include <math.h>

typedef struct {
    double begin;            /* beginTime, layer-local; 0 = not committed yet (QuartzCore sets it at the commit) */
    double duration;         /* simple duration; the caller maps CA's "0 = default" to a conservative value */
    double repeat_count, repeat_duration;
    double speed, time_offset;
    int autoreverses;
} gh_anim_timing;

/* the active span in the animation's own time: repeatDuration, else duration x repeats (x2 autoreversing); INFINITY for ever */
static inline double gh_anim_span(const gh_anim_timing *a) {
    if (a->repeat_duration > 0) return a->repeat_duration;
    double rc = a->repeat_count;
    if (isinf(rc) || rc > 1e6) return INFINITY;
    return a->duration * (rc > 1 ? rc : 1) * (a->autoreverses ? 2 : 1);
}

/* 1 while the animation can still move: not committed yet, not started yet, running, repeating for ever, or playing backwards
 * (conservative); 0 once it has ended (a held fill value no longer moves) or while it is paused (speed 0). `local` is the
 * layer-local now; `slack` is in layer-local seconds. */
static inline int gh_anim_live(const gh_anim_timing *a, double local, double slack) {
    if (a->speed == 0) return 0;
    if (a->begin <= 0) return 1;
    double span = gh_anim_span(a);
    if (isinf(span) || a->speed < 0) return 1;
    double t = (local - a->begin) * a->speed + a->time_offset;   /* the animation's own time now */
    return t <= span + slack * a->speed;
}

/* CAMediaTiming parent -> local time; the runtime uses convertTime:fromLayer:nil, the host test composes this */
static inline double gh_local_time(double parent, double begin, double speed, double time_offset) {
    return (parent - begin) * speed + time_offset;
}
#endif
