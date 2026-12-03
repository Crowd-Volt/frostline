// D297: the semaphore wait restart in libsystem_kernel's mach_traps.c, compiled on the host against a scripted server.
//
// run_semaphore_restart_test.sh cuts the D297 section out of the tree's mach_traps.c and includes it here. The RPC stubs play
// darlingserver (an abort, a send that never got out, a semaphore with a count) and the clock and TSD lookups are hook points:
// a guest signal handler can be made to run at any one of them, which a device cannot do on purpose. Each case states the XNU
// result it wants (osfmk/kern/sync_sema.c semaphore_wait_internal, a THREAD_ABORTSAFE wait).
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int kern_return_t;
typedef unsigned int mach_port_name_t;
typedef int clock_res_t;
#define KERN_SUCCESS 0
#define KERN_ABORTED 14
#define KERN_TERMINATED 37
#define KERN_OPERATION_TIMED_OUT 49
#define LINUX_EINTR 4
#define MACH_PORT_NULL 0u

static void __simple_printf(const char* format, ...) { printf("(stub printf) %s", format); }
static void __simple_abort(void) { printf("FAIL the section aborted\n"); exit(2); }

// ---- the scripted server and the hook points ----
enum call { WAIT, WAIT_SIGNAL, TIMEDWAIT, TIMEDWAIT_SIGNAL };
struct step { int code; int emulation; int guest; uint64_t advance; int post; bool destroy; };   // post, destroy: the handler's

static void* tsd[256];
static bool no_tsd;
static uint64_t clock_ns, clock_step, last_read;
static struct step script[8];
static int script_len, script_at;
static int sem_count;          // counts on the wait semaphore once the script has run out
static bool destroyed;         // the wait semaphore was destroyed
static int sends, polls, signal_halves, blocked, swallowed;
static int hooks, inject_at;   // the hook point (counted from the first send's return) where a guest handler runs
static bool armed, injected, in_hook;
static unsigned int last_sec;
static clock_res_t last_nsec;
static uint64_t deadline_ns;   // the trap's own deadline, from the clock at its entry
static int late_sends;         // restarts asking for more than the deadline leaves after the last clock read

void __fl_wait_irq_note(int guest_signal);

static void hook(void)
{
    if (!armed || in_hook)
        return;
    if (++hooks == inject_at) {
        in_hook = true;
        __fl_wait_irq_note(1);   // a guest handler runs here, as sigexc_handler would dispatch it
        in_hook = false;
        injected = true;
    }
}

void* sys_thread_lookup_tsd_base(void)
{
    hook();
    return no_tsd ? NULL : tsd;
}

static uint64_t mach_absolute_time(void)
{
    hook();
    last_read = clock_ns;
    clock_ns += clock_step;
    return last_read;
}

static int serve(enum call call, unsigned int sec, clock_res_t nsec)
{
    bool timed = call == TIMEDWAIT || call == TIMEDWAIT_SIGNAL;
    bool poll = timed && sec == 0 && nsec == 0;
    sends++;
    polls += poll;
    if (timed && !poll && sends > 1) {
        last_sec = sec;
        last_nsec = nsec;
        if (deadline_ns != UINT64_MAX && last_read + (uint64_t) sec * 1000000000ull + (uint64_t) nsec > deadline_ns)
            late_sends++;
    }
    if (script_at < script_len) {
        struct step s = script[script_at++];
        if (s.code != -LINUX_EINTR && (call == WAIT_SIGNAL || call == TIMEDWAIT_SIGNAL))
            signal_halves++;
        if (s.emulation) {
            in_hook = true;
            __fl_wait_irq_note(0);   // a thread_suspend while the server holds the wait
            in_hook = false;
        }
        if (s.guest) {
            in_hook = true;
            __fl_wait_irq_note(1);
            in_hook = false;
            sem_count += s.post;
            destroyed = s.destroy;
        }
        clock_ns += s.advance;
        if (script_at == 1)
            armed = true;
        return s.code;
    }
    if (call == WAIT_SIGNAL || call == TIMEDWAIT_SIGNAL)
        signal_halves++;
    if (destroyed)
        return KERN_TERMINATED;
    if (sem_count > 0) {
        sem_count--;
        return KERN_SUCCESS;
    }
    if (poll)
        return KERN_OPERATION_TIMED_OUT;
    // the wait blocks: on a device it waits for a semaphore_signal (or forever)
    blocked++;
    if (injected)
        swallowed++;   // a guest handler already ran inside this trap: XNU's abort-safe wait would have ended
    return KERN_SUCCESS;
}

int dserver_rpc_semaphore_wait(uint32_t w) { (void) w; return serve(WAIT, 0, 0); }
int dserver_rpc_semaphore_wait_signal(uint32_t w, uint32_t s) { (void) w; (void) s; return serve(WAIT_SIGNAL, 0, 0); }
int dserver_rpc_semaphore_timedwait(uint32_t w, uint32_t sec, uint32_t nsec) { (void) w; return serve(TIMEDWAIT, sec, (clock_res_t) nsec); }
int dserver_rpc_semaphore_timedwait_signal(uint32_t w, uint32_t s, uint32_t sec, uint32_t nsec)
{
    (void) w;
    (void) s;
    return serve(TIMEDWAIT_SIGNAL, sec, (clock_res_t) nsec);
}

