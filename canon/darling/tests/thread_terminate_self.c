// Run in a Darling guest against the candidate native core (D365).
//
// thread_terminate went to the hook that ends darlingserver's own kernel threads; for any other thread the hook threw
// ("terminate() called on non-kernel thread"). Upstream that ended the server; here D187's per-call catch turned it into
// a failed reply and the guest process aborted. A guest thread reaches it by ending itself (an in-process crash
// reporter's worker does). With the fix the caller's own thread waits in the call until its process ends (XNU's call never returns;
// on Linux a thread can only be ended from inside itself), and another thread of the process is refused KERN_NOT_SUPPORTED.
//
// One thread ends itself (its call must not return), a second sleeps, the main thread then asks to end the second (must
// be KERN_NOT_SUPPORTED), and a mach round-trip afterwards must still be answered. On the unfixed server (D187 catches the
// hook's throw and replies a failure) the self-terminating thread's call fails and the guest process aborts (SIGABRT), so
// no VERDICT line is printed (MEASURED); upstream without D187 the server itself ended.
//
// Release on exit: CHILDREN forked processes each park one thread the same way and then exit. The server must release
// each parked thread when its process ends; run_guest_probes.py checks that darlingserver's descriptor count is back
// within one of its count before the guest started (a parked thread never released keeps its process's pidfd).
#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

enum { CHILDREN = 8 };

static volatile int selfStarted;
static volatile int selfReturned;

static void* ends_itself(void* unused)
{
    (void)unused;
    selfStarted = 1;
    thread_terminate(mach_thread_self());   // never returns
    selfReturned = 1;
    return NULL;
}

static void* sleeps(void* unused)
{
    (void)unused;
    for (;;) pause();
    return NULL;
}

static kern_return_t server_answers(void)
{
    // a round-trip to darlingserver: if it is gone this never returns (the harness times out)
    struct task_dyld_info info;
    mach_msg_type_number_t count = TASK_DYLD_INFO_COUNT;
    memset(&info, 0, sizeof info);
    return task_info(mach_task_self(), TASK_DYLD_INFO, (task_info_t)&info, &count);
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);   // rows reach guest.log even when a call hangs and the harness kills the probe
    pthread_t a, b;
    pthread_create(&a, NULL, ends_itself, NULL);
    pthread_create(&b, NULL, sleeps, NULL);
    for (int i = 0; i < 1000 && !selfStarted; i++) usleep(1000);
    usleep(500000);   // let the self-terminate reach the server and park

    kern_return_t other = thread_terminate(pthread_mach_thread_np(b));
    usleep(500000);
    kern_return_t up = server_answers();

    printf("ROW self_returned=%d other=%d(0x%x) server=%d\n", selfReturned, other, other, up);
    int ok = selfReturned == 0 && other == KERN_NOT_SUPPORTED && up == KERN_SUCCESS;
    if (selfReturned) printf("FAIL thread_terminate of the calling thread returned\n");
    if (other != KERN_NOT_SUPPORTED) printf("FAIL thread_terminate of another thread was not refused KERN_NOT_SUPPORTED\n");
    if (up != KERN_SUCCESS) printf("FAIL the server did not answer afterwards (kr=%d)\n", up);

    int exited = 0;
    for (int i = 0; i < CHILDREN; i++) {
        pid_t kid = fork();
        if (kid == 0) {
            selfStarted = 0;
            pthread_t t;
            pthread_create(&t, NULL, ends_itself, NULL);
            for (int w = 0; w < 1000 && !selfStarted; w++) usleep(1000);
            usleep(200000);   // the thread parks in the server; then the process ends with it parked
            _exit(selfReturned ? 3 : 0);
        }
        int st = 0;
        if (kid > 0 && waitpid(kid, &st, 0) == kid && WIFEXITED(st) && WEXITSTATUS(st) == 0) exited++;
    }
    printf("ROW children=%d exited_with_a_parked_thread=%d\n", CHILDREN, exited);
    if (exited != CHILDREN) {
        printf("FAIL a child did not exit cleanly with its thread parked\n");
        ok = 0;
    }
    printf(ok ? "VERDICT thread_terminate_self PASS\n" : "VERDICT thread_terminate_self FAIL\n");
    fflush(stdout);
    _exit(ok ? 0 : 1);
}
