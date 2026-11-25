// Run in a Darling guest against the candidate native core.
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <sys/socket.h>
#include <unistd.h>

int main(void)
{
    struct sockaddr_in address = {
        .sin_len = sizeof(address),
        .sin_family = AF_INET,
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
    };
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    assert(listener >= 0);
    assert(bind(listener, (struct sockaddr *)&address, sizeof(address)) == 0);
    assert(listen(listener, 1) == 0);
    socklen_t size = sizeof(address);
    assert(getsockname(listener, (struct sockaddr *)&address, &size) == 0);

    int client = syscall(450, AF_INET, SOCK_STREAM, 0, getpid());
    assert(client >= 0);
    struct sockaddr_in source = address;
    source.sin_port = 0;
    sa_endpoints_t endpoints = {
        .sae_srcaddr = (struct sockaddr *)&source,
        .sae_srcaddrlen = sizeof(source),
        .sae_dstaddr = (struct sockaddr *)&address,
        .sae_dstaddrlen = sizeof(address),
    };
    size_t written = 1;
    sae_connid_t connection = 0;
    assert(connectx(client, &endpoints, 0, 0, NULL, 0, &written, &connection) == 0);
    assert(written == 0 && connection != 0);
    int peer = accept(listener, NULL, NULL);
    assert(peer >= 0);
    assert(write(client, "x", 1) == 1);
    char byte;
    assert(read(peer, &byte, 1) == 1 && byte == 'x');
    assert(disconnectx(client, 0, connection) == 0);
    assert(read(peer, &byte, 1) == 0);
    close(peer);

    // syscall() loads seven variadic arguments on arm64. XNU takes connid from
    // an unloaded register, so the eighth argument is never written here.
    int indirect = socket(AF_INET, SOCK_STREAM, 0);
    assert(indirect >= 0);
    endpoints.sae_srcaddr = NULL;
    endpoints.sae_srcaddrlen = 0;
    written = 7;
    assert(syscall(447, indirect, &endpoints, 0, 0, NULL, 0, &written) == 0);
    assert(written == 0);
    peer = accept(listener, NULL, NULL);
    assert(peer >= 0);
    close(peer);
    close(indirect);
    close(client);
    close(listener);
    return 0;
}
