/* lab 2 t143: the Linux host's network state for the simulator's configd (FrostlineNetState.dylib, inserted into configd_sim
 * only; launcher.c LINUX_DISPLAY_CONFIGD_INSERT).
 *
 * On a Mac, configd_sim's SimulatorSupport plugin mirrors the Mac's own configd (Setup:/State: Network Service and Interface
 * keys) into the simulator's store; IPMonitor in configd_sim then computes the primary service, publishes the network
 * information (nwi: NWPathMonitor, SCNetworkReachability, AFNetworkAvailability) and the DNS configuration. Here there is no Mac
 * configd (SimulatorSupport aborted: store_host NULL), so the job runs with SimulatorSupport blocked (-B) and this library writes
 * the same keys from the Linux host: the IPv4 default-route interface as en0 (the name Darling's getifaddrs gives it, canon D81),
 * its IPv4/IPv6 addresses, the routers and resolv.conf's DNS servers. It re-reads the host every FROSTLINE_NETSTATE_POLL_S seconds
 * (default 5; 0 = seed once) and rewrites only on a change, removing the keys when the host has no default route (offline), or while
 * `frostline device conditions` has the device offline: then the file /var/run/frostline-offline lies in the device, and the core finds
 * no way out of it either (canon D406). That file is heard of at once, by a watch on its folder.
 * The simulator's configd accepts writes from every process (configd session.c hasRootAccess, TARGET_OS_SIMULATOR). */
#include <CoreFoundation/CoreFoundation.h>
#include <arpa/inet.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

extern const char *getprogname(void);

typedef const struct __SCDynamicStore *SCDynamicStoreRef;
static SCDynamicStoreRef (*p_create)(CFAllocatorRef, CFStringRef, void *, void *);
static Boolean (*p_set_multiple)(SCDynamicStoreRef, CFDictionaryRef, CFArrayRef, CFArrayRef);

#define HOST "/Volumes/SystemRoot"
#define SVC "F7057E57-0E7C-4C2A-9B1E-46524F53544C"
#define MAXA 8
#define RUN "/var/run"
#define OFFLINE RUN "/frostline-offline"

struct netstate {
    char ifname[32];                 /* the Linux interface of the IPv4 default route ("" = offline) */
    char router4[INET_ADDRSTRLEN];
    char a4[MAXA][INET_ADDRSTRLEN], m4[MAXA][INET_ADDRSTRLEN]; int n4;
    char a6[MAXA][INET6_ADDRSTRLEN]; int p6[MAXA]; int n6;
    char router6[INET6_ADDRSTRLEN];
    char dns[MAXA][INET6_ADDRSTRLEN]; int ndns;
    char search[MAXA][128]; int nsearch;
};

static void ns_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void ns_log(const char *fmt, ...)
{
    va_list ap; va_start(ap, fmt);
    fputs("FROSTLINE_NETSTATE ", stderr); vfprintf(stderr, fmt, ap); fputc('\n', stderr);
    va_end(ap);
}

static void read_route4(struct netstate *s)
{
    FILE *f = fopen(HOST "/proc/net/route", "r");
    char line[256];
    if (!f) return;
    if (!fgets(line, sizeof line, f)) { fclose(f); return; }
    while (fgets(line, sizeof line, f)) {
        char ifn[32]; unsigned dest, gw, flags; int metric_unused;
        if (sscanf(line, "%31s %x %x %x %*d %*d %d", ifn, &dest, &gw, &flags, &metric_unused) != 5) continue;
        if (dest != 0 || !(flags & 0x1) /* RTF_UP */) continue;
        snprintf(s->ifname, sizeof s->ifname, "%s", ifn);
        struct in_addr a = { .s_addr = gw };   /* /proc/net/route prints the address in host (little-endian) order of the word */
        inet_ntop(AF_INET, &a, s->router4, sizeof s->router4);
        break;
    }
    fclose(f);
}

