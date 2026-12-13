/* fl_vmc_qos_guard.h: the decision of the video quality-of-service guard (vmc_qos_guard.m), plain C so a host test drives it.
 *
 * MediaToolbox's video media consumer (VMC2) climbs a ladder of the decoder's suggested quality-of-service tiers when its
 * output stays below low water while playing: vmc2AdjustQualityOfService(vmc, +1). Levels (vmc+608) index the tiers
 * (vmc+600): 0 all frames, 1 non-droppable frames, 2 I-frames only, 3 key frames, 4 key frames at reduced delivery.
 * In-app software decoding falls behind at startup and the ladder reaches level 2; a clip with no later I-frame then decodes
 * nothing, output stays empty and the ladder never steps back: the video freezes for good (MEASURED, metal-batch-12).
 * The guard refuses a step up once the level is at the floor (1 = non-droppable frames); steps down pass through.
 * dir 0 is a step up too: the function normalizes any dir whose magnitude is not 1 to its sign, with 0 counting as +1
 * (`cmp w8, #1; csel w28, w1, w9, eq` with w9 = (dir >> 31) | 1).
 * Host test: canon/stack/runner/tests/test_vmc_qos_guard.py. */
#ifndef FL_VMC_QOS_GUARD_H
#define FL_VMC_QOS_GUARD_H

/* vmc+608 (the level; the tiers array is at vmc+600) in 23F77: the anchor's 0x60-byte SHA-256 covers the two loads that read
 * them (+0x4c `ldr x0, [x0, #0x258]`, +0x58 `ldr w21, [x19, #0x260]`), so a runtime with other offsets never gets the guard. */
enum { FL_VMC_QOS_LEVEL_OFFSET = 608, FL_VMC_QOS_FLOOR = 1 };

/* The floor the switch asks for. On by default (root 12-11, with #2242: SceneKit on Metal froze AVPlayer video without it):
 * FROSTLINE_VIDEO_QOS_GUARD=0 gives -1, the guard off; anything else (unset, 1, other text) gives FL_VMC_QOS_FLOOR. */
static inline int fl_vmc_qos_floor(const char *sw) {
    return sw && sw[0] == '0' && !sw[1] ? -1 : FL_VMC_QOS_FLOOR;
}

/* 1 = refuse this adjustment (return without calling MediaToolbox, which is its own no-op path): a step up (dir >= 0) while
 * the level is at or above the floor. A step down, and any step with the guard off, goes to MediaToolbox unchanged. */
static inline int fl_vmc_qos_refuse(int floor, int level, int dir) {
    return floor >= 0 && dir >= 0 && level >= floor;
}

/* 1 = this process may install the guard. LinuxUIObserver's copy (helper_only 0) installs in the app. FrostlineWebKitBridge's
 * copy (built with FL_VMC_QOS_HELPER_ONLY=1) installs only in WebKit's helpers (FROSTLINE_WK_SERVICE set): WebContent plays
 * <video> and loads no observer (MEASURED, metal-batch-13), while the app, which loads both dylibs, keeps the observer's copy, so
 * no process patches the entry twice. */
static inline int fl_vmc_qos_role_ok(int helper_only, const char *wk_service) {
    return !helper_only || (wk_service && wk_service[0]);
}

/* 1 = write the refusal count after refusal n: the first, then at powers of two (a few lines per process at most). */
static inline int fl_vmc_qos_log_at(unsigned long n) {
    return n && !(n & (n - 1));
}
#endif
