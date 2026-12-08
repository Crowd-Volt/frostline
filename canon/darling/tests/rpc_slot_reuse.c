// Run in a Darling guest against the candidate native core (D316).
//
// lab 3 0228 keeps, per RPC socket, the buffer of the receive in progress. A thread that ends inside a receive (here: a
// signal handler that interrupted its blocking mach_msg receive calls pthread_exit) never put the previous value back.
// Its socket number then goes to a later thread, whose first receive took the dead thread's buffer for an outer receive:
// a SIGSEGV in dserver_rpc_hooks_receive_message (RocketChat on the 4.38.32 board; here the new thread's first RPC, as
// glibc hands it the joined thread's stack). With D316 the ending thread clears its slot and the probe ends 0; the
// harness also requires D316's 'thread ended inside a receive' line, so a run whose signals all missed the receive fails.
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#define ROUNDS 8
#define LATER_THREADS 16

static volatile int receiving;

static void leave_thread(int sig)
{
    (void)sig;
    pthread_exit(NULL);   // ends this thread inside the interrupted receive
}

static void* receiver(void* arg)
{
    (void)arg;
    mach_port_t port = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS)
        return (void*)1;
    struct { mach_msg_header_t header; char body[64]; mach_msg_trailer_t trailer; } msg;
    memset(&msg, 0, sizeof(msg));
    receiving = 1;
    // blocks in darlingserver until the signal arrives: the RPC receive is in progress
    mach_msg(&msg.header, MACH_RCV_MSG, 0, sizeof(msg), port, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
    return (void*)2;   // not reached: the handler ends the thread
}

static void* later(void* arg)
{
    (void)arg;
    // a few RPCs on this thread's own (possibly reused) socket number
    for (int i = 0; i < 4; i++) {
        mach_port_t port = MACH_PORT_NULL;
        if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS)
            return (void*)1;
        mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1);
    }
    return NULL;
}

int main(void)
{
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = leave_thread;
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGUSR1, &sa, NULL)) {
        perror("sigaction");
        return 1;
    }
    for (int round = 0; round < ROUNDS; round++) {
        pthread_t t;
        receiving = 0;
        if (pthread_create(&t, NULL, receiver, NULL))
            return 1;
        while (!receiving)
            usleep(1000);
        usleep(100000);   // let it reach recvmsg
        pthread_kill(t, SIGUSR1);
        void* r = NULL;
        pthread_join(t, &r);   // its stack goes back to the allocator (glibc may hand it to the next thread)
        for (int i = 0; i < LATER_THREADS; i++) {
            pthread_t u;
            void* ur = NULL;
            if (pthread_create(&u, NULL, later, NULL))
                return 1;
            pthread_join(u, &ur);
            if (ur) {
                printf("rpc_slot_reuse: round %d: a later thread's RPC failed\n", round);
                return 1;
            }
        }
    }
    printf("rpc_slot_reuse: PASS %d rounds\n", ROUNDS);
    return 0;
}
