/* Directly launched negative fixture. A normal framework-initialized process
 * installs its own SIGSEGV handler, blocks SIGSEGV, verifies the visible mask,
 * then makes a genuine invalid read. The outer Linux controller must observe
 * SIGSEGV without the handler running. No fork, spawn, or explicit TLV access.
 * This tests one signal rule only; it grants no UI or application credit. */
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static void on_segv(int signal_number) {
    (void)signal_number;
    static const char marker[] = "blocked-fault-direct handler-ran\n";
    (void)write(STDOUT_FILENO, marker, sizeof(marker) - 1);
    _exit(40);
}

static int write_all(const char *text, size_t count) {
    /* Markers fit within PIPE_BUF. A short or failed write is a setup failure;
     * do not retry through an unrelated signal and then claim it was armed. */
    return write(STDOUT_FILENO, text, count) == (ssize_t)count ? 0 : -1;
}

int main(int argc, char **argv) {
    if (argc != 3 || (strcmp(argv[1], "4") && strcmp(argv[1], "5"))) return 2;
    const char *nonce = argv[2];
    if (strlen(nonce) != 16 || strspn(nonce, "0123456789abcdef") != 16) return 3;
    alarm(20);
    char begin[128], armed[160];
    int begin_size = snprintf(begin, sizeof(begin),
        "blocked-fault-direct nonce=%s begin\n", nonce);
    int armed_size = snprintf(armed, sizeof(armed),
        "blocked-fault-direct nonce=%s armed-handler=1 blocked=1 address=16\n", nonce);
    if (begin_size <= 0 || (size_t)begin_size >= sizeof(begin) ||
        armed_size <= 0 || (size_t)armed_size >= sizeof(armed)) return 4;
    if (write_all(begin, (size_t)begin_size)) return 5;

    struct sigaction action = {0};
    action.sa_handler = on_segv;
    if (sigemptyset(&action.sa_mask) || sigaction(SIGSEGV, &action, NULL)) return 41;
    sigset_t requested, observed;
    if (sigemptyset(&requested) || sigaddset(&requested, SIGSEGV) ||
        pthread_sigmask(SIG_BLOCK, &requested, NULL)) return 42;
    if (sigemptyset(&observed) || pthread_sigmask(SIG_BLOCK, NULL, &observed) ||
        sigismember(&observed, SIGSEGV) != 1) return 43;
    if (write_all(armed, (size_t)armed_size)) return 6;

    volatile const uintptr_t *bad = (volatile const uintptr_t *)(uintptr_t)16;
    uintptr_t value = *bad;
    (void)value;
    static const char survived[] = "blocked-fault-direct survived\n";
    (void)write(STDOUT_FILENO, survived, sizeof(survived) - 1);
    return 44;
}
