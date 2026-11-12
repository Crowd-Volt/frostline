/* lab 4 L4-0144: bind 127.0.0.1:PORT (a port below 1024) and exec a program with the listening socket as fd 3.
   lab 4 L4-0152: or 127.X.Y.Z:PORT, any loopback address, so two fixtures that both need port 443 (GoToSocial on
   127.0.0.1, Lemmy's TLS front on 127.0.0.2) run in the same pass.

   bindlow [127.X.Y.Z:]PORT PROGRAM [ARGS...]

   Installed once, outside the repo, with the one capability it needs (as GoToSocial's binary is, turn 29b):
     gcc -O2 -Wall -Werror -o ~/.local/opt/fl-bindlow/bindlow fixtures/_lib/bindlow.c
     sudo setcap cap_net_bind_service=ep ~/.local/opt/fl-bindlow/bindlow
   It binds loopback only and refuses ports >= 1024 (those need no capability). The capability is not passed on: PROGRAM has
   no file capabilities and no ambient set, so execve drops it. The fixtures' TLS front (tlsfront.py --fd 3) then serves on it. */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: bindlow [127.X.Y.Z:]PORT PROGRAM [ARGS...]\n");
        return 2;
    }
    struct in_addr addr = {htonl(INADDR_LOOPBACK)};
    char *ps = argv[1], *colon = strrchr(argv[1], ':');
    if (colon) {   /* L4-0152: a loopback address before the port */
        char host[32];
        size_t n = (size_t)(colon - argv[1]);
        if (n == 0 || n >= sizeof host) {
            fprintf(stderr, "bindlow: ADDR must be 127.X.Y.Z\n");
            return 2;
        }
        memcpy(host, argv[1], n);
        host[n] = 0;
        if (inet_pton(AF_INET, host, &addr) != 1 || (ntohl(addr.s_addr) >> 24) != 127) {
            fprintf(stderr, "bindlow: ADDR must be 127.X.Y.Z\n");
            return 2;
        }
        ps = colon + 1;
    }
    char *end = NULL;
    long port = strtol(ps, &end, 10);
    if (!end || *end || port < 1 || port >= 1024) {
        fprintf(stderr, "bindlow: PORT must be 1..1023\n");
        return 2;
    }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        perror("socket");
        return 1;
    }
    int one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons((unsigned short)port);
    a.sin_addr = addr;
    if (bind(s, (struct sockaddr *)&a, sizeof a) < 0 || listen(s, 128) < 0) {
        perror("bindlow: bind");
        return 1;
    }
    if (s != 3) {
        if (dup2(s, 3) < 0) {
            perror("dup2");
            return 1;
        }
        close(s);
    }
    execvp(argv[2], argv + 2);
    perror("bindlow: exec");
    return 127;
}
