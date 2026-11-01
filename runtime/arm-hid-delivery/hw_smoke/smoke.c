/* Owned ARM Linux ELF calibration for the HID exit-origin hardware trace. No Darling,
 * Apple input or core. Mimics the traced HID lane's process shape: GDB runs "stage1",
 * which fork/execs "stage2", which fork/execs "app"; each parent waits for its child.
 * After the final exec the app calls the noinline marker once on its main thread, then
 * once on a new pthread created after GDB armed the breakpoint. */
#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

volatile unsigned long hw_smoke_marker_sum;

__attribute__((noinline, used)) void hw_smoke_marker(int who) {
    hw_smoke_marker_sum += (unsigned long)who;
    __asm__ volatile("" ::: "memory");
}

static void *worker(void *unused) {
    (void)unused;
    hw_smoke_marker(2);
    return NULL;
}

static int spawn(const char *self, const char *mode) {
    pid_t child = fork();
    if (child == 0) {
        execl(self, self, mode, (char *)NULL);
        _exit(127);
    }
    if (child < 0) return 90;
    int status = 0;
    if (waitpid(child, &status, 0) != child) return 91;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

int main(int argc, char **argv) {
    if (argc != 2) return 64;
    char self[4096];
    ssize_t n = readlink("/proc/self/exe", self, sizeof(self) - 1);
    if (n <= 0) return 65;
    self[n] = 0;
    if (!strcmp(argv[1], "stage1")) return spawn(self, "stage2");
    if (!strcmp(argv[1], "stage2")) return spawn(self, "app");
    if (strcmp(argv[1], "app")) return 64;
    usleep(200000);
    hw_smoke_marker(1);
    pthread_t thread;
    if (pthread_create(&thread, NULL, worker, NULL)) return 66;
    if (pthread_join(thread, NULL)) return 67;
    return hw_smoke_marker_sum == 3 ? 0 : 68;
}