static void read_addrs4(struct netstate *s)
{
    struct ifaddrs *ifa = NULL;
    if (getifaddrs(&ifa) != 0) return;
    for (struct ifaddrs *p = ifa; p && s->n4 < MAXA; p = p->ifa_next) {
        if (!p->ifa_addr || p->ifa_addr->sa_family != AF_INET || strcmp(p->ifa_name, "en0")) continue;
        inet_ntop(AF_INET, &((struct sockaddr_in *)p->ifa_addr)->sin_addr, s->a4[s->n4], INET_ADDRSTRLEN);
        if (p->ifa_netmask) inet_ntop(AF_INET, &((struct sockaddr_in *)p->ifa_netmask)->sin_addr, s->m4[s->n4], INET_ADDRSTRLEN);
        else snprintf(s->m4[s->n4], INET_ADDRSTRLEN, "255.255.255.255");
        s->n4++;
    }
    freeifaddrs(ifa);
}

static int hex_to_in6(const char *h, struct in6_addr *a)
{
    if (strlen(h) != 32) return -1;
    for (int i = 0; i < 16; i++) { unsigned v; if (sscanf(h + 2 * i, "%2x", &v) != 1) return -1; a->s6_addr[i] = (uint8_t)v; }
    return 0;
}

static void read_addrs6(struct netstate *s)
{
    FILE *f = fopen(HOST "/proc/net/if_inet6", "r");
    char line[256];
    if (f) {
        while (fgets(line, sizeof line, f) && s->n6 < MAXA) {
            char hex[64], ifn[32]; unsigned idx, plen, scope, flags; struct in6_addr a;
            if (sscanf(line, "%63s %x %x %x %x %31s", hex, &idx, &plen, &scope, &flags, ifn) != 6) continue;
            if (strcmp(ifn, s->ifname) || scope != 0 /* global */ || (flags & 0x20 /* IFA_F_TENTATIVE */) || hex_to_in6(hex, &a)) continue;
            inet_ntop(AF_INET6, &a, s->a6[s->n6], INET6_ADDRSTRLEN); s->p6[s->n6] = (int)plen; s->n6++;
        }
        fclose(f);
    }
    if (!s->n6 || !(f = fopen(HOST "/proc/net/ipv6_route", "r"))) return;
    while (fgets(line, sizeof line, f)) {
        char dst[64], dlen[8], src[64], slen[8], nh[64], ifn[32]; struct in6_addr a;
        if (sscanf(line, "%63s %7s %63s %7s %63s %*s %*s %*s %*s %31s", dst, dlen, src, slen, nh, ifn) != 6) continue;
        if (strcmp(dlen, "00") || strcmp(ifn, s->ifname) || hex_to_in6(dst, &a) || !IN6_IS_ADDR_UNSPECIFIED(&a) || hex_to_in6(nh, &a)
            || IN6_IS_ADDR_UNSPECIFIED(&a)) continue;
        inet_ntop(AF_INET6, &a, s->router6, sizeof s->router6);
        break;
    }
    fclose(f);
}

static void read_dns(struct netstate *s)
{
    FILE *f = fopen(HOST "/etc/resolv.conf", "r");
    char line[512];
    if (!f) return;
    while (fgets(line, sizeof line, f)) {
        char w[16], v[400];
        if (sscanf(line, "%15s %399[^\n]", w, v) != 2) continue;
        if (!strcmp(w, "nameserver") && s->ndns < MAXA) {
            char a[INET6_ADDRSTRLEN]; struct in6_addr t6; struct in_addr t4;
            if (sscanf(v, "%45s", a) == 1 && (inet_pton(AF_INET, a, &t4) == 1 || inet_pton(AF_INET6, a, &t6) == 1))
                snprintf(s->dns[s->ndns++], INET6_ADDRSTRLEN, "%s", a);
        } else if (!strcmp(w, "search") || !strcmp(w, "domain")) {
            s->nsearch = 0;
            for (char *tok = strtok(v, " \t"); tok && s->nsearch < MAXA; tok = strtok(NULL, " \t"))
                if (strlen(tok) < 128) snprintf(s->search[s->nsearch++], 128, "%s", tok);
        }
    }
    fclose(f);
}

static void snapshot(struct netstate *s)
{
    memset(s, 0, sizeof *s);
    if (!access(OFFLINE, F_OK)) return;
    read_route4(s);
    if (!s->ifname[0]) return;
    read_addrs4(s);
    if (!s->n4) { s->ifname[0] = 0; return; }   /* Darling has no en0 address for it: report offline rather than half a service */
    read_addrs6(s);
    read_dns(s);
}