#include "d297_section.inc"

// ---- the cases ----
static int failures;

static void reset(void)
{
    memset(tsd, 0, sizeof(tsd));
    no_tsd = false;
    clock_ns = 1000000000000ull;
    clock_step = 0;
    last_read = 0;
    script_len = script_at = 0;
    sem_count = 0;
    destroyed = false;
    sends = polls = signal_halves = blocked = swallowed = late_sends = 0;
    hooks = 0;
    inject_at = -1;
    armed = injected = in_hook = false;
    last_sec = 0;
    last_nsec = 0;
    deadline_ns = UINT64_MAX;
}

static kern_return_t run(enum call call, unsigned int sec, clock_res_t nsec)
{
    if (call == TIMEDWAIT || call == TIMEDWAIT_SIGNAL) {
        uint64_t interval = (uint64_t) sec * 1000000000ull + (uint64_t) nsec;
        deadline_ns = clock_ns + interval < clock_ns ? UINT64_MAX : clock_ns + interval;
    }
    switch (call) {
    case WAIT: return semaphore_wait_trap_impl(1);
    case WAIT_SIGNAL: return semaphore_wait_signal_trap_impl(1, 2);
    case TIMEDWAIT: return semaphore_timedwait_trap_impl(1, sec, nsec);
    case TIMEDWAIT_SIGNAL: return semaphore_timedwait_signal_trap_impl(1, 2, sec, nsec);
    }
    return -1;
}

static void check(bool ok, const char* name, const char* detail)
{
    printf("%s %s: %s\n", ok ? "ok" : "FAIL", name, detail);
    failures += !ok;
}

static const char* const names[] = { "wait", "wait_signal", "timedwait", "timedwait_signal" };

static void add(int code, int emulation, int guest, uint64_t advance)
{
    script[script_len++] = (struct step) { code, emulation, guest, advance };
}

