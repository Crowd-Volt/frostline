/* dj-field B14 (DJ field report 2026-11-23): the render watchdog's budget follows host pressure.
 *
 * DisplayHost arms a 25 s Linux timer that SIGKILLs it when a frame does not finish (display.c,
 * FIRST_FRAME_KERNEL_WATCHDOG). On a calm host that is a hang detector. On a loaded host it killed
 * live apps: in the DJ pass (two takes at 30 fps + four Metros on one 8-CPU box) the app sat in
 * uninterruptible disk wait (state D, folio_wait_bit_common) from 190 s to 227 s and the timer fired
 * at 229 s (MEASURED from the run's timeline cpu rows). The app was slow, not hung.
 *
 * Linux PSI (/proc/pressure/{cpu,io,memory}, "some avg10") says what share of the last 10 s runnable
 * work spent stalled on a resource. The budget is the base divided by the share left to make
 * progress: base / (1 - stall), so a host that lets the render run a quarter of the time gives it four
 * times as long. Below CALM the base holds unchanged (a calm host still catches a hang at 25 s); the
 * stall used is capped, and the budget is capped at CAP s, so a real hang under load is still killed.
 * Pure functions: no I/O, no allocation; the host-cc test drives them (tests/test_render_watchdog_budget.py). */
#ifndef FROSTLINE_RENDER_WATCHDOG_BUDGET_H
#define FROSTLINE_RENDER_WATCHDOG_BUDGET_H

#define RWB_CALM_PCT 10u        /* below this stall share the base budget holds */
#define RWB_MAX_STALL_PCT 85u   /* stall shares above this count as this */
#define RWB_CAP_SECONDS 150u    /* never more than this, whatever the pressure */

/* "some avg10=12.34 avg60=..." (the first line of a /proc/pressure file) -> 12. 0 ok, -1 when the text has no such field. */
static int rwb_some_avg10_pct(const char *text, unsigned *out) {
    if (!text || !out) return -1;
    const char *p = text;
    for (; *p; p++) {
        if (p[0] == 's' && p[1] == 'o' && p[2] == 'm' && p[3] == 'e' && p[4] == ' ' && (p == text || p[-1] == '\n')) break;
    }
    if (!*p) return -1;
    p += 5;
    const char *key = "avg10=";
    for (; *p && *p != '\n'; p++) {
        int i = 0;
        while (key[i] && p[i] == key[i]) i++;
        if (!key[i]) {
            p += i;
            if (*p < '0' || *p > '9') return -1;
            unsigned v = 0;
            while (*p >= '0' && *p <= '9') { v = v * 10u + (unsigned)(*p - '0'); if (v > 100u) v = 100u; p++; }
            *out = v;
            return 0;
        }
    }
    return -1;
}

/* The budget in whole seconds for BASE seconds of render at STALL_PCT host stall (0..100). 0 for a zero base. */
static unsigned rwb_budget_seconds(unsigned base, unsigned stall_pct) {
    if (!base) return 0;
    if (stall_pct < RWB_CALM_PCT) return base;
    if (stall_pct > RWB_MAX_STALL_PCT) stall_pct = RWB_MAX_STALL_PCT;
    unsigned left = 100u - stall_pct;
    unsigned budget = (base * 100u + left - 1u) / left;
    if (budget < base) budget = base;
    return budget > RWB_CAP_SECONDS ? RWB_CAP_SECONDS : budget;
}

#endif