static CFStringRef S(const char *c) { return CFStringCreateWithCString(NULL, c, kCFStringEncodingUTF8); }

static CFArrayRef strs(char (*v)[INET6_ADDRSTRLEN], int n)
{
    CFMutableArrayRef a = CFArrayCreateMutable(NULL, n, &kCFTypeArrayCallBacks);
    for (int i = 0; i < n; i++) { CFStringRef x = S(v[i]); CFArrayAppendValue(a, x); CFRelease(x); }
    return a;
}

static CFArrayRef strs4(char (*v)[INET_ADDRSTRLEN], int n)
{
    CFMutableArrayRef a = CFArrayCreateMutable(NULL, n, &kCFTypeArrayCallBacks);
    for (int i = 0; i < n; i++) { CFStringRef x = S(v[i]); CFArrayAppendValue(a, x); CFRelease(x); }
    return a;
}

static void put(CFMutableDictionaryRef d, const char *k, CFTypeRef v)
{
    CFStringRef key = S(k); CFDictionarySetValue(d, key, v); CFRelease(key); CFRelease(v);
}

static CFMutableDictionaryRef dict(void)
{
    return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
}

static void add(CFMutableDictionaryRef set, const char *key, CFDictionaryRef value)
{
    CFStringRef k = S(key); CFDictionarySetValue(set, k, value); CFRelease(k); CFRelease(value);
}

/* every key this library may write (removed when the host goes offline or loses IPv6/DNS) */
static const char *const all_keys[] = {
    "Setup:/Network/Global/IPv4", "Setup:/Network/Service/" SVC, "Setup:/Network/Service/" SVC "/Interface",
    "Setup:/Network/Service/" SVC "/IPv4", "Setup:/Network/Service/" SVC "/IPv6", "State:/Network/Service/" SVC "/IPv4",
    "State:/Network/Service/" SVC "/IPv6", "State:/Network/Service/" SVC "/DNS", "State:/Network/Interface",
    "State:/Network/Interface/en0/Link", "State:/Network/Interface/en0/IPv4", "State:/Network/Interface/en0/IPv6",
};

