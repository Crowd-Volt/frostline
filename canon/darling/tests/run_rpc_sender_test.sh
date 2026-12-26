#!/usr/bin/env bash
# D302 (#2132): an RPC socket takes datagrams from darlingserver's socket alone. The tree's own __mldr_create_rpc_socket (mldr.c)
# is compiled with a stand-in fd bitmap; a "server" socket bound at a path plays darlingserver and a second socket plays another
# process (another account). Before D302 the stranger's connect() and its 4-byte datagram reached the RPC socket (#2132: that
# datagram crashed another account's app); with it the kernel refuses both (EPERM) and nothing is queued, while the server's
# replies and the socket's own sends to the server address still work.
set -euo pipefail
darling=$(realpath "${1:?usage: run_rpc_sender_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mldr="$darling/src/startup/mldr/mldr.c"
# the function, as the tree has it (from its signature to the first line that closes it)
sed -n '/^int __mldr_create_rpc_socket(void) {$/,/^};$/p' "$mldr" > "$tmp/create.inc"
grep -q 'socket(AF_UNIX, SOCK_DGRAM, 0)' "$tmp/create.inc" || { echo "run_rpc_sender_test: __mldr_create_rpc_socket not found in $mldr" >&2; exit 1; }
cat > "$tmp/t.c" <<'C'
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

struct sockaddr_un __dserver_socket_address_data = { .sun_family = AF_UNIX };
struct bitmap { int next; };
static struct bitmap socket_bitmap = { 900 };
static int socket_bitmap_get_unused(struct bitmap* b) { return b->next++; }
static void socket_bitmap_put(struct bitmap* b, int fd) { (void)b; (void)fd; }
static int rpc_socket_above(int pre_fd) { (void)pre_fd; return -1; } // D392: only when no slot is free
#include "create.inc"

static int fails = 0;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL "); printf(__VA_ARGS__); printf("\n"); fails++; } } while (0)

int main(int argc, char** argv) {
	snprintf(__dserver_socket_address_data.sun_path, sizeof(__dserver_socket_address_data.sun_path), "%s", argv[1]);
	int server = socket(AF_UNIX, SOCK_DGRAM, 0);
	if (server < 0 || bind(server, (struct sockaddr*)&__dserver_socket_address_data, sizeof(__dserver_socket_address_data)) < 0) {
		perror("server");
		return 2;
	}
	int rpc = __mldr_create_rpc_socket();
	if (rpc < 0) {
		perror("__mldr_create_rpc_socket");
		return 2;
	}
	struct sockaddr_un name;
	socklen_t len = sizeof(name);
	CHECK(getsockname(rpc, (struct sockaddr*)&name, &len) == 0 && len > sizeof(sa_family_t) && name.sun_path[0] == '\0',
		"the RPC socket has an abstract (autobound) name");

	// the socket's own call to the server, sent as the generated wrappers do (msg_name = the server address)
	char call[4] = { 1, 2, 3, 4 }, got[16];
	CHECK(sendto(rpc, call, sizeof(call), 0, (struct sockaddr*)&__dserver_socket_address_data, sizeof(__dserver_socket_address_data)) == 4,
		"a call reaches the server: %s", strerror(errno));
	struct sockaddr_un from;
	socklen_t from_len = sizeof(from);
	CHECK(recvfrom(server, got, sizeof(got), 0, (struct sockaddr*)&from, &from_len) == 4, "the server receives it");
	// the server's reply, to the name it received from
	CHECK(sendto(server, "ok", 2, 0, (struct sockaddr*)&from, from_len) == 2, "the server replies: %s", strerror(errno));
	CHECK(recv(rpc, got, sizeof(got), MSG_DONTWAIT) == 2 && memcmp(got, "ok", 2) == 0, "the reply arrives");

	// another process: an unbound socket and an autobound one, by datagram and by connect()
	for (int bound = 0; bound < 2; bound++) {
		int stranger = socket(AF_UNIX, SOCK_DGRAM, 0);
		if (bound) {
			sa_family_t family = AF_UNIX;
			bind(stranger, (struct sockaddr*)&family, sizeof(family));
		}
		errno = 0;
		long n = sendto(stranger, "\x11\xca\x2c\x05", 4, MSG_DONTWAIT, (struct sockaddr*)&name, len);
		CHECK(n < 0 && errno == EPERM, "a stranger's datagram (bound=%d) is refused with EPERM: n=%ld %s", bound, n, strerror(errno));
		errno = 0;
		int c = connect(stranger, (struct sockaddr*)&name, len);
		CHECK(c < 0 && errno == EPERM, "a stranger's connect (bound=%d) is refused with EPERM: %d %s", bound, c, strerror(errno));
		close(stranger);
	}
	errno = 0;
	CHECK(recv(rpc, got, sizeof(got), MSG_DONTWAIT) < 0 && errno == EAGAIN, "nothing of the stranger's was queued");
	// and the server still gets through after the refusals
	CHECK(sendto(server, "again", 5, 0, (struct sockaddr*)&from, from_len) == 5, "the server sends again");
	CHECK(recv(rpc, got, sizeof(got), MSG_DONTWAIT) == 5, "it arrives");
	if (fails)
		return 1;
	printf("rpc sender PASS\n");
	return 0;
}
C
cc -O1 -Wall -Werror -Wno-unused-label -Wno-unused-function -o "$tmp/t" "$tmp/t.c"
"$tmp/t" "$tmp/server.sock"
