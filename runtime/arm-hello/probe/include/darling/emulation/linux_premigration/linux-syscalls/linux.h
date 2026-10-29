// arm-hello native probe: Darling's LINUX_SYSCALL, for Linux
#include <sys/syscall.h>
#include <unistd.h>
#define LINUX_SYSCALL(...) syscall(__VA_ARGS__)
