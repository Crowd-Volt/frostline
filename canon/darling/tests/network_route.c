/* D406 guest probe: the questions by which Network.framework learns in a simulator whether there is a network, over which interface, and
 * what kind that is. Exits 0 when every check holds.
 *   - the route socket: 0.0.0.0 and :: are the default route, or no route (ESRCH); never the loopback, which is what Linux says to 0.0.0.0.
 *     127.0.0.1 and ::1 are the loopback
 *   - ioctl by an interface's Darwin name: its kind, flags and MTU, whether it costs, and which one it stands for
 *   - while /var/run/frostline-offline lies in the device, nothing but the device itself has a route
 * With DARLING_NETPATH=0 in the environment (the variant network_route_as_before) the answers are the ones from before D406.
 * With NETWORK_CARDS (the variants network_route_behind_bridges and network_route_ninth_card, which get a network of their own)
 * getifaddrs names these cards too, all of them and in this order (D411: there was room for five, and the way out is the last). */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <net/if_dl.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)
#define MARK "/var/run/frostline-offline"

/* <net/route.h> is not in the iOS SDK */
struct route_header { unsigned short length; unsigned char version, type; unsigned short index; int flags, addresses, pid, sequence, error, use; unsigned inits, metrics[14]; };
_Static_assert(sizeof(struct route_header) == 92, "rt_msghdr");
enum { VERSION = 5, GET = 4, GET_SILENT = 0x11, HAS_DESTINATION = 1, HAS_INTERFACE = 0x10, SCOPED = 0x1000000 };
enum { FLAGS = _IOWR('i', 17, struct ifreq), MTU = _IOWR('i', 51, struct ifreq), DELEGATE = _IOWR('i', 157, struct ifreq), EXPENSIVE = _IOWR('i', 160, struct ifreq),
       KIND = _IOWR('i', 173, struct ifreq), CONSTRAINED = _IOWR('i', 204, struct ifreq), ULTRA_CONSTRAINED = _IOWR('i', 218, struct ifreq) };
enum { LOOPBACK = 1, CABLE = 2, WIFI = 3 };

static char answered[16];      /* the interface's name in the last answer */

/* the index of the interface that leads to an address; 0: none (errno says why), as nw_route_get_ifindex() asks */
static int route(const char *address, int scope)
{
    static int sequence;
    struct { struct route_header h; unsigned char rest[256]; } m = { 0 };
    struct sockaddr_in6 to6 = { .sin6_len = sizeof(to6), .sin6_family = AF_INET6 };
    struct sockaddr_in to4 = { .sin_len = sizeof(to4), .sin_family = AF_INET };
    int six = strchr(address, ':') != NULL, size = six ? sizeof(to6) : sizeof(to4), mine = ++sequence;
    if (inet_pton(six ? AF_INET6 : AF_INET, address, six ? (void *)&to6.sin6_addr : (void *)&to4.sin_addr) != 1) abort();
    m.h.version = VERSION, m.h.type = GET_SILENT, m.h.flags = 0x807, m.h.addresses = HAS_DESTINATION | HAS_INTERFACE, m.h.pid = getpid(), m.h.sequence = mine;
    if (scope) m.h.flags |= SCOPED, m.h.index = (unsigned short)scope;
    memcpy(m.rest, six ? (void *)&to6 : (void *)&to4, size);
    m.rest[size] = 20, m.rest[size + 1] = AF_LINK;
    m.h.length = (unsigned short)(sizeof(m.h) + size + 20);
    int s = socket(PF_ROUTE, SOCK_RAW, PF_ROUTE), index = 0;
    answered[0] = 0;
    if (s < 0) return -1;
    if (write(s, &m, m.h.length) == m.h.length) {
        memset(&m, 0, sizeof(m));
        ssize_t n = read(s, &m, sizeof(m));
        if (n < (ssize_t)sizeof(m.h) || m.h.type != GET || m.h.sequence != mine || m.h.pid != getpid()) index = -1;
        else if (!(m.h.addresses & HAS_INTERFACE)) errno = m.h.error;
        else {
            struct sockaddr_dl *link = (void *)(m.rest + m.rest[0]);      /* behind the destination */
            if (m.rest[1] != (six ? AF_INET6 : AF_INET) || memcmp(m.rest + (six ? 8 : 4), six ? (void *)&to6.sin6_addr : (void *)&to4.sin_addr, six ? 16 : 4)) index = -2;
            else index = link->sdl_index, memcpy(answered, link->sdl_data, link->sdl_nlen < 15 ? link->sdl_nlen : 15);
        }
    }
    int e = errno;
    close(s);
    errno = e;
    return index;
}

/* the answer to one question about an interface; -1: refused, errno says how */
static int ask(const char *name, unsigned long question)
{
    struct ifreq r = { 0 };
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    strlcpy(r.ifr_name, name, sizeof(r.ifr_name));
    r.ifr_intval = 0x5a5a5a5a;
    int status = ioctl(s, question, &r), e = errno;
    close(s);
    errno = e;
    return status < 0 ? -1 : question == FLAGS ? (unsigned short)r.ifr_flags : question == KIND ? (int)r.ifr_ifru.ifru_functional_type : r.ifr_intval;
}

/* whether the host has an IPv4 default route, by the host's own table */
static int host_has_default_route(void)
{
    char line[256], name[64];
    unsigned to, gateway, flags;
    int found = 0;
    FILE *f = fopen("/Volumes/SystemRoot/proc/net/route", "r") ?: fopen("/proc/net/route", "r");
    if (!f) return -1;
    while (fgets(line, sizeof(line), f)) found |= sscanf(line, "%63s %x %x %x", name, &to, &gateway, &flags) == 4 && !to && (flags & 1);
    fclose(f);
    return found;
}

