/* lab 4 L4-0127: outbound guard for fixture servers, loaded with LD_PRELOAD (any dynamically linked binary: .NET, Rust/glibc).
 * connect(), sendto() and sendmsg() to anything but 127.0.0.0/8 or ::1 fail with ENETUNREACH, and so does every DNS
 * packet (port 53, loopback included: the host's stub resolver would forward it). Unix sockets are untouched.
 * Each refusal is counted per destination in $FROSTLINE_FIXTURE_BLOCKED (JSON, rewritten on every refusal).
 * Built by fixtures/_lib/guard.py at fixture start; no binary is kept in the repository. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#define MAXD 64
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static char dests[MAXD][64];
static unsigned counts[MAXD];
static int nd;

static void record(const char *d) {
    const char *path = getenv("FROSTLINE_FIXTURE_BLOCKED");
    pthread_mutex_lock(&mu);
    int i;
    for (i = 0; i < nd && strcmp(dests[i], d); i++) {}
    if (i == nd && nd < MAXD) { snprintf(dests[nd], sizeof dests[nd], "%s", d); counts[nd++] = 0; }
    if (i < MAXD) counts[i]++;
    if (path) {
        char tmp[4096];
        snprintf(tmp, sizeof tmp, "%s.tmp", path);
        FILE *f = fopen(tmp, "w");
        if (f) {
            fputc('{', f);
            for (int k = 0; k < nd; k++) fprintf(f, "%s\"%s\": %u", k ? ", " : "", dests[k], counts[k]);
            fputs("}\n", f);
            fclose(f);
            rename(tmp, path);
        }
    }
    pthread_mutex_unlock(&mu);
}

static int refused(const struct sockaddr *sa, socklen_t len) {
    char d[64];
    if (!sa || len < (socklen_t)sizeof(sa_family_t)) return 0;
    if (sa->sa_family == AF_INET && len >= (socklen_t)sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *s = (const struct sockaddr_in *)sa;
        unsigned port = ntohs(s->sin_port);
        if ((ntohl(s->sin_addr.s_addr) >> 24) == 127 && port != 53) return 0;
        inet_ntop(AF_INET, &s->sin_addr, d, sizeof d);
        snprintf(d + strlen(d), sizeof d - strlen(d), ":%u", port);
    } else if (sa->sa_family == AF_INET6 && len >= (socklen_t)sizeof(struct sockaddr_in6)) {
        const struct sockaddr_in6 *s = (const struct sockaddr_in6 *)sa;
        unsigned port = ntohs(s->sin6_port);
        const unsigned char *b = s->sin6_addr.s6_addr;
        int v4lo = IN6_IS_ADDR_V4MAPPED(&s->sin6_addr) && b[12] == 127;
        if ((IN6_IS_ADDR_LOOPBACK(&s->sin6_addr) || v4lo) && port != 53) return 0;
        if (IN6_IS_ADDR_UNSPECIFIED(&s->sin6_addr)) return 0;
        inet_ntop(AF_INET6, &s->sin6_addr, d, sizeof d - 8);
        snprintf(d + strlen(d), sizeof d - strlen(d), ":%u", port);
    } else {
        return 0;
    }
    record(d);
    return 1;
}

int connect(int fd, const struct sockaddr *sa, socklen_t len) {
    static int (*real)(int, const struct sockaddr *, socklen_t);
    if (!real) real = dlsym(RTLD_NEXT, "connect");
    if (refused(sa, len)) { errno = ENETUNREACH; return -1; }
    return real(fd, sa, len);
}

ssize_t sendto(int fd, const void *buf, size_t n, int flags, const struct sockaddr *sa, socklen_t len) {
    static ssize_t (*real)(int, const void *, size_t, int, const struct sockaddr *, socklen_t);
    if (!real) real = dlsym(RTLD_NEXT, "sendto");
    if (sa && refused(sa, len)) { errno = ENETUNREACH; return -1; }
    return real(fd, buf, n, flags, sa, len);
}

ssize_t sendmsg(int fd, const struct msghdr *m, int flags) {
    static ssize_t (*real)(int, const struct msghdr *, int);
    if (!real) real = dlsym(RTLD_NEXT, "sendmsg");
    if (m && m->msg_name && refused((const struct sockaddr *)m->msg_name, m->msg_namelen)) { errno = ENETUNREACH; return -1; }
    return real(fd, m, flags);
}

/* lab 4 L4-0144 (opt-in, FROSTLINE_FIXTURE_LOOPBACK_BIND=1): refuse a bind to any non-loopback address, the wildcard included,
   counted as "bind:ADDR:PORT". Home Assistant's mDNS bound *:5353 and :5353 on a private 10.x address under the guard (MEASURED turn 45) and the
   kit's private DNS-SD daemon then refused every app launch on the host ("existing host UDP5353 listeners"). Off by default, so
   the turn-29b..31 fixtures keep their measured behaviour. */
static int bind_refused(const struct sockaddr *sa, socklen_t len) {
    static int on = -1;
    char d[80] = "bind:";
    if (on < 0) { const char *e = getenv("FROSTLINE_FIXTURE_LOOPBACK_BIND"); on = e && e[0] == '1'; }
    if (!on || !sa || len < (socklen_t)sizeof(sa_family_t)) return 0;
    if (sa->sa_family == AF_INET && len >= (socklen_t)sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *s = (const struct sockaddr_in *)sa;
        if ((ntohl(s->sin_addr.s_addr) >> 24) == 127) return 0;
        inet_ntop(AF_INET, &s->sin_addr, d + 5, sizeof d - 5);
        snprintf(d + strlen(d), sizeof d - strlen(d), ":%u", ntohs(s->sin_port));
    } else if (sa->sa_family == AF_INET6 && len >= (socklen_t)sizeof(struct sockaddr_in6)) {
        const struct sockaddr_in6 *s = (const struct sockaddr_in6 *)sa;
        if (IN6_IS_ADDR_LOOPBACK(&s->sin6_addr) || (IN6_IS_ADDR_V4MAPPED(&s->sin6_addr) && s->sin6_addr.s6_addr[12] == 127)) return 0;
        inet_ntop(AF_INET6, &s->sin6_addr, d + 5, sizeof d - 13);
        snprintf(d + strlen(d), sizeof d - strlen(d), ":%u", ntohs(s->sin6_port));
    } else {
        return 0;
    }
    record(d);
    return 1;
}

int bind(int fd, const struct sockaddr *sa, socklen_t len) {
    static int (*real)(int, const struct sockaddr *, socklen_t);
    if (!real) real = dlsym(RTLD_NEXT, "bind");
    if (bind_refused(sa, len)) { errno = EADDRNOTAVAIL; return -1; }
    return real(fd, sa, len);
}
