#ifndef FROSTLINE_NET_PROBE_POLICY_H
#define FROSTLINE_NET_PROBE_POLICY_H

#include <arpa/inet.h>
#include <netdb.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>

enum fl_probe_resolution {
    FL_PROBE_RESOLVED,
    FL_PROBE_REFUSED,
    FL_PROBE_DNS_FAILED,
};

// 100.100.100.0/24 is Tailscale's own service range (MagicDNS, the node's web client): never an app's backend.
static bool fl_probe_v4_blocked(uint32_t a, bool allow_restricted) {
    if ((a >> 24) == 0 || (a >> 28) >= 0xE || a == 0xA9FEA9FEu || a == 0xA9FEAA02u ||
        a == 0xA9FEAA17u || (a >> 8) == 0x646464u || a == 0xA83F8110u) return true;
    return !allow_restricted &&
        ((a >> 24) == 10 || (a >> 24) == 127 || (a >> 22) == (0x64400000u >> 22) ||
         (a >> 16) == 0xA9FE || (a >> 20) == (0xAC100000u >> 20) || (a >> 16) == 0xC0A8 ||
         (a >> 8) == 0xC00000 || (a >> 8) == 0xC00002 || (a >> 8) == 0xC63364 ||
         (a >> 8) == 0xCB0071 || (a >> 17) == (0xC6120000u >> 17));
}

// Addresses the controller reads off this box (its own tailnet ones): an answer equal to one is refused, whatever the box
// allows, because a service on this host answers there like on loopback. IPv4 is held in its mapped form.
#define FL_PROBE_MAX_DENY 8
struct fl_probe_deny {
    size_t count;
    uint8_t address[FL_PROBE_MAX_DENY][16];
};

// Add one numeric address from the controller's list; false for anything that is not one, or past the limit.
static bool fl_probe_deny_add(struct fl_probe_deny *deny, const char *text) {
    struct in_addr v4;
    struct in6_addr v6;
    if (!text || deny->count >= FL_PROBE_MAX_DENY) return false;
    uint8_t *slot = deny->address[deny->count];
    if (inet_pton(AF_INET, text, &v4) == 1) {
        memset(slot, 0, 10);
        slot[10] = slot[11] = 0xFF;
        memcpy(slot + 12, &v4, 4);
    } else if (inet_pton(AF_INET6, text, &v6) == 1) {
        memcpy(slot, &v6, 16);
    } else {
        return false;
    }
    deny->count++;
    return true;
}

static bool fl_probe_denied(const struct addrinfo *entry, const struct fl_probe_deny *deny) {
    if (!deny || !entry->ai_addr) return false;  // an address of any other shape is refused by fl_probe_address_blocked
    uint8_t form[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xFF};
    static const uint8_t nat64[12] = {0, 0x64, 0xFF, 0x9B};
    if (entry->ai_family == AF_INET && entry->ai_addrlen == sizeof(struct sockaddr_in)) {
        memcpy(form + 12, &((const struct sockaddr_in *)(const void *)entry->ai_addr)->sin_addr, 4);
    } else if (entry->ai_family == AF_INET6 && entry->ai_addrlen == sizeof(struct sockaddr_in6)) {
        memcpy(form, ((const struct sockaddr_in6 *)(const void *)entry->ai_addr)->sin6_addr.s6_addr, 16);
        if (!memcmp(form, nat64, sizeof nat64)) {  // 64:ff9b::a.b.c.d is a.b.c.d
            memset(form, 0, 10);
            form[10] = form[11] = 0xFF;
        }
    } else {
        return false;
    }
    for (size_t i = 0; i < deny->count && i < FL_PROBE_MAX_DENY; i++)
        if (!memcmp(form, deny->address[i], 16)) return true;
    return false;
}