static int as_before(void)
{
    CHECK(route("0.0.0.0", 0) == 1 && !strcmp(answered, "lo0"));
    CHECK(route("127.0.0.1", 0) == 1);
    CHECK(route("::1", 0) == 0);
    CHECK(ask("lo0", KIND) == LOOPBACK);
    CHECK(ask("lo0", MTU) == -1 && ask("lo0", EXPENSIVE) == -1);
    return 0;
}

static int interfaces(int online)
{
    static const unsigned long all[] = { FLAGS, MTU, DELEGATE, EXPENSIVE, KIND, CONSTRAINED, ULTRA_CONSTRAINED };
    CHECK(ask("lo0", KIND) == LOOPBACK);
    CHECK((ask("lo0", FLAGS) & (IFF_UP | IFF_LOOPBACK)) == (IFF_UP | IFF_LOOPBACK));
    CHECK(ask("lo0", MTU) >= 1280);
    for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++) {
        struct ifreq r = { 0 };
        errno = 0;
        CHECK(ask("nosuch0", all[i]) == -1 && errno == ENXIO);
        CHECK(ioctl(-1, all[i], &r) == -1 && errno == EBADF);
    }
    if (!online) return 0;
    CHECK(ask("en0", KIND) == WIFI);
    CHECK((ask("en0", FLAGS) & (IFF_UP | IFF_LOOPBACK)) == IFF_UP);
    CHECK(ask("en0", MTU) >= 576 && ask("en0", MTU) <= 65535);
    CHECK(ask("en0", EXPENSIVE) == 0 && ask("en0", CONSTRAINED) == 0 && ask("en0", ULTRA_CONSTRAINED) == 0 && ask("en0", DELEGATE) == 0);
    /* a VPN's tunnel beside it, where the host has one, stands for it; another card is a cable */
    struct ifaddrs *all_of_them = NULL;
    CHECK(!getifaddrs(&all_of_them));
    for (struct ifaddrs *i = all_of_them; i; i = i->ifa_next) {
        if (!strcmp(i->ifa_name, "en0") || (i->ifa_flags & IFF_LOOPBACK)) continue;
        int tunnel = (i->ifa_flags & IFF_POINTOPOINT) != 0;
        CHECK(ask(i->ifa_name, KIND) == (tunnel ? WIFI : CABLE));
        CHECK(ask(i->ifa_name, DELEGATE) == (tunnel ? (int)if_nametoindex("en0") : 0));
        fprintf(stderr, "network_route: %s is %s\n", i->ifa_name, tunnel ? "a tunnel" : "a cable");
    }
    freeifaddrs(all_of_them);
    return 0;
}

/* getifaddrs gives lo0 and then the cards of NETWORK_CARDS, each with the address it was given: 10.n.0.2 for card n */
static int every_card(const char *wanted)
{
    char told[512] = "";
    struct ifaddrs *all = NULL;
    int n = 0;
    CHECK(!getifaddrs(&all));
    for (struct ifaddrs *i = all; i; i = i->ifa_next) {
        if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET || (i->ifa_flags & IFF_LOOPBACK)) continue;
        if (n++) strlcat(told, " ", sizeof(told));
        strlcat(told, i->ifa_name, sizeof(told));
        CHECK(ntohl(((struct sockaddr_in *)i->ifa_addr)->sin_addr.s_addr) == (10u << 24 | (unsigned)n << 16 | 2));
        CHECK(if_nametoindex(i->ifa_name) > 1);
    }
    freeifaddrs(all);
    if (strcmp(told, wanted)) {
        int out = route("0.0.0.0", 0);
        fprintf(stderr, "told of: %s; the way out is card %d (errno %d)\n", told, out, errno);
    }
    CHECK(!strcmp(told, wanted));
    return 0;
}

static int routes(int online)
{
    int en0 = (int)if_nametoindex("en0"), got = route("0.0.0.0", 0);
    if (online) {
        CHECK(en0 > 1);
        CHECK(got == en0 && !strcmp(answered, "en0"));
        CHECK(route("0.0.0.0", en0) == en0);
        CHECK(route("198.51.100.7", 0) > 1);      /* an address of documentation: only a default route leads there */
    } else
        CHECK(got == 0 && errno == ESRCH);
    CHECK(route("0.0.0.0", 1) == 0 && errno == ESRCH);      /* nothing leads out over the loopback */
    CHECK(route("::", 0) != 1 && route("::", 0) >= 0);
    CHECK(route("127.0.0.1", 0) == 1 && !strcmp(answered, "lo0"));
    CHECK(route("::1", 0) == 1 && !strcmp(answered, "lo0"));
    return 0;
}

static int offline(void)
{
    mkdir("/var", 0755), mkdir("/var/run", 0755);      /* a bare guest has neither */
    int f = open(MARK, O_CREAT | O_WRONLY, 0600);
    CHECK(f >= 0);
    close(f);
    CHECK(route("0.0.0.0", 0) == 0 && errno == ESRCH);
    CHECK(route("::", 0) == 0 && errno == ESRCH);
    CHECK(route("198.51.100.7", 0) == 0);
    CHECK(route("127.0.0.1", 0) == 1 && route("::1", 0) == 1);
    CHECK(unlink(MARK) == 0);
    return 0;
}

int main(void)
{
    const char *old = getenv("DARLING_NETPATH");
    int online = host_has_default_route();
    if (old && !strcmp(old, "0")) return as_before();
    unlink(MARK);
    CHECK(online >= 0);
    const char *cards = getenv("NETWORK_CARDS");
    if (cards && (every_card(cards) || !online)) return 1;
    if (interfaces(online) || routes(online) || offline() || routes(online)) return 1;
    fprintf(stderr, "network_route ok, the host has %s default route\n", online ? "a" : "no");
    return 0;
}
