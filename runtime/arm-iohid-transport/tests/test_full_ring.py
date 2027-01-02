"""A swipe goes on when the app reads its touches late (iohid_touch_injector.m run_plan, publish_step, lift_owed).

The ring to the app holds a dozen or two touches. When it was full, the plan ended in the middle: "delivery could not be established", and the
finger stayed down in the app. Here the injector's own run_plan is cut out and compiled with the real ring (iohid_ring.h), a clock that only
its own sleeping moves, and an app that stops reading and starts again. An event is what the ring carries: phase, place, time."""
import ctypes
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INJECTOR = HERE.parent / 'iohid_touch_injector.m'
DOWN, MOVE, UP, KEY_DOWN, KEY_UP, FRAME, FINGER = 1, 2, 3, 5, 6, 7, 8
EAGAIN, ESTALE = 11, 116   # Linux's
NEVER, FOR_EVER = -1, 1 << 40
PERSON = 0x10000   # person_keys.h: above the page of a key that a person pressed
NOTIFY = '''#include <stdint.h>
#define NOTIFY_STATUS_OK 0
#define weak_import weak   /* Apple's word for it */
static uint64_t whose_keys;
static inline uint32_t notify_register_check(const char *name, int *token) { (void)name; *token = 3; return 0; }
static inline uint32_t notify_set_state(int token, uint64_t state) { (void)token; whose_keys = state; return 0; }
static inline uint32_t notify_get_state(int token, uint64_t *state) { (void)token; *state = whose_keys; return 0; }
'''
SHIM = '''#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "screen_geometry.h"
#include "iohid_ring.h"
#include "person_keys.h"
typedef int BOOL;
enum { NO, YES };
typedef struct { unsigned val[8]; } audit_token_t;
typedef struct { uint32_t numer, denom; } mach_timebase_info_data_t;
struct event { int32_t phase; uint32_t n, slot[5], how[5]; uint32_t edge[5]; double x[5], y[5]; uint64_t ticks; double initial; char rest[496]; };   /* as large as a touch */
_Static_assert(sizeof(struct event) == 664, "24 of them fill the ring");
typedef struct event *CVTouchEventRef;
struct cv_iohid_transport { int started, retired; uint32_t capacity; unsigned char ring[0x4000 + 64]; };
struct cv_iohid_publish_result { uint32_t ring_result, entry_size, head, tail; };
struct cv_iohid_transport_state { int started, retired; uint32_t head, tail; };
struct cv_iohid_route { struct cv_iohid_transport *transport; int (*read_live_lease)(void *, audit_token_t *, uint64_t *);
    void *lease_context; uint32_t context_id; double dx, dy; long pid; const char *why; };
typedef int (*cv_iohid_router)(double, double, int, uint32_t, struct cv_iohid_route *);

struct got { struct event e; uint64_t at; };
static uint64_t now_ticks, stop_at, full_for, go_on_at, tick_every;   /* 24 MHz; the app reads each millisecond unless it stands */
static int gone, publishes, asked_ms, got_n, hold_clock, again;
static struct got got[4096];
static struct cv_iohid_transport phone;

static void app_reads(void) {
    if (now_ticks >= stop_at && now_ticks < go_on_at) return;
    const unsigned char *entry; uint32_t size;
    while ((entry = cv_iohid_ring_peek(phone.ring, 0, &size))) {
        if (got_n < 4096) { memcpy(&got[got_n].e, entry + 4, sizeof(struct event)); got[got_n++].at = now_ticks; }
        cv_iohid_ring_consume(phone.ring, entry, size);
    }
    if (again && now_ticks >= go_on_at) { stop_at = now_ticks; go_on_at = UINT64_MAX; }   /* it has read, and stands again */
}
static void pass(uint64_t ticks) {
    for (uint64_t to = now_ticks + ticks; now_ticks < to;) { now_ticks += to - now_ticks < 24000 ? to - now_ticks : 24000; app_reads(); }
}
static void mach_timebase_info(mach_timebase_info_data_t *t) { t->numer = 125; t->denom = 3; }
static uint64_t mach_absolute_time(void) { return hold_clock ? tick_every : now_ticks; }
static uint64_t late_at, late_by;   /* the injector itself stands: it wakes LATE_BY after the first step due at LATE_AT or later */
static void mach_wait_until(uint64_t due) {
    if (due > now_ticks) pass(due - now_ticks);
    if (late_by && due >= late_at) { uint64_t by = late_by; late_by = 0; pass(by); }
}
static int usleep_(unsigned us) { asked_ms += us / 1000; pass((uint64_t)us * 24); return 0; }
#define usleep usleep_

static int cv_iohid_transport_publish(struct cv_iohid_transport *t, const void *event, const audit_token_t *a, uint64_t generation,
                                      struct cv_iohid_publish_result *out) {
    (void)a; int notify; ++publishes;
    memset(out, 0, sizeof(*out));
    if (gone || generation != 7) return ESTALE;
    out->ring_result = cv_iohid_ring_enqueue(t->ring, 0, event, sizeof(struct event), &notify);
    out->head = cv_iohid_ring_head(t->ring); out->tail = cv_iohid_ring_tail(t->ring);
    if (out->ring_result && go_on_at == UINT64_MAX) go_on_at = now_ticks + full_for;   /* the app stands this long from the first refusal on */
    return out->ring_result ? EAGAIN : 0;
}
static int cv_iohid_transport_copy_state(struct cv_iohid_transport *t, struct cv_iohid_transport_state *s) {
    *s = (struct cv_iohid_transport_state){t->started, t->retired, cv_iohid_ring_head(t->ring), cv_iohid_ring_tail(t->ring)}; return 0;
}
static uint64_t cv_iohid_transport_registry_id(struct cv_iohid_transport *t) { return t->retired ? 0 : 5; }
static uint64_t cv_iohid_transport_keyboard_registry_id(struct cv_iohid_transport *t) { (void)t; return 6; }
static void CFRelease(void *e) { free(e); }
static void *dlsym(void *a, const char *b) { (void)a; (void)b; return NULL; }
#define RTLD_DEFAULT NULL
static _Atomic(cv_iohid_router) injector_router;
static int wait_for_test_finger(void) { return 0; }
static void input_gate(void) {}
static void input_activity(void) {}
static void touch_seen(unsigned finger, int phase, double x, double y) { (void)finger; (void)phase; (void)x; (void)y; }
static void display_to_scene(double *x, double *y) { (void)x; (void)y; }
static int window_gone(uint32_t w) { (void)w; return 0; }
static uint32_t input_window(uint32_t c, long pid) { (void)pid; return c; }
enum { PLAN_NO_WINDOW = -1, PLAN_FINGER_DOWN = -2 };
static int scale = 1;
static int time_scale(void) { return scale; }
'''
MAKE = '''
static CVTouchEventRef make_touch(uint32_t context, double x, double y, int phase, uint64_t ticks, double initial, uint64_t sender, char *stage,
                                  size_t capacity, double major, uint32_t extra) {
    (void)context; (void)sender; (void)stage; (void)capacity; (void)major;
    CVTouchEventRef e = calloc(1, sizeof(*e));
    e->phase = phase; e->n = 1; e->how[0] = (uint32_t)phase; e->x[0] = x; e->y[0] = y; e->edge[0] = extra; e->ticks = ticks; e->initial = initial; return e;
}
static CVTouchEventRef make_multitouch(uint32_t context, const struct cv_finger *f, uint32_t n, uint64_t ticks, double initial, uint64_t sender,
                                       char *stage, size_t capacity) {
    (void)context; (void)sender; (void)stage; (void)capacity;
    CVTouchEventRef e = calloc(1, sizeof(*e));
    e->phase = 10; e->n = n; e->ticks = ticks; e->initial = initial;
    for (uint32_t i = 0; i < n; ++i) { e->slot[i] = f[i].slot; e->how[i] = f[i].phase; e->x[i] = f[i].x; e->y[i] = f[i].y; e->edge[i] = f[i].edge; }
    return e;
}
static CVTouchEventRef make_key(uint32_t context, uint32_t page, uint32_t usage, BOOL down, uint64_t ticks, uint64_t sender, char *stage, size_t capacity) {
    (void)context; (void)sender; (void)stage; (void)capacity;
    CVTouchEventRef e = calloc(1, sizeof(*e));
    e->phase = down ? 20 : 21; e->n = 1; e->x[0] = usage; e->slot[0] = page; e->ticks = ticks; return e;
}
'''
CALL = '''
static int renewing;
void lease_renews(int on) { renewing = on; }
static int lease(void *c, audit_token_t *a, uint64_t *g) { (void)c; if (renewing) return ESTALE; memset(a, 0, sizeof(*a)); *g = 7; return 0; }
static struct injector one = {.transport = &phone, .read_live_lease = lease};
void begin(void) {
    memset(&phone, 0, sizeof(phone)); phone.started = 1; cv_iohid_ring_init(phone.ring, 0x4000);
    now_ticks = 24000000ull * 100; got_n = publishes = asked_ms = gone = hold_clock = again = 0; stop_at = go_on_at = UINT64_MAX; late_by = 0; scale = 1;
}
void wakes_late(int at_ms, int by_ms) { late_at = now_ticks + (uint64_t)at_ms * 24000; late_by = (uint64_t)by_ms * 24000; }
/* the app stops reading STOP_MS from now (-1: never) and goes on FULL_MS after the first event that found the ring full */
void stands(long long stop_ms, long long full_ms) {
    stop_at = stop_ms < 0 ? UINT64_MAX : now_ticks + (uint64_t)stop_ms * 24000; full_for = (uint64_t)full_ms * 24000; go_on_at = UINT64_MAX;
}
void and_again(void) { again = 1; }
void reads_again(void) { again = 0; go_on_at = now_ticks; stop_at = UINT64_MAX; app_reads(); }
void goes_on_in(int ms) { go_on_at = now_ticks + (uint64_t)ms * 24000; }
void reads_one_and_another_comes(void) {
    uint32_t size = 0; int notify; struct event other = {.phase = 1, .n = 1}; const unsigned char *e = cv_iohid_ring_peek(phone.ring, 0, &size);
    cv_iohid_ring_consume(phone.ring, e, size); cv_iohid_ring_enqueue(phone.ring, 0, &other, sizeof(other), &notify);
}
void reads_one(void) { uint32_t size = 0; const unsigned char *e = cv_iohid_ring_peek(phone.ring, 0, &size); cv_iohid_ring_consume(phone.ring, e, size); }
void app_ends(void) { gone = 1; phone.retired = 1; }
void clock_held(int on) { tick_every = now_ticks; hold_clock = on; }
static int taken;
int play(int index, const void *steps, unsigned n, uint32_t *late) {
    static struct cv_plan plan; memset(&plan, 0, sizeof(plan));
    plan.header = (struct cv_plan_header){CV_PLAN_MAGIC, CV_PLAN_VERSION, 9, n}; memcpy(plan.steps, steps, n * sizeof(struct cv_plan_step));
    struct plan_end end = {0}; int rc = run_plan(&one, index, &plan, &end); *late = end.late_ms; taken = (int)end.sent; return rc;
}
int took(void) { return taken; }   /* how many events the last plan's sender is told of */
void scaled(int n) { scale = n; }
void after_a_failure(void) { back_off(); }
/* the time told for steps sent at NOW and due at DUE, in ms, one after the other */
void told_for(const double *now, const double *due, double *told, int n) {
    struct plan_pace pace = {0};
    for (int k = 0; k < n; ++k) told[k] = step_time(&pace, (uint64_t)(now[k] * 24e3), (uint64_t)(due[k] * 24e3), PLAN_OVERDUE_MS * 24000) / 24e3;
}
int owed(void) { return lift_owed(); }
void rest(int ms) { pass((uint64_t)ms * 24000); }
double clock_ms(void) { return now_ticks / 24e3; }
int seen(void) { return got_n; }
int sent(void) { return publishes; }
int phase(int k) { return got[k].e.phase; }
int fingers(int k) { return (int)got[k].e.n; }
int how(int k, int f) { return (int)got[k].e.how[f]; }
int page(int k) { return (int)got[k].e.slot[0]; }
int edge(int k, int f) { return (int)got[k].e.edge[f]; }
double at_x(int k, int f) { return got[k].e.x[f]; }
double at_y(int k, int f) { return got[k].e.y[f]; }
double told_ms(int k) { return got[k].e.ticks / 24e3; }
double read_ms(int k) { return got[k].at / 24e3; }
'''