int main(void)
{
    char detail[256];

    // Finding 1: a guest handler that runs anywhere between a suspend-aborted send's return and the next send ends the
    // wait (XNU: a handler that ran inside the trap means the abort-safe wait was interrupted). Every hook point is tried.
    for (enum call call = WAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        int points = 0, bad = 0, first_bad = 0;
        for (int at = 1; at < 64; at++) {
            reset();
            add(KERN_ABORTED, 1, 0, 1000000);
            inject_at = at;
            kern_return_t kr = run(call, 5, 0);
            if (!injected)
                break;
            points++;
            if (swallowed || kr != KERN_ABORTED) {
                bad++;
                if (!first_bad)
                    first_bad = at;
            }
        }
        char name[64];
        snprintf(name, sizeof(name), "%s-guest-signal-in-restart-gap", names[call]);
        snprintf(detail, sizeof(detail), "%d of %d hook points swallowed the signal (first at %d)", bad, points, first_bad);
        check(points > 0 && bad == 0, name, detail);
    }

    // Finding 3: a wait-and-signal whose send came back EINTR never reached the server, so neither half ran: the restart
    // sends both. One the server aborted has signalled already and repeats only the wait.
    for (enum call call = WAIT_SIGNAL; call <= TIMEDWAIT_SIGNAL; call += 2) {
        char name[64];
        reset();
        add(-LINUX_EINTR, 1, 0, 0);
        sem_count = 1;
        kern_return_t kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-eintr-suspend-sends-both-halves", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want 0), signal halves %d (want 1)", kr, signal_halves);
        check(kr == KERN_SUCCESS && signal_halves == 1, name, detail);

        reset();
        add(KERN_ABORTED, 1, 0, 0);
        sem_count = 1;
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-aborted-suspend-signals-once", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want 0), signal halves %d (want 1)", kr, signal_halves);
        check(kr == KERN_SUCCESS && signal_halves == 1, name, detail);

        // XNU runs the signal half before it blocks, so a guest signal never skips it
        reset();
        add(-LINUX_EINTR, 0, 1, 0);
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-eintr-guest-signal-still-signals", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), signal halves %d (want 1)", kr, KERN_ABORTED, signal_halves);
        check(kr == KERN_ABORTED && signal_halves == 1, name, detail);
    }

    // a plain wait whose send came back EINTR for a suspend is sent again
    reset();
    add(-LINUX_EINTR, 1, 0, 0);
    sem_count = 1;
    kern_return_t kr = run(WAIT, 0, 0);
    snprintf(detail, sizeof(detail), "kr=%d (want 0), sends %d (want 2)", kr, sends);
    check(kr == KERN_SUCCESS && sends == 2, "wait-eintr-suspend-sent-again", detail);

    // Finding 4a: XNU saturates the deadline (clock_absolutetime_interval_to_deadline); an overflow must not time out early
    for (enum call call = TIMEDWAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        clock_ns = UINT64_MAX - 2000000000000000000ull;   // 0xFFFFFFFF s is ~4.3e18 ns: the sum wraps
        add(KERN_ABORTED, 1, 0, 1000000);
        sem_count = 1;
        kr = run(call, 0xFFFFFFFFu, 0);
        snprintf(name, sizeof(name), "%s-deadline-saturates", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want 0) sends %d (want 2) restart sec=%u", kr, sends, last_sec);
        check(kr == KERN_SUCCESS && sends == 2 && last_sec >= 2000000000u, name, detail);
    }

    // Finding 4b: one deadline per trap: every restart asks for exactly what is left after the clock read it made
    for (enum call call = TIMEDWAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        clock_step = 1000000;   // each clock read takes 1 ms
        for (int i = 0; i < 4; i++)
            add(KERN_ABORTED, 1, 0, 100000000);
        kr = run(call, 1, 0);
        snprintf(name, sizeof(name), "%s-one-deadline", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d, restarts past the deadline %d (want 0)", kr, late_sends);
        check(late_sends == 0 && sends >= 4, name, detail);
    }

    // a suspend held past the deadline: the wait times out when it is resumed, without another send
    for (enum call call = TIMEDWAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        add(KERN_ABORTED, 1, 0, 300000000);
        kr = run(call, 0, 200000000);
        snprintf(name, sizeof(name), "%s-suspended-past-deadline", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), sends %d (want 1)", kr, KERN_OPERATION_TIMED_OUT, sends);
        check(kr == KERN_OPERATION_TIMED_OUT && sends == 1, name, detail);
    }

    // a guest signal during the wait ends it; a suspend before it changes nothing
    for (enum call call = WAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        add(KERN_ABORTED, 1, 0, 0);
        add(KERN_ABORTED, 0, 1, 0);
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-suspend-then-guest-signal-aborts", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), blocked %d (want 0), signal halves %d", kr, KERN_ABORTED, blocked,
            signal_halves);
        check(kr == KERN_ABORTED && !blocked && signal_halves == (call == WAIT_SIGNAL || call == TIMEDWAIT_SIGNAL), name,
            detail);
    }

    // A guest handler that ran while the server held the wait: XNU's trap has completed with KERN_ABORTED before the
    // handler runs (sync_sema.c semaphore_wait_continue, THREAD_INTERRUPTED), so the wait sends nothing more and nothing
    // the handler did changes its result
    for (enum call call = WAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        add(KERN_ABORTED, 0, 1, 0);
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-guest-signal-sends-nothing-more", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), sends %d (want 1)", kr, KERN_ABORTED, sends);
        check(kr == KERN_ABORTED && sends == 1, name, detail);

        reset();
        add(KERN_ABORTED, 0, 1, 0);
        script[0].post = 1;
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-handler-post-survives", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), count %d (want 1)", kr, KERN_ABORTED, sem_count);
        check(kr == KERN_ABORTED && sem_count == 1, name, detail);

        reset();
        add(KERN_ABORTED, 0, 1, 0);
        script[0].destroy = true;
        kr = run(call, 5, 0);
        snprintf(name, sizeof(name), "%s-handler-destroy-still-aborted", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d)", kr, KERN_ABORTED);
        check(kr == KERN_ABORTED, name, detail);
    }
    for (enum call call = TIMEDWAIT; call <= TIMEDWAIT_SIGNAL; call++) {
        char name[64];
        reset();
        add(KERN_ABORTED, 0, 1, 60000000);
        kr = run(call, 0, 50000000);
        snprintf(name, sizeof(name), "%s-handler-past-deadline-aborts", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d)", kr, KERN_ABORTED);
        check(kr == KERN_ABORTED, name, detail);
    }
    // the same for a plain wait whose send came back EINTR: it has no signal half left to run
    for (enum call call = WAIT; call <= TIMEDWAIT; call += 2) {
        char name[64];
        reset();
        add(-LINUX_EINTR, 0, 1, 60000000);
        script[0].post = 1;
        kr = run(call, 0, 50000000);
        snprintf(name, sizeof(name), "%s-eintr-guest-signal-sends-nothing-more", names[call]);
        snprintf(detail, sizeof(detail), "kr=%d (want %d), count %d (want 1), sends %d (want 1)", kr, KERN_ABORTED, sem_count,
            sends);
        check(kr == KERN_ABORTED && sem_count == 1 && sends == 1, name, detail);
    }

    // a thread without its own TSD base counts nothing and keeps the old result
    reset();
    no_tsd = true;
    add(KERN_ABORTED, 1, 0, 0);
    kr = run(TIMEDWAIT, 5, 0);
    snprintf(detail, sizeof(detail), "kr=%d (want %d), sends %d (want 1)", kr, KERN_ABORTED, sends);
    check(kr == KERN_ABORTED && sends == 1, "timedwait-no-tsd-base-old-result", detail);

    printf("semaphore_restart_host: %d failure(s)\n", failures);
    return failures != 0;
}
