/* Who gets the service that touches come through (com.apple.iohideventsystem): the app of this phone and nobody else.
 *
 * The host knows the app by its first question for com.apple.frontboard.systemappservices, which carries the kernel's word of who sent
 * it. UIKit asks that on one thread and asks for touch on another, so on a busy machine touch can be asked for first. That question was
 * refused, iOS asked once more 3 ms later and then never again, and the app stood there with its picture and heard no touch until it was
 * started again (MEASURED: 3 of 1,262 starts; with the FrontBoard question 400 ms late every start, on both iOS versions tried).
 * Now such a question waits until the host knows the app, TOUCH_WAIT_MS at most. Nobody else is let in for it, and nobody else waits:
 * only what the app's own process asked is kept. In the moment between an app's start and the host's note of its number, that is a child of
 * the host that is none of its jobs, so the phone's services and the app's extensions cannot take the app's place in the list.
 * Plain C, no Mach: tests/test_touch_asker.py builds it with the host's compiler. */
#ifndef FL_TOUCH_ASKER_H
#define FL_TOUCH_ASKER_H

#define TOUCH_WAIT_MS 5000
enum touch_answer { TOUCH_NO, TOUCH_YES, TOUCH_WAIT };

/* What the host knows now. app: the number of its process, 0 while none is noted. known: its eight audit words, when is_known.
 * ended: the process is gone, or its word was withdrawn; an app that is started in its place begins with neither. */
struct touch_host { long self, app; int is_known, ended; unsigned known[8]; };

/* The answer to the process that the kernel names in ASKER (eight audit words: 5 is its number, 7 tells it from a later process with the
 * same number), whose question has waited for waited_ms. own_child: the host started it, and not as one of its jobs. */
static enum touch_answer touch_answer(const unsigned asker[8], int own_child, const struct touch_host *h, unsigned long long waited_ms) {
    if (h->is_known) {
        for (int i = 0; i < 8; i++) if (asker[i] != h->known[i]) return TOUCH_NO;
        return TOUCH_YES;
    }
    long pid = (long)asker[5];
    if (h->ended || !asker[7] || pid <= 1 || pid == h->self) return TOUCH_NO;
    if (h->app > 0 ? pid != h->app : !own_child) return TOUCH_NO;
    return waited_ms < TOUCH_WAIT_MS ? TOUCH_WAIT : TOUCH_NO;
}

/* The questions that wait: the app's own, which has a few clients of the service. Whoever finds the list full is answered at once. */
#define TOUCH_ASKERS 16
struct touch_askers { struct touch_asker { unsigned reply, words[8]; unsigned long long since_ms; } q[TOUCH_ASKERS]; unsigned n; };
/* 1 kept, 0: full */
static int touch_asker_add(struct touch_askers *a, unsigned reply, const unsigned words[8], unsigned long long now_ms) {
    if (a->n == TOUCH_ASKERS) return 0;
    struct touch_asker *t = &a->q[a->n++];
    t->reply = reply; t->since_ms = now_ms;
    for (int i = 0; i < 8; i++) t->words[i] = words[i];
    return 1;
}
/* The oldest question that has its answer now, taken off the list: TOUCH_YES or TOUCH_NO, or TOUCH_WAIT when none has. */
static enum touch_answer touch_asker_next(struct touch_askers *a, const struct touch_host *h, unsigned long long now_ms, struct touch_asker *out) {
    for (unsigned i = 0; i < a->n; i++) {
        enum touch_answer said = touch_answer(a->q[i].words, 1, h, now_ms - a->q[i].since_ms);
        if (said == TOUCH_WAIT) continue;
        *out = a->q[i];
        for (a->n--; i < a->n; i++) a->q[i] = a->q[i + 1];
        return said;
    }
    return TOUCH_WAIT;
}
#endif
