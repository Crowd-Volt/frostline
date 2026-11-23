#include <assert.h>
#include <stdlib.h>
#include "net_probe_policy.h"

static int lookups;
static bool return_both;
static const char *first_answer = "93.184.215.10";

static int fake_lookup(const char *host, const char *port, const struct addrinfo *hints, struct addrinfo **out) {
    assert(!strcmp(host, "backend.example.test"));
    assert(!strcmp(port, "8443"));
    assert(hints->ai_family == AF_UNSPEC);
    struct addrinfo numeric = *hints;
    numeric.ai_flags |= AI_NUMERICHOST;
    const char *address = ++lookups == 1 ? first_answer : "169.254.169.254";
    assert(!getaddrinfo(address, port, &numeric, out));
    if (return_both) {
        struct addrinfo *blocked = NULL;
        assert(!getaddrinfo("169.254.169.254", port, &numeric, &blocked));
        struct addrinfo *last = *out;
        while (last->ai_next) last = last->ai_next;
        last->ai_next = blocked;
    }
    return 0;
}

static enum fl_probe_resolution resolve(bool allow_restricted, struct sockaddr_storage *address) {
    int error = 0;
    return fl_probe_resolve("backend.example.test", "8443", allow_restricted, fake_lookup, freeaddrinfo, address, &error);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    struct sockaddr_storage address = {0};
    if (!strcmp(argv[1], "blocked")) {
        first_answer = "169.254.169.254";
        assert(resolve(false, &address) == FL_PROBE_REFUSED);
        assert(address.ss_family == 0);
        lookups = 0;
        first_answer = "93.184.215.10";
        return_both = true;
        assert(resolve(false, &address) == FL_PROBE_REFUSED);
        assert(address.ss_family == 0);
    } else if (!strcmp(argv[1], "rebind")) {
        assert(resolve(false, &address) == FL_PROBE_RESOLVED);
        assert(lookups == 1);
        assert(address.ss_family == AF_INET);
        const struct sockaddr_in *pinned = (const void *)&address;
        assert(pinned->sin_addr.s_addr == inet_addr(first_answer));
        assert(ntohs(pinned->sin_port) == 8443);
    } else if (!strcmp(argv[1], "restricted")) {
        const char *const restricted[] = {"127.0.0.1", "::1", "10.2.3.4", "172.20.1.2", "192.168.1.1",
                                          "192.0.2.201", "169.254.1.1", "fe80::1", "fd10::2",
                                          "::ffff:192.168.1.1", "64:ff9b::a00:2"};
        for (size_t i = 0; i < sizeof restricted / sizeof *restricted; i++) {
            first_answer = restricted[i];
            lookups = 0;
            assert(resolve(false, &address) == FL_PROBE_REFUSED);
            lookups = 0;
            assert(resolve(true, &address) == FL_PROBE_RESOLVED);
        }
        first_answer = "169.254.169.254";
        lookups = 0;
        assert(resolve(true, &address) == FL_PROBE_REFUSED);
    } else if (!strcmp(argv[1], "redirect")) {
        assert(!fl_probe_reads_body(302, false));
        assert(fl_probe_reads_body(200, false));
    } else {
        return EXIT_FAILURE;
    }
    return EXIT_SUCCESS;
}