class Step(ctypes.Structure):
    _fields_ = [('kind', ctypes.c_uint32), ('delay', ctypes.c_uint32), ('x', ctypes.c_double), ('y', ctypes.c_double),
                ('arg', ctypes.c_uint32), ('reserved', ctypes.c_uint32)]


def cut(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]


def program(text):
    return (SHIM + cut(text, 'enum {\n    CV_PLAN_MAGIC', 'static BOOL signature(') + cut(text, 'struct cv_finger {', '\n') + '\n' + MAKE
            + cut(text, 'static void sleep_until_ticks(', '\n}\n') + '\n}\n'
            + cut(text, 'static int host_ms(', '\n') + '\n'
            + cut(text, "/* lab 2 C69: the plan's routing anchor", '/* Outcome file for the driver')
            + cut(text, 'static void back_off(void) {', '\n}\n') + '\n}\n' + CALL)


def swipe(steps=60, every=8):
    """a finger that goes 5 points further each time, a little more at the end, and is lifted"""
    places = [700 - 5 * k - (k > steps - 5) * 4 * (k - steps + 5) for k in range(steps + 1)]
    return [(DOWN, every, 200, places[0])] + [(MOVE, every, 200, y) for y in places[1:]] + [(UP, 0, 200, places[-1])]


def pinch(frames=50, every=8):
    out = []
    for k in range(frames):
        how = 0 if k == 0 else 2 if k == frames - 1 else 1
        out += [(FRAME, every, 0, 0, 2), (FINGER, 0, 200, 400 - 3 * k, 0, how), (FINGER, 0, 200, 420 + 3 * k, 1, how)]
    return out


class FullRingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='full-ring-')
        cls.addClassCleanup(tmp.cleanup)
        (Path(tmp.name) / 'notify.h').write_text(NOTIFY)
        (Path(tmp.name) / 't.c').write_text(program(INJECTOR.read_text()))
        cls.lib = f'{tmp.name}/t.so'
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-shared', '-fPIC', '-I', tmp.name, '-I', str(HERE.parent),
                        '-I', str(HERE.parents[1] / 'arm-display'), '-o', cls.lib, f'{tmp.name}/t.c'], check=True, capture_output=True, text=True)
        c = cls.c = ctypes.CDLL(cls.lib)
        c.stands.argtypes = [ctypes.c_longlong] * 2
        for name in 'at_x', 'at_y', 'told_ms', 'read_ms', 'clock_ms':
            getattr(c, name).restype = ctypes.c_double

    def setUp(self):
        self.c.begin()
        self.index = 0

    def tearDown(self):   # nothing of one test is owed in the next
        self.c.reads_again()
        self.c.owed()

    def play(self, steps):
        """what run_plan answers, and by how many milliseconds the gesture was stretched"""
        rows, late = (Step * len(steps))(*[Step(*s) for s in steps]), ctypes.c_uint32()
        self.index += 1
        rc = self.c.play(self.index, rows, len(steps), ctypes.byref(late))
        self.c.rest(5)
        return rc, late.value

    def events(self):
        c = self.c
        return [(c.phase(k), [(c.how(k, f), c.at_x(k, f), c.at_y(k, f)) for f in range(c.fingers(k))]) for k in range(c.seen())]

    def wanted(self, steps):
        out = []
        for k, s in enumerate(steps):
            if s[0] in (DOWN, MOVE, UP):
                out.append((s[0] - 1, [(s[0] - 1, s[2], s[3])]))
            elif s[0] == FRAME:
                out.append((10, [(f[5], f[2], f[3]) for f in steps[k + 1:k + 1 + s[4]]]))
        return out

    def told(self):
        return [self.c.told_ms(k) for k in range(self.c.seen())]

    def test_an_app_that_reads_in_time_gets_what_it_always_got(self):
        for steps in swipe(), pinch(), [(DOWN, 700, 100, 100), (UP, 0, 100, 100)]:
            with self.subTest(steps=len(steps)):
                self.c.begin()
                began = self.c.clock_ms()
                self.assertEqual(self.play(steps), (0, 0))
                self.assertEqual(self.events(), self.wanted(steps))
                self.assertEqual(self.c.sent(), len(self.wanted(steps)))   # each event once
                due, want = began, []
                for s in steps:
                    if s[0] != FINGER:
                        want.append(due)
                        due += s[1]
                self.assertEqual(self.told(), want)

    def test_a_full_ring_loses_no_step_and_no_order(self):
        for steps in swipe(), pinch():
            for full_ms in 60, 300, 1500:
                with self.subTest(steps=len(steps), full_ms=full_ms):
                    self.c.begin()
                    self.c.stands(40, full_ms)
                    rc, late = self.play(steps)
                    self.assertEqual(rc, 0)
                    self.assertEqual(self.events(), self.wanted(steps))   # down, every place, lift, in their order
                    self.assertTrue(full_ms <= late <= full_ms + 20, late)

    def test_the_app_is_told_the_times_of_a_finger_that_did_not_wait(self):
        for stop in range(40, 480, 30):   # also so late that the lift itself waits
            with self.subTest(stop=stop):
                self.c.begin()
                self.c.stands(stop, 300)
                self.assertEqual(self.play(swipe())[0], 0)
                self.c.reads_again()
                told = self.told()
                self.assertEqual({round(b - a, 3) for a, b in zip(told, told[1:])}, {8.0})   # the speed at the lift is the planned one

    def test_after_the_wait_the_steps_come_with_their_distance_and_not_at_once(self):
        self.c.stands(40, 300)
        self.play(swipe())
        read = [self.c.read_ms(k) for k in range(self.c.seen())]
        apart = [b - a for a, b in zip(read, read[1:])]
        waited = next(k for k, a in enumerate(apart) if a > 100)
        rest = apart[waited + 26:]
        self.assertGreater(len(rest), 20)
        self.assertTrue(all(7 <= a <= 9 for a in rest), rest)

    def test_steps_that_go_out_late_are_told_with_the_time_they_were_due(self):
        for at in range(8, 480, 48):   # the last ones before the lift too: they decide how far a list flies
            for by in 60, 300:
                with self.subTest(at=at, by=by):
                    self.c.begin()
                    self.c.wakes_late(at, by)
                    self.assertEqual(self.play(swipe())[0], 0)
                    self.assertEqual(self.events(), self.wanted(swipe()))
                    told = self.told()
                    self.assertEqual({round(b - a, 3) for a, b in zip(told, told[1:])}, {8.0})

    def test_both_stand_and_the_app_longer(self):
        for more in 20, 60, 300:
            with self.subTest(more=more):
                self.c.begin()
                self.c.wakes_late(200, 300)
                self.c.stands(200, more)
                rc, late = self.play(swipe())
                self.assertEqual((rc, self.events()), (0, self.wanted(swipe())))
                self.assertGreater(late, more)
                told = self.told()
                self.assertEqual({round(b - a, 3) for a, b in zip(told, told[1:])}, {8.0})

    def test_a_step_that_is_a_little_late_keeps_the_time_it_was_sent(self):
        self.c.wakes_late(100, 3)
        self.play(swipe())
        self.assertEqual(sum(round(b - a) == 11 for a, b in zip(self.told(), self.told()[1:])), 1)   # as before

    def test_a_plan_that_itself_stood_long_still_waits_for_the_app(self):
        self.c.wakes_late(100, 6000)
        self.c.stands(100, 200)
        self.assertEqual((self.play(swipe(60))[0], len(self.events())), (0, 62))

    def test_a_lift_that_waits_is_sent_and_a_touch_down_too(self):
        steps = [(MOVE, 0, 10, 10)] * 24 + [(UP, 0, 30, 30)]   # the ring is full just before the lift
        self.c.stands(0, 60)
        self.assertEqual(self.play(steps)[0], 0)
        self.assertEqual(self.events()[-1], (2, [(2, 30, 30)]))
        self.c.begin()
        self.c.stands(0, 60)
        self.assertEqual(self.play([(MOVE, 0, 10, 10)] * 24 + [(DOWN, 50, 40, 40), (UP, 0, 40, 40)])[0], 0)
        self.assertEqual(self.events()[-2:], [(0, [(0, 40, 40)]), (2, [(2, 40, 40)])])
        self.assertAlmostEqual(self.told()[-1] - self.told()[-2], 50)

    def test_the_hold_of_a_long_press_is_never_shorter(self):
        steps = [(DOWN, 0, 9, 9), *[(MOVE, 0, 9, 9)] * 23, (MOVE, 800, 40, 40), (MOVE, 8, 41, 41), (UP, 0, 41, 41)]
        self.c.stands(0, 300)
        self.assertEqual(self.play(steps)[0], 0)
        n = self.c.seen()
        self.assertGreaterEqual(self.c.read_ms(n - 2) - self.c.read_ms(n - 3), 799)

    def test_an_app_that_never_reads_ends_the_plan_after_a_bounded_time(self):
        for steps, on in (swipe(), 1), (pinch(), 2):
            with self.subTest(fingers=on):
                self.c.begin()
                self.c.stands(40, FOR_EVER)
                began = self.c.clock_ms()
                rc, late = self.play(steps)
                self.assertEqual((rc, late), (EAGAIN, 0))   # the error as before
                self.assertLess(self.c.clock_ms() - began, 2000 + 60 * 8)
                self.assertGreater(self.c.took(), 0)   # its sender is told that some of it arrived: nobody sends it again
                self.assertEqual(self.c.owed(), EAGAIN)
                before = self.c.sent()
                for _ in range(50):
                    self.assertEqual(self.c.owed(), EAGAIN)
                self.assertEqual(self.c.sent(), before)   # it looks, and writes nothing, while the app stands
                self.c.reads_again()
                self.assertEqual(self.c.owed(), 0)
                self.c.rest(5)
                last, seen = self.events()[-1], self.c.seen()
                self.assertEqual([f[0] for f in last[1]], [2] * on)   # every finger is up, where it was last
                self.assertTrue(all(self.c.edge(seen - 1, f) & 0x80 for f in range(on)))   # and cancelled: no list is thrown, no button pressed
                self.assertEqual([f[1:] for f in last[1]], [f[1:] for f in self.events()[-2][1]])
                self.assertEqual(self.c.owed(), 0)
                self.c.rest(5)
                self.assertEqual(self.c.seen(), seen)   # once

    def test_the_lift_goes_before_the_next_touch(self):
        self.c.stands(40, FOR_EVER)
        self.play(swipe())
        began = self.c.clock_ms()
        self.assertEqual(self.play([(DOWN, 50, 9, 9), (UP, 0, 9, 9)])[0], EAGAIN)   # the app still stands: nothing of this one is sent
        self.assertLess(self.c.clock_ms() - began, 2100)
        self.c.reads_again()
        self.assertEqual(self.play([(DOWN, 50, 9, 9), (UP, 0, 9, 9)])[0], 0)
        self.assertEqual([e[0] for e in self.events()[-4:]], [1, 2, 0, 2])

    def test_a_lift_that_is_sent_again_is_the_lift(self):
        self.assertEqual(self.play([(DOWN, 0, 9, 9), (MOVE, 0, 50, 50)])[0], 0)   # a finger that stays down, one plan for each part
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 60, 60)] * 23)[0], 0)   # full now
        self.assertEqual(self.play([(UP, 0, 60, 60)])[0], EAGAIN)
        self.assertEqual(self.c.owed(), EAGAIN)   # nobody may send it again
        self.c.reads_again()
        self.assertEqual(self.play([(UP, 0, 60, 60)])[0], 0)
        self.assertEqual([e[0] for e in self.events()].count(2), 1)
        self.assertFalse(self.c.edge(self.c.seen() - 1, 0) & 0x80)

    def test_a_lift_that_is_sent_again_is_not_lost_with_the_lease(self):
        self.assertEqual(self.play([(DOWN, 0, 9, 9)])[0], 0)
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 60, 60)] * 23)[0], 0)   # full now
        self.assertEqual(self.play([(UP, 0, 60, 60)])[0], EAGAIN)
        self.c.reads_again()
        self.c.lease_renews(1)
        self.addCleanup(self.c.lease_renews, 0)
        self.assertEqual(self.play([(UP, 0, 60, 60)])[0], 0)
        self.assertEqual([e[0] for e in self.events()].count(2), 1)

    def test_a_tap_that_was_answered_with_an_error_presses_nothing_later(self):
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23 + [(DOWN, 50, 9, 9), (UP, 0, 9, 9)])[0], EAGAIN)
        self.assertEqual(self.c.took(), 24)
        self.c.reads_again()
        self.assertEqual(self.c.owed(), 0)
        self.c.rest(5)
        self.assertEqual([e[0] for e in self.events()[-2:]], [0, 2])
        self.assertTrue(self.c.edge(self.c.seen() - 1, 0) & 0x80)   # cancelled

    def test_a_plan_of_which_nothing_arrived_says_so(self):
        self.assertEqual(self.play([(DOWN, 0, 9, 9), (UP, 0, 9, 9)])[0], 0)
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23)[0], 0)   # full now
        self.assertEqual(self.play([(DOWN, 0, 9, 9), (UP, 0, 9, 9)])[0], EAGAIN)
        self.assertEqual((self.c.took(), self.c.owed()), (0, 0))

    def test_keys_that_are_down_are_let_go(self):
        ctrl, left = (0, 0, 0, 7, 224), (0, 0, 0, 7, 80)   # delay, x, y, page, usage
        self.c.stands(0, FOR_EVER)
        chord = [(KEY_DOWN, *ctrl), (KEY_DOWN, *left), (KEY_UP, *left), (KEY_UP, *ctrl)]
        for full, want in (21, [(21, 224)]), (22, [(21, 80), (21, 224)]), (23, [(21, 224)]):
            with self.subTest(full=full):
                self.c.begin()
                self.c.stands(0, FOR_EVER)
                self.assertEqual(self.play([(MOVE, 0, 9, 9)] * full + chord)[0], EAGAIN)
                self.c.reads_again()
                self.assertEqual(self.c.owed(), 0)
                self.c.rest(5)
                ups = [(p, int(f[0][1])) for p, f in self.events()[24:]]
                self.assertEqual(ups, want)

    def test_a_persons_key_goes_up_as_the_key_that_went_down(self):
        """the word of who pressed it stands above the page in the plan, and goes to no app"""
        for who in 0, PERSON:
            letter = (0, 0, 0, 7 | who, 4)
            for plan, before in (([(KEY_DOWN, *letter), (KEY_DOWN, 0, 0, 0, 7 | who, 5)], []),   # down, and the next key finds the ring full
                                 ([(KEY_DOWN, *letter), (KEY_UP, *letter)], []),   # its lift finds it full
                                 ([(KEY_UP, *letter)], [(KEY_DOWN, *letter)])):   # its lift is a plan of its own
                with self.subTest(who=who, steps=plan):
                    self.c.begin()
                    if before:
                        self.assertEqual(self.play(before)[0], 0)
                    self.c.stands(0, FOR_EVER)
                    self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23 + plan)[0], EAGAIN)
                    self.c.reads_again()
                    self.assertEqual(self.c.owed(), 0)
                    self.c.rest(5)
                    keys = [(p, self.c.page(k), int(f[0][1])) for k, (p, f) in enumerate(self.events()) if p >= 20]
                    self.assertEqual(keys, [(20, 7, 4), (21, 7, 4)])

    def test_a_finger_is_lifted_once_when_only_the_key_beside_it_finds_the_ring_full(self):
        self.c.stands(0, FOR_EVER)
        both = [(DOWN, 0, 9, 9), (KEY_DOWN, 0, 0, 0, 7, 224), (MOVE, 0, 20, 20)]
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 22 + both)[0], EAGAIN)
        before, tries = self.c.sent(), 0
        while self.c.sent() < before + 2 and tries < 4:   # until the finger went and the key was refused
            self.c.reads_one()
            before, tries = self.c.sent(), tries + 1
            self.assertEqual(self.c.owed(), EAGAIN)
        self.c.reads_again()
        self.assertEqual(self.c.owed(), 0)
        self.c.rest(5)
        self.assertEqual([e[0] for e in self.events()].count(2), 1)
        self.assertEqual(self.events()[-1][0], 21)

    def test_more_keys_than_a_plan_keeps_are_no_harm(self):
        """eight are let go; nobody holds nine"""
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 4 + [(KEY_DOWN, 0, 0, 0, 7, 4 + k) for k in range(21)])[0], EAGAIN)
        self.c.reads_again()
        self.assertEqual(self.c.owed(), 0)
        self.c.rest(5)
        self.assertEqual([int(f[0][1]) for p, f in self.events() if p == 21], list(range(11, 3, -1)))

    def test_a_key_that_is_let_go_in_a_plan_of_its_own_is_let_go(self):
        self.assertEqual(self.play([(KEY_DOWN, 0, 0, 0, 7, 224)])[0], 0)
        self.assertEqual(self.c.owed(), 0)   # held on purpose
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23)[0], 0)   # full now
        self.assertEqual(self.play([(KEY_UP, 0, 0, 0, 7, 224)])[0], EAGAIN)
        self.c.reads_again()
        self.c.owed()
        self.c.rest(5)
        self.assertEqual(self.events()[-1], (21, [(0, 224, 0)]))

    def test_an_owed_key_does_not_stand_for_a_lift(self):
        self.assertEqual(self.play([(DOWN, 0, 9, 9), (KEY_DOWN, 0, 0, 0, 7, 224)])[0], 0)
        self.c.stands(0, FOR_EVER)
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23)[0], 0)   # full now
        self.assertEqual(self.play([(KEY_UP, 0, 0, 0, 7, 224)])[0], EAGAIN)
        self.c.reads_again()
        self.assertEqual(self.play([(UP, 0, 9, 9)])[0], 0)
        self.assertEqual([e[0] for e in self.events()[-2:]], [21, 2])   # the key, then the finger

    def test_an_owed_lift_that_finds_the_ring_still_full_is_kept(self):
        for keys in 0, 1:
            with self.subTest(keys=keys):
                self.c.begin()
                self.c.stands(0, FOR_EVER)
                last = [(KEY_DOWN, 0, 0, 0, 7, 224), (KEY_UP, 0, 0, 0, 7, 224)] if keys else [(DOWN, 0, 9, 9), (UP, 0, 9, 9)]
                self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23 + last)[0], EAGAIN)
                self.c.reads_one_and_another_comes()
                before = self.c.sent()
                self.assertEqual(self.c.owed(), EAGAIN)
                self.assertEqual(self.c.sent(), before + 1)   # it was tried: the app had read
                self.assertEqual(self.c.owed(), EAGAIN)
                self.assertEqual(self.c.sent(), before + 1)   # and waits again from where the app stands now
                self.c.reads_again()
                self.assertEqual(self.c.owed(), 0)
                self.c.rest(5)
                self.assertEqual(self.events()[-1][0], 21 if keys else 2)

    def test_the_lift_goes_in_the_pause_after_a_plan_that_failed(self):
        self.c.stands(40, FOR_EVER)
        self.play(swipe())
        self.c.goes_on_in(200)
        began = self.c.clock_ms()
        self.c.after_a_failure()
        self.assertAlmostEqual(self.c.clock_ms() - began, 500)
        k = self.c.seen() - 1
        self.assertEqual(self.c.phase(k), 2)
        self.assertLess(self.c.read_ms(k) - began, 215)   # as soon as the app reads, not after the pause

    def test_the_limits_are_time_of_the_host(self):
        """with a time scale of 10 the device's clock and sleeps are ten times slower, and the sender waits its 10 s all the same"""
        self.c.scaled(10)
        self.c.stands(0, FOR_EVER)
        began = self.c.clock_ms()
        self.assertEqual(self.play([(MOVE, 0, 9, 9)] * 23 + [(DOWN, 0, 9, 9), (UP, 0, 9, 9)])[0], EAGAIN)
        self.assertLess(self.c.clock_ms() - began, 210)
        began = self.c.clock_ms()
        self.assertEqual(self.play([(DOWN, 0, 9, 9), (UP, 0, 9, 9)])[0], EAGAIN)   # the owed lift's wait
        self.assertLess(self.c.clock_ms() - began, 210)
        began = self.c.clock_ms()
        self.c.after_a_failure()
        self.assertAlmostEqual(self.c.clock_ms() - began, 50)
        self.c.begin()
        self.c.scaled(10)
        self.c.stands(0, 190)
        self.c.and_again()   # it reads a little, again and again: 4 s of the host are 400 ms here
        began = self.c.clock_ms()
        self.assertEqual(self.play(swipe(120))[0], EAGAIN)
        self.assertLess(self.c.clock_ms() - began, 410 + 120 * 8)

    def test_the_time_told_never_goes_back(self):
        """a step 3 ms late has the time it was sent; the next one, due 1 ms after it and sent late, would be told with an earlier one"""
        now, due = [100, 111, 120], [100, 108, 109]
        told = (ctypes.c_double * 3)()
        self.c.told_for((ctypes.c_double * 3)(*now), (ctypes.c_double * 3)(*due), told, 3)
        self.assertEqual(list(told), [100, 111, 111])

    def test_a_finger_that_is_up_is_not_taken_away_again(self):
        """the second touch of a double tap, or of two pinches, did not get in: the first one was whole"""
        for first, second in ([(DOWN, 0, 9, 9), (UP, 0, 9, 9)], [(DOWN, 0, 9, 9)]), (pinch(3, 0), pinch(3, 0)[:3]):
            with self.subTest(steps=len(first)):
                self.c.begin()
                self.c.stands(0, FOR_EVER)
                fill = 24 - sum(s[0] != FINGER for s in first)
                self.assertEqual(self.play([(MOVE, 0, 9, 9)] * fill + first + second)[0], EAGAIN)
                self.assertEqual(self.c.owed(), 0)
                self.c.reads_again()
                self.c.rest(5)
                self.assertEqual(self.c.seen(), 24)

    def test_an_app_that_ended_is_owed_nothing(self):
        self.c.stands(40, FOR_EVER)
        self.play(swipe())
        self.c.app_ends()
        self.assertEqual(self.c.owed(), 0)
        self.c.begin()
        self.c.stands(40, 100)
        self.assertEqual(self.play(swipe())[0], 0)

    def test_an_app_that_ends_while_the_plan_waits_is_said_at_once(self):
        self.c.app_ends()
        self.assertEqual(self.play(swipe())[0], ESTALE)

    def test_an_app_that_reads_a_little_now_and_then_cannot_hold_a_plan_for_ever(self):
        self.c.stands(0, 1900)
        self.c.and_again()
        steps, began = swipe(120), self.c.clock_ms()
        rows, late = (Step * len(steps))(*[Step(*s) for s in steps]), ctypes.c_uint32()
        self.assertEqual(self.c.play(1, rows, len(steps), ctypes.byref(late)), EAGAIN)
        self.assertLessEqual(self.c.clock_ms() - began, 4000 + 120 * 8 + 10)

    def test_a_held_clock_does_not_hold_the_wait(self):
        self.c.stands(0, FOR_EVER)
        self.c.clock_held(1)
        self.assertEqual(self.play([(DOWN, 0, 9, 9)] + [(MOVE, 0, 9, 9)] * 30)[0], EAGAIN)
        self.c.clock_held(0)

    def test_the_answer_says_that_it_took_longer_only_when_it_did(self):
        text = INJECTOR.read_text()
        self.assertIn('if (end->late_ms) n += snprintf(body + n, sizeof(body) - (size_t)n, ",\\"stretched_ms\\":%u", end->late_ms);', text)
        self.assertIn('if (error) n += snprintf(body + n, sizeof(body) - (size_t)n, ",\\"sent\\":%u", end->sent);', text)
        self.assertIn('write_plan_result(index, error ? "abort" : "done", error, &end);', text)
        self.assertIn('if (error) back_off();', text)
        plan = cut(text, 'static int run_plan(', '/* Outcome file for the driver')
        self.assertNotIn('cv_iohid_transport_publish(', plan)   # each step of a plan goes the way that waits
        loop = cut(text, 'static void *run(void *context) {', '\n}\n')
        self.assertIn('lift_owed() ? CV_PLAN_OWED_RECHECK_MS : CV_PLAN_WATCH_RECHECK_MS', loop)   # an idle phone pays the lift too


if __name__ == '__main__':
    unittest.main()
