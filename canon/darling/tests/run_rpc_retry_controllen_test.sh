#!/usr/bin/env bash
# D293: the generated RPC wrapper offers the whole control buffer to every receive, including the retry after a pushed unknown
# reply. The real wrappers are generated from the tree's generator and compiled; the receive hook plays the kernel, which shrinks
# msg_controllen to what the message it delivered carried.
set -euo pipefail
darling=$(realpath "${1:?usage: run_rpc_retry_controllen_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
ds="$darling/src/external/darlingserver"
python3 -B "$ds/scripts/generate-rpc-wrappers.py" "$tmp/gen/include/darlingserver/rpc.h" "$tmp/gen/internal-include/darlingserver/rpc.internal.h" \
    "$tmp/gen/src/rpc.c" '"../include/darlingserver/rpc.h"'
cat > "$tmp/defs.h" <<'DEFS'
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <unistd.h>
#define dserver_rpc_hooks_msghdr_t struct msghdr
#define dserver_rpc_hooks_iovec_t struct iovec
#define dserver_rpc_hooks_cmsghdr_t struct cmsghdr
#define DSERVER_RPC_HOOKS_CMSG_SPACE CMSG_SPACE
#define DSERVER_RPC_HOOKS_CMSG_FIRSTHDR CMSG_FIRSTHDR
#define DSERVER_RPC_HOOKS_SOL_SOCKET SOL_SOCKET
#define DSERVER_RPC_HOOKS_SCM_RIGHTS SCM_RIGHTS
#define DSERVER_RPC_HOOKS_CMSG_LEN CMSG_LEN
#define DSERVER_RPC_HOOKS_CMSG_DATA CMSG_DATA
#define DSERVER_RPC_HOOKS_ATTRIBUTE
#define dserver_rpc_hooks_atomic_save_t int
DEFS
cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <darlingserver/rpc.h>
#include <darlingserver/rpc-supplement.h>

static int receives, offered_first, offered_retry;

pid_t dserver_rpc_hooks_get_pid(void) { return 1; }
pid_t dserver_rpc_hooks_get_tid(void) { return 1; }
dserver_rpc_architecture_t dserver_rpc_hooks_get_architecture(void) { return dserver_rpc_architecture_arm64; }
void* dserver_rpc_hooks_get_server_address(void) { return NULL; }
size_t dserver_rpc_hooks_get_server_address_length(void) { return 0; }
void* dserver_rpc_hooks_memcpy(void* d, const void* s, size_t n) { return memcpy(d, s, n); }
long int dserver_rpc_hooks_send_message(int socket, const struct msghdr* m) { (void)socket; return (long)m->msg_iov[0].iov_len; }
long int dserver_rpc_hooks_receive_message(int socket, struct msghdr* m)
{
    (void)socket;
    memset(m->msg_iov[0].iov_base, 0, m->msg_iov[0].iov_len);
    if (receives++ == 0) {
        /* a reply that belongs to another call, as the kernel would deliver it: the control length shrinks to what it carried */
        offered_first = (int)m->msg_controllen;
        dserver_rpc_replyhdr_t* h = m->msg_iov[0].iov_base;
        h->number = dserver_callnum_interrupt_enter + 1;
        m->msg_controllen = 0;
        return (long)sizeof(dserver_rpc_replyhdr_t);
    }
    offered_retry = (int)m->msg_controllen;
    dserver_rpc_reply_interrupt_enter_t* r = m->msg_iov[0].iov_base;
    r->header.number = dserver_callnum_interrupt_enter;
    r->header.code = 0;
    return (long)sizeof(*r);
}
int dserver_rpc_hooks_get_bad_message_status(void) { return -1; }
int dserver_rpc_hooks_get_communication_error_status(void) { return -2; }
int dserver_rpc_hooks_get_broken_pipe_status(void) { return -3; }
void dserver_rpc_hooks_close_fd(int fd) { (void)fd; }
int dserver_rpc_hooks_get_socket(void) { return 3; }
void dserver_rpc_hooks_printf(const char* format, ...) { (void)format; }
void dserver_rpc_hooks_atomic_begin(dserver_rpc_hooks_atomic_save_t* s) { (void)s; }
void dserver_rpc_hooks_atomic_end(dserver_rpc_hooks_atomic_save_t* s) { (void)s; }
int dserver_rpc_hooks_get_interrupt_status(void) { return -4; }
void dserver_rpc_hooks_push_reply(int socket, const struct msghdr* m, size_t size) { (void)socket; (void)m; (void)size; }

int main(void)
{
    assert(dserver_rpc_explicit_interrupt_enter(3) == 0);
    assert(receives == 2);            /* the pushed reply, then the real one */
    assert(offered_first > 0);
    assert(offered_retry == offered_first);   /* the retry is offered the whole control buffer again */
    puts("rpc_retry_controllen ok");
    return 0;
}
PROBE
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-sign-compare -Wno-unused-variable -Wno-unused-but-set-variable -Wno-unused-label -Wno-attributes \
    -include "$tmp/defs.h" -I"$tmp/gen/include" -I"$ds/include" "$tmp/gen/src/rpc.c" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS the RPC wrappers offer the whole control buffer again after a pushed reply'