static int write_state(SCDynamicStoreRef store, const struct netstate *s, const char *kind)
{
    CFMutableDictionaryRef set = dict();
    CFMutableArrayRef rm = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
    int wifi = strcmp(kind, "ethernet") != 0;
    if (s->ifname[0]) {
        CFMutableDictionaryRef d;
        CFStringRef svc = S(SVC), en0 = S("en0");
        CFArrayRef order = CFArrayCreate(NULL, (const void **)&svc, 1, &kCFTypeArrayCallBacks);
        d = dict(); put(d, "ServiceOrder", order); add(set, "Setup:/Network/Global/IPv4", d);
        d = dict(); put(d, "UserDefinedName", S(wifi ? "Wi-Fi" : "Ethernet")); add(set, "Setup:/Network/Service/" SVC, d);
        d = dict(); put(d, "DeviceName", CFRetain(en0)); put(d, "Hardware", S(wifi ? "AirPort" : "Ethernet"));
        put(d, "Type", S("Ethernet")); put(d, "UserDefinedName", S(wifi ? "Wi-Fi" : "Ethernet"));
        add(set, "Setup:/Network/Service/" SVC "/Interface", d);
        d = dict(); put(d, "ConfigMethod", S("DHCP")); add(set, "Setup:/Network/Service/" SVC "/IPv4", d);
        d = dict(); put(d, "Addresses", strs4((char (*)[INET_ADDRSTRLEN])s->a4, s->n4)); put(d, "SubnetMasks", strs4((char (*)[INET_ADDRSTRLEN])s->m4, s->n4));
        if (s->router4[0] && strcmp(s->router4, "0.0.0.0")) put(d, "Router", S(s->router4));
        put(d, "InterfaceName", CFRetain(en0)); put(d, "ConfirmedInterfaceName", CFRetain(en0));
        add(set, "State:/Network/Service/" SVC "/IPv4", d);
        d = dict(); put(d, "Addresses", strs4((char (*)[INET_ADDRSTRLEN])s->a4, s->n4)); put(d, "SubnetMasks", strs4((char (*)[INET_ADDRSTRLEN])s->m4, s->n4));
        add(set, "State:/Network/Interface/en0/IPv4", d);
        if (s->n6) {
            CFMutableArrayRef pl = CFArrayCreateMutable(NULL, s->n6, &kCFTypeArrayCallBacks), fl = CFArrayCreateMutable(NULL, s->n6, &kCFTypeArrayCallBacks);
            int zero = 0;
            for (int i = 0; i < s->n6; i++) {
                CFNumberRef p = CFNumberCreate(NULL, kCFNumberIntType, &s->p6[i]), z = CFNumberCreate(NULL, kCFNumberIntType, &zero);
                CFArrayAppendValue(pl, p); CFArrayAppendValue(fl, z); CFRelease(p); CFRelease(z);
            }
            d = dict(); put(d, "ConfigMethod", S("Automatic")); add(set, "Setup:/Network/Service/" SVC "/IPv6", d);
            d = dict(); put(d, "Addresses", strs((char (*)[INET6_ADDRSTRLEN])s->a6, s->n6)); put(d, "PrefixLength", CFRetain(pl));
            put(d, "Flags", CFRetain(fl)); put(d, "InterfaceName", CFRetain(en0));
            if (s->router6[0]) put(d, "Router", S(s->router6));
            add(set, "State:/Network/Service/" SVC "/IPv6", d);
            d = dict(); put(d, "Addresses", strs((char (*)[INET6_ADDRSTRLEN])s->a6, s->n6)); put(d, "PrefixLength", pl); put(d, "Flags", fl);
            add(set, "State:/Network/Interface/en0/IPv6", d);
        } else {
            CFStringRef k;
            k = S("Setup:/Network/Service/" SVC "/IPv6"); CFArrayAppendValue(rm, k); CFRelease(k);
            k = S("State:/Network/Service/" SVC "/IPv6"); CFArrayAppendValue(rm, k); CFRelease(k);
            k = S("State:/Network/Interface/en0/IPv6"); CFArrayAppendValue(rm, k); CFRelease(k);
        }
        if (s->ndns) {
            d = dict(); put(d, "ServerAddresses", strs((char (*)[INET6_ADDRSTRLEN])s->dns, s->ndns));
            if (s->nsearch) {
                CFMutableArrayRef a = CFArrayCreateMutable(NULL, s->nsearch, &kCFTypeArrayCallBacks);
                for (int i = 0; i < s->nsearch; i++) { CFStringRef x = S(s->search[i]); CFArrayAppendValue(a, x); CFRelease(x); }
                put(d, "SearchDomains", a);
            }
            add(set, "State:/Network/Service/" SVC "/DNS", d);
        } else {
            CFStringRef k = S("State:/Network/Service/" SVC "/DNS"); CFArrayAppendValue(rm, k); CFRelease(k);
        }
        CFStringRef ifs[2] = { CFSTR("lo0"), en0 };
        d = dict(); put(d, "Interfaces", CFArrayCreate(NULL, (const void **)ifs, 2, &kCFTypeArrayCallBacks)); add(set, "State:/Network/Interface", d);
        d = dict(); put(d, "Active", CFRetain(kCFBooleanTrue)); add(set, "State:/Network/Interface/en0/Link", d);
        CFRelease(svc); CFRelease(en0);   /* order: released by put() */
    } else {
        for (size_t i = 0; i < sizeof all_keys / sizeof all_keys[0]; i++) { CFStringRef k = S(all_keys[i]); CFArrayAppendValue(rm, k); CFRelease(k); }
        CFStringRef ifs[1] = { CFSTR("lo0") };
        CFMutableDictionaryRef d = dict(); put(d, "Interfaces", CFArrayCreate(NULL, (const void **)ifs, 1, &kCFTypeArrayCallBacks));
        add(set, "State:/Network/Interface", d);
        CFIndex at = CFArrayGetFirstIndexOfValue(rm, CFRangeMake(0, CFArrayGetCount(rm)), CFSTR("State:/Network/Interface"));
        if (at >= 0) CFArrayRemoveValueAtIndex(rm, at);
    }
    Boolean ok = p_set_multiple(store, set, rm, NULL);
    CFRelease(set); CFRelease(rm);
    return ok ? 0 : -1;
}

