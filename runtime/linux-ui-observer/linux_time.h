/* The time from Linux itself. An app's own clock and its sleeps can be slowed, moved or stand still (frame freeze, a take, device date); what watches over
 * a look at the app, or measures it, must not stand still with them. These calls go past the app's libraries and past anything that is put before them. */
#pragma once
#include <stdint.h>

enum { L_NANOSLEEP = 101, L_CLOCK_GETTIME = 113 };
static inline long linux_call(long number, long a, long b, long c, long d) {
    register long x8 __asm__("x8") = number;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory", "cc");
    return x0;
}
typedef struct { int64_t s, ns; } LinuxTime;
static inline double linux_ms(int clock) {
    LinuxTime t = {0};
    linux_call(L_CLOCK_GETTIME, clock, (long)&t, 0, 0);
    return t.s * 1e3 + t.ns / 1e6;
}
static inline double host_ms(void) { return linux_ms(1 /* CLOCK_MONOTONIC */); }
static inline void host_sleep(double ms) {
    if (ms <= 0) return;
    LinuxTime t = {(int64_t)(ms / 1e3), (int64_t)((ms - (int64_t)(ms / 1e3) * 1e3) * 1e6)};
    linux_call(L_NANOSLEEP, (long)&t, 0, 0, 0);
}
