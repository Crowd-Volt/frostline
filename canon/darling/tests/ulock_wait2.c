// Run in a Darling guest against the candidate native core.
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

#define UL_COMPARE_AND_WAIT64 5
#define UL_COMPARE_AND_WAIT64_SHARED 6

int main(void)
{
    uint64_t value = UINT64_C(0x100000001);
    assert(syscall(544, UL_COMPARE_AND_WAIT64, &value, UINT64_C(1), UINT64_C(1000000), 0) == 0);
    assert(syscall(544, UL_COMPARE_AND_WAIT64, &value, value, UINT64_C(1000000), 0) == -1);
    assert(errno == ETIMEDOUT);

    uint64_t *shared = mmap(NULL, sizeof(*shared), PROT_READ | PROT_WRITE, MAP_ANON | MAP_SHARED, -1, 0);
    assert(shared != MAP_FAILED);
    *shared = value;
    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        long result = syscall(544, UL_COMPARE_AND_WAIT64_SHARED, shared, value, UINT64_C(2000000000), 0);
        _exit(result < 0);
    }

    int woke = 0;
    for (int attempt = 0; attempt < 200; attempt++) {
        if (syscall(516, UL_COMPARE_AND_WAIT64_SHARED, shared, 0) == 0) {
            woke = 1;
            break;
        }
        assert(errno == ENOENT);
        usleep(5000);
    }
    int status;
    assert(waitpid(child, &status, 0) == child);
    assert(woke && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    assert(munmap(shared, sizeof(*shared)) == 0);
    return 0;
}
