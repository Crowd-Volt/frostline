#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "net_probe_policy.h"

static int lookups;
static bool return_both;
static const char *first_answer = "93.184.215.10";
static const char *second_answer = "169.254.169.254";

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
        assert(!getaddrinfo(second_answer, port, &numeric, &blocked));
        struct addrinfo *last = *out;
        while (last->ai_next) last = last->ai_next;
        last->ai_next = blocked;
    }
    return 0;
}

static enum fl_probe_resolution resolve_denying(bool allow_restricted, const struct fl_probe_deny *deny,
                                                struct sockaddr_storage *address) {
    int error = 0;
    return fl_probe_resolve("backend.example.test", "8443", allow_restricted, deny, fake_lookup, freeaddrinfo, address, &error);
}

static enum fl_probe_resolution resolve(bool allow_restricted, struct sockaddr_storage *address) {
    return resolve_denying(allow_restricted, NULL, address);
}

static void expect(const char *answer, bool plain, bool with_line, const struct fl_probe_deny *deny) {
    struct sockaddr_storage address = {0};
    first_answer = answer;
    lookups = 0;
    assert(resolve_denying(false, deny, &address) == (plain ? FL_PROBE_RESOLVED : FL_PROBE_REFUSED));
    lookups = 0;
    assert(resolve_denying(true, deny, &address) == (with_line ? FL_PROBE_RESOLVED : FL_PROBE_REFUSED));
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
                                          "100.100.101.1", "169.254.1.1", "fe80::1", "fd10::2",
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
    } else if (!strcmp(argv[1], "tailnet")) {
        // a tailnet host is a private address: refused without the box's line for the origin, allowed with it
        const char *const tailnet[] = {"100.64.0.1", "100.90.1.2", "100.101.102.103", "100.64.7.92", "100.127.255.254",
                                       "100.100.101.1", "100.100.99.255", "fd7a:115c:a1e0::5", "fd7a:115c:a1e0:ab12::2",
                                       "fd7a:115c:a1e0::54", "::ffff:100.90.1.2", "64:ff9b::645a:102"};
        for (size_t i = 0; i < sizeof tailnet / sizeof *tailnet; i++) expect(tailnet[i], false, true, NULL);
        // Tailscale's own services are never a backend, even with the line, in every form the device can be given
        const char *const service[] = {"100.100.100.0", "100.100.100.100", "100.100.100.200", "100.100.100.255",
                                       "fd7a:115c:a1e0::53", "::ffff:100.100.100.100", "64:ff9b::6464:6464"};
        for (size_t i = 0; i < sizeof service / sizeof *service; i++) expect(service[i], false, false, NULL);
        // the next addresses outside the range are ordinary public ones
        expect("100.63.255.255", true, true, NULL);
        expect("100.128.0.1", true, true, NULL);
        // a tailnet answer next to a public one, in either order, refuses the whole lookup (rebinding into the range)
        struct sockaddr_storage address = {0};
        return_both = true;
        second_answer = "100.90.1.2";
        first_answer = "93.184.215.10";
        lookups = 0;
        assert(resolve(false, &address) == FL_PROBE_REFUSED);
        second_answer = "93.184.215.10";
        first_answer = "100.90.1.2";
        lookups = 0;
        assert(resolve(false, &address) == FL_PROBE_REFUSED);
        lookups = 0;
        assert(resolve(true, &address) == FL_PROBE_RESOLVED);
        // metadata and loopback stay refused whatever else is allowed
        second_answer = "169.254.169.254";
        first_answer = "100.90.1.2";
        lookups = 0;
        assert(resolve(true, &address) == FL_PROBE_REFUSED);
    } else if (!strcmp(argv[1], "deny")) {
        // this box's own tailnet addresses, as the controller reads them: refused even with the box's line
        struct fl_probe_deny deny = {0};
        assert(fl_probe_deny_add(&deny, "100.101.102.103"));
        assert(fl_probe_deny_add(&deny, "fd7a:115c:a1e0::77"));
        const char *const own[] = {"100.101.102.103", "fd7a:115c:a1e0::77", "::ffff:100.101.102.103", "64:ff9b::6465:6667"};
        for (size_t i = 0; i < sizeof own / sizeof *own; i++) expect(own[i], false, false, &deny);
        // another tailnet host, and the box's own address without a list, are decided by the line alone
        expect("100.101.102.104", false, true, &deny);
        expect("fd7a:115c:a1e0::78", false, true, &deny);
        expect("100.101.102.103", false, true, NULL);
        // one own address among the answers refuses the lookup
        struct sockaddr_storage address = {0};
        return_both = true;
        first_answer = "100.101.102.104";
        second_answer = "100.101.102.103";
        lookups = 0;
        assert(resolve_denying(true, &deny, &address) == FL_PROBE_REFUSED);
        // the list takes numeric addresses only, and no more than it holds
        struct fl_probe_deny bad = {0};
        assert(!fl_probe_deny_add(&bad, NULL));
        assert(!fl_probe_deny_add(&bad, "box.example.ts.net"));
        assert(!fl_probe_deny_add(&bad, "100.101.102"));
        assert(!fl_probe_deny_add(&bad, ""));
        assert(bad.count == 0);
        for (int i = 0; i < FL_PROBE_MAX_DENY; i++) {
            char text[32];
            snprintf(text, sizeof text, "100.64.0.%d", i + 1);
            assert(fl_probe_deny_add(&bad, text));
        }
        assert(!fl_probe_deny_add(&bad, "100.64.0.99"));
        assert(bad.count == FL_PROBE_MAX_DENY);
    } else if (!strcmp(argv[1], "redirect")) {
        assert(!fl_probe_reads_body(302, false));
        assert(fl_probe_reads_body(200, false));
    } else {
        return EXIT_FAILURE;
    }
    return EXIT_SUCCESS;
}