/* until something is made or removed in /var/run, or the time is up */
static void rest(int queue, unsigned seconds)
{
    struct kevent happened;
    struct timespec limit = { .tv_sec = seconds };
    if (queue < 0 || kevent(queue, NULL, 0, &happened, 1, &limit) < 0) sleep(seconds);
}

static int watch_run(void)
{
    int queue = kqueue(), folder = open(RUN, O_EVTONLY | O_CLOEXEC);
    struct kevent change;
    if (queue >= 0 && folder >= 0) {
        EV_SET(&change, folder, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE, 0, NULL);
        if (!kevent(queue, &change, 1, NULL, 0, NULL)) return queue;
    }
    ns_log("no watch on " RUN ": the device's own offline state is heard of at the next look");
    if (queue >= 0) close(queue);
    if (folder >= 0) close(folder);
    return -1;
}

static void *netstate_thread(void *arg)
{
    (void)arg;
    const char *ps = getenv("FROSTLINE_NETSTATE_POLL_S"), *kind = getenv("FROSTLINE_NETSTATE_KIND");
    int poll_s = ps ? atoi(ps) : 5;
    if (poll_s < 0 || poll_s > 3600) poll_s = 5;
    if (!kind || (strcmp(kind, "wifi") && strcmp(kind, "ethernet"))) kind = "wifi";
    SCDynamicStoreRef store = NULL;
    /* configd checks its names in and starts serving after its plugins load; a session request before then waits in the queue */
    for (int i = 0; i < 100 && !store; i++) {
        store = p_create(NULL, CFSTR("Frostline network state"), NULL, NULL);
        if (!store) usleep(100 * 1000);
    }
    if (!store) { ns_log("no session with configd_sim: network state not written"); return NULL; }
    struct netstate cur, last; int have_last = 0, queue = poll_s ? watch_run() : -1;
    for (;;) {
        snapshot(&cur);
        if (!have_last || memcmp(&cur, &last, sizeof cur)) {
            int rc = write_state(store, &cur, kind);
            ns_log("%s host_if=%s ipv4=%d ipv6=%d dns=%d router4=%d kind=%s poll_s=%d", rc ? "write FAILED" : "wrote",
                   cur.ifname[0] ? cur.ifname : "(none: offline)", cur.n4, cur.n6, cur.ndns, cur.router4[0] != 0, kind, poll_s);
            if (!rc) { last = cur; have_last = 1; }
        }
        if (poll_s == 0 && have_last) break;
        rest(queue, poll_s ? (unsigned)poll_s : 1);
    }
    return NULL;
}

static void netstate_start(void *ctx)
{
    (void)ctx;
    pthread_t t; pthread_attr_t a;
    pthread_attr_init(&a); pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&t, &a, netstate_thread, NULL)) ns_log("thread create failed");
    pthread_attr_destroy(&a);
}

__attribute__((constructor)) static void netstate_init(void)
{
    const char *pn = getprogname();
    if (!pn || strcmp(pn, "configd_sim")) return;
    p_create = (SCDynamicStoreRef (*)(CFAllocatorRef, CFStringRef, void *, void *))dlsym(RTLD_DEFAULT, "SCDynamicStoreCreate");
    p_set_multiple = (Boolean (*)(SCDynamicStoreRef, CFDictionaryRef, CFArrayRef, CFArrayRef))dlsym(RTLD_DEFAULT, "SCDynamicStoreSetMultiple");
    if (!p_create || !p_set_multiple) { ns_log("SystemConfiguration not loaded: network state not written"); return; }
    /* not from the initializer: the thread starts once configd's main run loop runs (after every image's initializers and the
     * plugins' load), on the main queue's first turn. Started from here it crashed in SCDynamicStoreSetMultiple's serialization
     * (MEASURED lab 2 t143 n2: SIGSEGV x5, configd_sim crash-looped). */
    dispatch_async_f(dispatch_get_main_queue(), NULL, netstate_start);
}
