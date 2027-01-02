/* What stands over the app (a question, a banner, one of iOS's sheets) and a picture at the screen's own resolution take turns. Plain C: a test plays it
 * through without a phone (canon/stack/runner/tests/test_system_overlay_turn.py).
 *
 * A question whose layers came while the phone drew its first such picture was up and answered taps, and was in no picture after that either (MEASURED:
 * 21 of 598 starts looked at just then; why only the first picture does it is not known). So a change holds the turn until the render server has it: a
 * flush only sends it. That wait has a limit, because the server may answer only after the app's next commit, and in a recording that steps its frames
 * that commit comes after the next picture, which waits here. Past the limit the picture goes first, and the overlay is sent once more as soon as the
 * server has answered: nothing stays lost. The limit is in the host's time: the device's own clock stands still in such a recording. */
#ifndef FL_SYSTEM_OVERLAY_TURN_H
#define FL_SYSTEM_OVERLAY_TURN_H
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>

#define FL_OVERLAY_WAIT_MS 250

uint64_t cv_host_ns(void);                                                      /* genuine_ca_output.m: the host's clock, and a wait and a wake on a word by it */
void cv_host_wait(const volatile void *word, uint32_t seen, long ms), cv_host_wake(const volatile void *word);
static void fl_overlay_confirm(void);                                           /* returns when the render server has every change sent so far */
static void fl_overlay_again(void);                                             /* sends the whole overlay once more, as a change of its own */

enum { FL_CHANGE_OUT, FL_CHANGE_CONFIRMED, FL_CHANGE_GIVEN_UP };
typedef struct { _Atomic uint32_t said, users; unsigned long pictures; } fl_change;
static pthread_mutex_t fl_overlay_turn = PTHREAD_MUTEX_INITIALIZER;
static unsigned long fl_overlay_pictures;                                       /* under the turn */

static void fl_change_left(fl_change *c) { if (atomic_fetch_sub(&c->users, 1) == 1) free(c); }
static void *fl_change_confirms(void *p) {
    fl_change *c = p; uint32_t out = FL_CHANGE_OUT;
    fl_overlay_confirm();
    if (atomic_compare_exchange_strong(&c->said, &out, FL_CHANGE_CONFIRMED)) cv_host_wake(&c->said);
    else {
        pthread_mutex_lock(&fl_overlay_turn); int went = fl_overlay_pictures != c->pictures; pthread_mutex_unlock(&fl_overlay_turn);
        if (went) fl_overlay_again();
    }
    fl_change_left(c);
    return NULL;
}

static void fl_overlay_picture(int on) { if (on) { pthread_mutex_lock(&fl_overlay_turn); fl_overlay_pictures++; } else pthread_mutex_unlock(&fl_overlay_turn); }
static void fl_overlay_change_begins(void) { pthread_mutex_lock(&fl_overlay_turn); }
/* after the flush. 1: the server has the change; 0: not within MS, it is looked after */
static int fl_overlay_change_ends(long ms) {
    int has = 0; pthread_t t; fl_change *c = calloc(1, sizeof *c);
    if (c) {
        atomic_store(&c->users, 2); c->pictures = fl_overlay_pictures;
        if (pthread_create(&t, NULL, fl_change_confirms, c)) free(c);
        else {
            pthread_detach(t);
            for (uint64_t until = cv_host_ns() + (uint64_t)ms * 1000000, now; atomic_load(&c->said) == FL_CHANGE_OUT && (now = cv_host_ns()) < until;)
                cv_host_wait(&c->said, FL_CHANGE_OUT, (long)((until - now) / 1000000) + 1);
            uint32_t out = FL_CHANGE_OUT; has = !atomic_compare_exchange_strong(&c->said, &out, FL_CHANGE_GIVEN_UP);
            fl_change_left(c);
        }
    }
    pthread_mutex_unlock(&fl_overlay_turn);
    return has;
}
#endif
