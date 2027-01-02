/* An app that stays without a window of its own (a game engine started without a game, an app that only answers links). Its screen is black, on Apple's
 * simulator too, and no first picture ever comes, so `up` waited for one without an end (MEASURED: 3 of 3 starts). Plain C, no clock of its own: a test plays
 * it through without a phone (canon/stack/runner/tests/test_windowless.py).
 *
 * How long is long enough? Not a number of seconds: on a machine with much to do an app that is only slow would be called windowless. The app's own main
 * thread looks four times a second, and a look counts only when it came on time and the app did nothing else meanwhile. A slow app is busy, or its looks come
 * late: neither counts. Ten seconds of such looks are enough. An app that works on and on without a window gets the same answer after far more looks. */
#ifndef FL_WINDOWLESS_H
#define FL_WINDOWLESS_H
#define FL_WINDOWLESS_LOOK_S 0.25   /* from one look to the next */
#define FL_WINDOWLESS_IDLE 40       /* looks that count */
#define FL_WINDOWLESS_ALL 480       /* looks in all: two minutes, longer where they come late */
typedef struct { double last_s, last_cpu_s; unsigned idle, all; int said; } fl_windowless;

/* one look of an active app; NOW_S and CPU_S (what the whole app has used) in seconds. 1 once: it is windowless. 0: look again in FL_WINDOWLESS_LOOK_S */
static int fl_windowless_look(fl_windowless *w, int has_window, double now_s, double cpu_s) {
    if (has_window) { w->last_s = 0; w->idle = w->all = 0; return 0; }
    if (w->said) return 0;
    if (!w->last_s) { w->last_s = now_s; w->last_cpu_s = cpu_s; return 0; }
    double gone = now_s - w->last_s;
    if (gone < FL_WINDOWLESS_LOOK_S * 0.9) return 0;   /* the run loop passes more often than that */
    w->all++;
    if (gone <= FL_WINDOWLESS_LOOK_S * 2 && cpu_s - w->last_cpu_s <= gone / 2) w->idle++;
    w->last_s = now_s; w->last_cpu_s = cpu_s;
    return w->said = w->idle >= FL_WINDOWLESS_IDLE || w->all >= FL_WINDOWLESS_ALL;
}
#endif
