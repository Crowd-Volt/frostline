/* Device unit for the published Darwin interface name and functional type ioctl.
 * Build as a simulator dylib and load into the controlled app under test.
 * The parity-ifunit log must contain pass=1. */
#include <errno.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#define DARWIN_SIOCGIFFUNCTIONALTYPE _IOWR('i', 173, struct ifreq)

__attribute__((constructor)) static void test_loopback_functional_type(void)
{
    const int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct ifaddrs *entries = NULL;
    if (fd < 0 || getifaddrs(&entries) != 0) {
        fprintf(stderr, "parity-ifunit startup-failed errno=%d\n", errno);
        if (fd >= 0) close(fd);
        return;
    }

    const struct ifaddrs *loop = entries;
    for (; loop; loop = loop->ifa_next) {
        if (loop->ifa_name && (loop->ifa_flags & IFF_LOOPBACK) && loop->ifa_addr &&
            loop->ifa_addr->sa_family == AF_INET) break;
    }
    struct ifreq request = {0};
    strlcpy(request.ifr_name, loop ? loop->ifa_name : "missing", sizeof(request.ifr_name));
    int status = ioctl(fd, DARWIN_SIOCGIFFUNCTIONALTYPE, &request);
    const int error = status < 0 ? errno : 0;
    const unsigned type = request.ifr_ifru.ifru_functional_type;
    const int bad_fd = ioctl(-1, DARWIN_SIOCGIFFUNCTIONALTYPE, &request);
    const int bad_fd_error = bad_fd < 0 ? errno : 0;
    fprintf(stderr, "parity-ifunit name=%s flags=%x status=%d errno=%d type=%u badfd=%d pass=%d\n",
            request.ifr_name, loop ? loop->ifa_flags : 0, status, error, type, bad_fd_error,
            loop && status == 0 && type == 1 && bad_fd == -1 && bad_fd_error == EBADF);
    freeifaddrs(entries);
    close(fd);
}