static bool fl_probe_address_blocked(const struct addrinfo *entry, bool allow_restricted) {
    if (!entry->ai_addr) return true;
    if (entry->ai_family == AF_INET && entry->ai_addrlen == sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *v4 = (const void *)entry->ai_addr;
        return fl_probe_v4_blocked(ntohl(v4->sin_addr.s_addr), allow_restricted);
    }
    if (entry->ai_family != AF_INET6 || entry->ai_addrlen != sizeof(struct sockaddr_in6)) return true;
    const struct sockaddr_in6 *v6 = (const void *)entry->ai_addr;
    const uint8_t *b = v6->sin6_addr.s6_addr;
    static const uint8_t zeros[12];
    static const uint8_t nat64[12] = {0, 0x64, 0xFF, 0x9B};
    uint32_t tail = ((uint32_t)b[12] << 24) | ((uint32_t)b[13] << 16) | ((uint32_t)b[14] << 8) | b[15];
    if (IN6_IS_ADDR_V4MAPPED(&v6->sin6_addr) || !memcmp(b, nat64, sizeof nat64))
        return fl_probe_v4_blocked(tail, allow_restricted);
    static const uint8_t tailnet_service6[16] = {0xFD, 0x7A, 0x11, 0x5C, 0xA1, 0xE0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x53};
    if (!memcmp(b, zeros, sizeof zeros)) return tail != 1 || !allow_restricted;
    if (IN6_IS_ADDR_MULTICAST(&v6->sin6_addr) || !memcmp(b, tailnet_service6, sizeof tailnet_service6) ||
        (b[0] == 0xFD && b[1] == 0 && b[2] == 0x0E && b[3] == 0xC2)) return true;
    // Require admin approval outside global unicast, including local NAT64.
    return !allow_restricted && ((b[0] & 0xE0) != 0x20 || IN6_IS_ADDR_SITELOCAL(&v6->sin6_addr) ||
           (b[0] == 0x20 && b[1] == 0x02) ||
           (b[0] == 0x20 && b[1] == 0x01 && b[2] == 0x0D && b[3] == 0xB8));
}

static bool fl_probe_metadata_name(const char *host) {
    static const char *const names[] = {"metadata", "metadata.google.internal", "metadata.goog", "instance-data",
                                        "instance-data.ec2.internal", "metadata.tencentyun.com", "metadata.platformequinix.com"};
    size_t n = strlen(host);
    while (n && host[n - 1] == '.') --n;
    for (size_t i = 0; i < sizeof names / sizeof *names; i++)
        if (n == strlen(names[i]) && !strncasecmp(host, names[i], n)) return true;
    return false;
}

typedef int (*fl_probe_lookup)(const char *, const char *, const struct addrinfo *, struct addrinfo **);
typedef void (*fl_probe_free)(struct addrinfo *);

static enum fl_probe_resolution fl_probe_resolve(
    const char *host, const char *port, bool allow_restricted, const struct fl_probe_deny *deny,
    fl_probe_lookup lookup, fl_probe_free release, struct sockaddr_storage *endpoint, int *error
) {
    if (fl_probe_metadata_name(host)) return FL_PROBE_REFUSED;
    const struct addrinfo hints = {.ai_family = AF_UNSPEC, .ai_socktype = SOCK_STREAM, .ai_flags = AI_NUMERICSERV};
    struct addrinfo *answers = NULL;
    *error = lookup(host, port, &hints, &answers);
    if (*error || !answers) return FL_PROBE_DNS_FAILED;
    enum fl_probe_resolution result = FL_PROBE_RESOLVED;
    for (const struct addrinfo *entry = answers; entry; entry = entry->ai_next) {
        if (fl_probe_denied(entry, deny) || fl_probe_address_blocked(entry, allow_restricted)) {
            result = FL_PROBE_REFUSED;
            break;
        }
    }
    if (result == FL_PROBE_RESOLVED) {
        memset(endpoint, 0, sizeof *endpoint);
        memcpy(endpoint, answers->ai_addr, answers->ai_addrlen);
    }
    release(answers);
    return result;
}

static bool fl_probe_reads_body(int status, bool head) {
    return !head && status >= 200 && status != 204 && status != 205 && (status < 300 || status >= 400);
}

#endif
